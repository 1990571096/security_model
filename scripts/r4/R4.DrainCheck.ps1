param(
    [Parameter(Mandatory = $true)][string]$SchemaName,
    [string]$RootPassword = $env:MYSQL_IT_PASSWORD,
    [string]$SecretsPath = '',
    [string]$Vhost = '',
    [string]$NodeName = '',
    [string]$RabbitCtl = '',
    [switch]$SkipBroker,
    [switch]$AsJson
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')
Assert-R4SchemaName $SchemaName
if ([string]::IsNullOrWhiteSpace($RootPassword)) { throw '需要 MYSQL_IT_PASSWORD 或 -RootPassword' }

if ([string]::IsNullOrWhiteSpace($Vhost) -and -not [string]::IsNullOrWhiteSpace($SecretsPath)) {
    $secrets = Get-R4Secret $SecretsPath
    $Vhost = $secrets.vhost
}
if (-not $SkipBroker) {
    if ([string]::IsNullOrWhiteSpace($Vhost)) {
        throw '需要 -Vhost，或通过 -SecretsPath 提供隔离 vhost；只检查数据库时显式传 -SkipBroker'
    }
    if ($Vhost -ne '/') { Assert-R4Vhost $Vhost }
}

$sql = @"
SELECT
  (SELECT COUNT(*) FROM sys_dispatch_outbox WHERE status IN ('new','failed','publishing')) AS unpublished_outbox,
  (SELECT COUNT(*) FROM sys_dispatch_outbox WHERE status = 'publishing') AS publishing_outbox,
  (SELECT COUNT(*) FROM sys_dispatch_consumption WHERE status = 'processing') AS processing_consumption,
  (SELECT COUNT(*) FROM sys_dispatch_consumption WHERE status = 'retry') AS retry_consumption,
  (SELECT COUNT(*) FROM sys_task_dispatch_intent WHERE status IN ('pending','submitting')) AS active_intents,
  (SELECT COUNT(*) FROM sys_pre_defense WHERE status = 'running') AS running_tasks,
  (SELECT COUNT(*) FROM sys_gpu_lease
     WHERE released_at IS NULL AND (lease_token IS NOT NULL OR blocked_at IS NOT NULL)) AS active_leases,
  (SELECT COUNT(*) FROM sys_dispatch_outbox WHERE status = 'dead') AS dead_outbox,
  (SELECT COUNT(*) FROM sys_dispatch_consumption WHERE status = 'terminal') AS terminal_consumption,
  (SELECT COUNT(*) FROM sys_pre_defense WHERE status IN ('success','failed','canceled')) AS terminal_tasks;
"@
$rows = @(Invoke-R4Mysql $SchemaName $sql $RootPassword)
$line = ($rows | Select-Object -Last 1).Trim()
$parts = $line -split "`t"
if ($parts.Count -lt 10) { throw "drain SQL 返回列数不足: $line" }
$unpublished = [int]$parts[0]
$publishing = [int]$parts[1]
$processing = [int]$parts[2]
$retry = [int]$parts[3]
$intents = [int]$parts[4]
$running = [int]$parts[5]
$leases = [int]$parts[6]
$dead = [int]$parts[7]
$terminalConsumption = [int]$parts[8]
$terminalTasks = [int]$parts[9]

$blocking = [System.Collections.Generic.List[string]]::new()
if ($unpublished -gt 0) { $blocking.Add("outbox:unpublished=$unpublished") }
if ($publishing -gt 0) { $blocking.Add("outbox:publishing=$publishing") }
if ($processing -gt 0) { $blocking.Add("consumption:processing=$processing") }
if ($retry -gt 0) { $blocking.Add("consumption:retry=$retry") }
if ($intents -gt 0) { $blocking.Add("intent:pending_or_submitting=$intents") }
if ($running -gt 0) { $blocking.Add("task:running=$running") }
if ($leases -gt 0) { $blocking.Add("gpu_lease:active=$leases") }

$queues = @()
$brokerChecked = $false
if (-not $SkipBroker) {
    if (Test-Path -LiteralPath $script:R4ErlangHome) {
        $env:ERLANG_HOME = $script:R4ErlangHome
        $env:Path = "$script:R4ErlangHome\bin;$env:Path"
    }
    if ([string]::IsNullOrWhiteSpace($RabbitCtl)) {
        $candidate = Join-Path $script:R4RabbitHome 'sbin\rabbitmqctl.bat'
        if (Test-Path -LiteralPath $candidate) {
            $RabbitCtl = $candidate
        } else {
            $command = Get-Command rabbitmqctl.bat -ErrorAction SilentlyContinue
            if (-not $command) { $command = Get-Command rabbitmqctl -ErrorAction SilentlyContinue }
            if (-not $command) { throw '找不到 rabbitmqctl，请通过 -RabbitCtl 指定' }
            $RabbitCtl = $command.Source
        }
    }
    $ctlArgs = @()
    if (-not [string]::IsNullOrWhiteSpace($NodeName)) { $ctlArgs += @('-n', $NodeName) }
    $ctlArgs += @('-p', $Vhost, '-q', 'list_queues', 'name', 'messages', 'messages_ready',
        'messages_unacknowledged', 'consumers')
    $queueOut = & $RabbitCtl @ctlArgs 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "读取 vhost=$Vhost 队列失败: $queueOut" }
    foreach ($queueLine in ($queueOut -split "`r?`n")) {
        if ([string]::IsNullOrWhiteSpace($queueLine)) { continue }
        $cols = $queueLine -split "`t"
        if ($cols.Count -lt 5 -or $cols[0] -eq 'name') { continue }
        $name = $cols[0]
        if ($name -notmatch '^security-model\.dispatch\.(worker|retry\.)') { continue }
        $ready = [int]$cols[2]
        $unacked = [int]$cols[3]
        $consumers = [int]$cols[4]
        $queues += [ordered]@{
            name = $name
            ready = $ready
            unacked = $unacked
            consumers = $consumers
        }
        if (($ready + $unacked) -gt 0) {
            $blocking.Add("queue:$name ready=$ready unacked=$unacked")
        }
    }
    $brokerChecked = $true
}

$result = [ordered]@{
    schema = $SchemaName
    vhost = $(if ($Vhost) { $Vhost } else { $null })
    node = $(if ($NodeName) { $NodeName } else { 'default' })
    brokerChecked = $brokerChecked
    outbox = [ordered]@{
        unpublished = $unpublished
        publishing = $publishing
        dead = $dead
    }
    consumption = [ordered]@{
        processing = $processing
        retry = $retry
        terminal = $terminalConsumption
    }
    intentActive = $intents
    runningTasks = $running
    activeLeases = $leases
    terminalTasks = $terminalTasks
    queues = $queues
    blocking = @($blocking)
    pass = ($blocking.Count -eq 0)
    sampledAt = (Get-Date).ToString('o')
}

if ($AsJson) {
    $result | ConvertTo-Json -Depth 8
} else {
    Write-Host ("drain check: unpublished={0} publishing={1} processing={2} retry={3} intent={4} running={5} leases={6} queues={7}" -f `
        $unpublished, $publishing, $processing, $retry, $intents, $running, $leases, $queues.Count)
    Write-Host ("retained: dead_outbox={0} terminal_consumption={1} terminal_tasks={2}" -f `
        $dead, $terminalConsumption, $terminalTasks)
    if ($blocking.Count -gt 0) {
        Write-Host ("blocking: {0}" -f ($blocking -join '; '))
    }
}
if (-not $result.pass) {
    throw "拒绝切换/回退：仍有未收敛派发、执行、意图、租约或 Broker 消息；先 drain"
}
Write-Host 'drain check passed'

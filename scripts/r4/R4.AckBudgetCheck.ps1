param(
    [string]$NodeName = '',
    [string]$Vhost = '/',
    [string]$Queue = 'security-model.dispatch.worker',
    [int]$AmqpPort = 5672,
    [string]$SecretsPath = '',
    [string]$RabbitCtl = '',
    [long]$ExecutionTimeoutSeconds = 3600,
    [long]$ConsumptionClaimSeconds = 300,
    [long]$CleanupBudgetSeconds = 30,
    [long]$PersistBudgetSeconds = 30,
    [long]$AckBudgetSeconds = 30,
    [long]$MinimumConsumerTimeoutMs = 7200000
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')

if (-not [string]::IsNullOrWhiteSpace($SecretsPath)) {
    $secrets = Get-R4Secret $SecretsPath
    $Vhost = $secrets.vhost
}
if ($Vhost -ne '/') { Assert-R4Vhost $Vhost }
if ([string]::IsNullOrWhiteSpace($Queue)) { throw '需要 -Queue' }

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

function Invoke-R4RabbitCtl([string[]]$Arguments) {
    $output = & $RabbitCtl @Arguments 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "rabbitmqctl $($Arguments -join ' ') 失败: $output" }
    return $output
}

$ctlBase = @()
if (-not [string]::IsNullOrWhiteSpace($NodeName)) { $ctlBase += @('-n', $NodeName) }

if ([string]::IsNullOrWhiteSpace($NodeName)) {
    $nodeRaw = Invoke-R4RabbitCtl (@('eval', 'node().'))
    if ($nodeRaw -match '([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)') {
        $NodeName = $Matches[1]
    } else {
        throw "无法从 rabbitmqctl 解析当前节点名: $nodeRaw"
    }
}

$timeoutRaw = Invoke-R4RabbitCtl ($ctlBase + @('eval', 'application:get_env(rabbit, consumer_timeout).'))
if ($timeoutRaw -notmatch '(\d{4,})') {
    throw "无法从 rabbitmqctl 输出解析 consumer_timeout: $timeoutRaw"
}
$actual = [long]$Matches[1]

$queueRaw = Invoke-R4RabbitCtl ($ctlBase + @('-p', $Vhost, '-q', 'list_queues',
    'name', 'messages', 'messages_ready', 'messages_unacknowledged', 'consumers'))
$queueRow = $null
foreach ($line in ($queueRaw -split "`r?`n")) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $cols = $line -split "`t"
    if ($cols.Count -lt 5 -or $cols[0] -eq 'name') { continue }
    if ($cols[0] -eq $Queue) {
        $queueRow = [ordered]@{
            name = $cols[0]
            messages = [int]$cols[1]
            ready = [int]$cols[2]
            unacked = [int]$cols[3]
            consumers = [int]$cols[4]
        }
        break
    }
}
if ($null -eq $queueRow) {
    throw "Broker 可访问，但 vhost=$Vhost 中找不到队列 $Queue；不能证明标准部署的 ACK 预算"
}

$requiredConsumerTimeoutMs = ($ExecutionTimeoutSeconds + $CleanupBudgetSeconds +
    $PersistBudgetSeconds + $AckBudgetSeconds) * 1000
$marginMs = $actual - $requiredConsumerTimeoutMs
$pass = ($marginMs -ge 0 -and $actual -ge $MinimumConsumerTimeoutMs)
$budget = [ordered]@{
    brokerNode = $NodeName
    amqpPort = $AmqpPort
    vhost = $Vhost
    queue = $queueRow
    brokerConsumerTimeoutMs = $actual
    executionTimeoutSeconds = $ExecutionTimeoutSeconds
    cleanupBudgetSeconds = $CleanupBudgetSeconds
    persistBudgetSeconds = $PersistBudgetSeconds
    ackBudgetSeconds = $AckBudgetSeconds
    consumptionClaimSeconds = $ConsumptionClaimSeconds
    requiredConsumerTimeoutMs = $requiredConsumerTimeoutMs
    marginMs = $marginMs
    minimumConsumerTimeoutMs = $MinimumConsumerTimeoutMs
    brokerCoversExecution = ($actual -gt ($ExecutionTimeoutSeconds * 1000))
    pass = $pass
    sampledAt = (Get-Date).ToString('o')
}
$budget | ConvertTo-Json -Depth 6
if (-not $pass) {
    $observed = "actual={0}ms required={1}ms (execution={2}s cleanup={3}s persist={4}s ack={5}s) minimum={6}ms" -f `
        $actual, $requiredConsumerTimeoutMs, $ExecutionTimeoutSeconds, $CleanupBudgetSeconds,
        $PersistBudgetSeconds, $AckBudgetSeconds, $MinimumConsumerTimeoutMs
    throw "Broker 健康且队列存在，但 ACK 预算不足：$observed"
}

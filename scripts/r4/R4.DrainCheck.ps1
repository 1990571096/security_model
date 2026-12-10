param(
    [Parameter(Mandatory = $true)][string]$SchemaName,
    [Alias('DbPassword')][string]$RootPassword = $env:MYSQL_IT_PASSWORD,
    [string]$DbHost = '127.0.0.1',
    [int]$DbPort = 3306,
    [string]$DbUser = 'root',
    [string]$SecretsPath = '',
    [string]$StatePath = '',
    [string]$Vhost = '',
    [string]$NodeName = '',
    [string]$AmqpHost = '',
    [int]$AmqpPort = 0,
    [string]$RabbitCtl = '',
    [string]$Queue = 'security-model.dispatch.worker',
    [string]$RetryQueuePrefix = 'security-model.dispatch.retry.',
    [string[]]$RetryQueueSuffixes = @('1s', '5s', '30s', '120s'),
    [switch]$SkipBroker,
    [switch]$AllowDeploymentTargets,
    [switch]$AsJson
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')

if ($AllowDeploymentTargets) {
    Assert-SecurityModelSchemaName $SchemaName
} else {
    Assert-R4SchemaName $SchemaName
}
if ([string]::IsNullOrWhiteSpace($RootPassword)) { throw '需要 MYSQL_IT_PASSWORD 或 -RootPassword' }

$bound = $PSBoundParameters
$state = $null
$stateTargetIncomplete = $false
if (-not [string]::IsNullOrWhiteSpace($StatePath)) {
    if (!(Test-Path -LiteralPath $StatePath)) { throw "部署状态文件不存在: $StatePath" }
    $state = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
    if ([string]::IsNullOrWhiteSpace([string]$state.rabbitHost) -or -not $state.rabbitPort) {
        $stateTargetIncomplete = $true
    }
    if ([string]$state.schema -ne $SchemaName) {
        throw "状态文件 schema=$($state.schema) 与 -SchemaName=$SchemaName 不一致"
    }
    if ($bound.ContainsKey('DbHost') -and $state.dbHost -and ([string]$state.dbHost -ne $DbHost)) {
        throw "状态文件 dbHost=$($state.dbHost) 与 -DbHost=$DbHost 不一致"
    }
    if ($bound.ContainsKey('DbPort') -and $state.dbPort -and ([int]$state.dbPort -ne $DbPort)) {
        throw "状态文件 dbPort=$($state.dbPort) 与 -DbPort=$DbPort 不一致"
    }
    if ($bound.ContainsKey('DbUser') -and $state.dbUser -and ([string]$state.dbUser -ne $DbUser)) {
        throw "状态文件 dbUser=$($state.dbUser) 与 -DbUser=$DbUser 不一致"
    }
    if (-not $bound.ContainsKey('DbHost') -and $state.dbHost) { $DbHost = [string]$state.dbHost }
    if (-not $bound.ContainsKey('DbPort') -and $state.dbPort) { $DbPort = [int]$state.dbPort }
    if (-not $bound.ContainsKey('DbUser') -and $state.dbUser) { $DbUser = [string]$state.dbUser }

    if ($bound.ContainsKey('Vhost') -and $state.rabbitVhost -and ([string]$state.rabbitVhost -ne $Vhost)) {
        throw "状态文件 vhost=$($state.rabbitVhost) 与 -Vhost=$Vhost 不一致"
    }
    if ($bound.ContainsKey('Queue') -and $state.dispatchQueue -and ([string]$state.dispatchQueue -ne $Queue)) {
        throw "状态文件 dispatchQueue=$($state.dispatchQueue) 与 -Queue=$Queue 不一致"
    }
    if ($bound.ContainsKey('RetryQueuePrefix') -and $state.retryQueuePrefix -and ([string]$state.retryQueuePrefix -ne $RetryQueuePrefix)) {
        throw "状态文件 retryQueuePrefix=$($state.retryQueuePrefix) 与 -RetryQueuePrefix=$RetryQueuePrefix 不一致"
    }
    if (-not $bound.ContainsKey('Vhost') -and $state.rabbitVhost) { $Vhost = [string]$state.rabbitVhost }
    if (-not $bound.ContainsKey('Queue') -and $state.dispatchQueue) { $Queue = [string]$state.dispatchQueue }
    if (-not $bound.ContainsKey('RetryQueuePrefix') -and $state.retryQueuePrefix) {
        $RetryQueuePrefix = [string]$state.retryQueuePrefix
    }

    if ($bound.ContainsKey('AmqpHost') -and $state.rabbitHost -and ([string]$state.rabbitHost -ne $AmqpHost)) {
        throw "状态文件 rabbitHost=$($state.rabbitHost) 与 -AmqpHost=$AmqpHost 不一致"
    }
    if ($bound.ContainsKey('AmqpPort') -and $state.rabbitPort -and ([int]$state.rabbitPort -ne $AmqpPort)) {
        throw "状态文件 rabbitPort=$($state.rabbitPort) 与 -AmqpPort=$AmqpPort 不一致"
    }
    if (-not $bound.ContainsKey('AmqpHost') -and $state.rabbitHost) { $AmqpHost = [string]$state.rabbitHost }
    if (-not $bound.ContainsKey('AmqpPort') -and $state.rabbitPort) { $AmqpPort = [int]$state.rabbitPort }

    $stateNode = ''
    if ($state.ackBudget -and -not [string]::IsNullOrWhiteSpace([string]$state.ackBudget.brokerNode)) {
        $stateNode = [string]$state.ackBudget.brokerNode
    }
    if (-not [string]::IsNullOrWhiteSpace([string]$state.rabbitNode)) {
        if ($stateNode -and ([string]$state.rabbitNode -ne $stateNode)) {
            throw "状态文件 rabbitNode=$($state.rabbitNode) 与 ackBudget.brokerNode=$stateNode 不一致"
        }
        $stateNode = [string]$state.rabbitNode
    }
    if ($bound.ContainsKey('NodeName') -and $stateNode -and ([string]$NodeName -ne $stateNode)) {
        throw "状态文件 brokerNode=$stateNode 与 -NodeName=$NodeName 不一致；禁止用其他 Broker 节点核对目标"
    }
    if (-not $bound.ContainsKey('NodeName') -and $stateNode) { $NodeName = $stateNode }
}

if ([string]::IsNullOrWhiteSpace($Queue)) { throw '需要 -Queue' }
if ([string]::IsNullOrWhiteSpace($RetryQueuePrefix)) { throw '需要 -RetryQueuePrefix' }
$requiredRetrySuffixes = @('1s', '5s', '30s', '120s')
$providedRetrySuffixes = @($RetryQueueSuffixes | ForEach-Object { [string]$_ })
if (($providedRetrySuffixes | Sort-Object) -join ',' -ne (($requiredRetrySuffixes | Sort-Object) -join ',')) {
    throw "标准 Rabbit 切换必须完整检查 $($requiredRetrySuffixes -join '/')；-RetryQueueSuffixes 不能缩小检查范围"
}
$RetryQueueSuffixes = $requiredRetrySuffixes

if ($SkipBroker) {
    if ($StatePath) {
        if ([string]$state.mode -ne 'db') {
            throw "拒绝 -SkipBroker：状态文件 mode=$($state.mode)，只有 DB 部署（mode=db）可以做独立 DB 排空检查；Rabbit 切换必须检查工作队列和重试队列"
        }
    } elseif ($bound.ContainsKey('Vhost') -or $bound.ContainsKey('NodeName') -or
        $bound.ContainsKey('AmqpHost') -or $bound.ContainsKey('AmqpPort')) {
        throw '拒绝 -SkipBroker：显式传入 Rabbit 目标时不能跳过 Broker 检查；独立 DB 检查请勿传 Rabbit 参数'
    }
}

if ([string]::IsNullOrWhiteSpace($AmqpHost)) { $AmqpHost = '127.0.0.1' }
if ($AmqpPort -eq 0) { $AmqpPort = 5672 }

if ([string]::IsNullOrWhiteSpace($Vhost) -and -not [string]::IsNullOrWhiteSpace($SecretsPath)) {
    $secrets = Get-R4Secret $SecretsPath
    $Vhost = $secrets.vhost
}
if (-not $SkipBroker) {
    if ([string]::IsNullOrWhiteSpace($Vhost)) {
        throw '需要 -Vhost、-StatePath，或通过 -SecretsPath 提供隔离 vhost；只检查数据库时显式传 -SkipBroker'
    }
    if ($Vhost -ne '/') {
        if ($AllowDeploymentTargets) {
            Assert-SecurityModelVhost $Vhost
        } else {
            Assert-R4Vhost $Vhost
        }
    }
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
$mysqlArgs = @{
    RootPassword = $RootPassword
    DbHost = $DbHost
    DbPort = $DbPort
    DbUser = $DbUser
}
if ($AllowDeploymentTargets) { $mysqlArgs.AllowDeploymentTargets = $true }
$rows = @(Invoke-R4Mysql -SchemaName $SchemaName -Sql $sql @mysqlArgs)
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
$queueTarget = $null
if (-not $SkipBroker) {
    if ($StatePath -and [string]::IsNullOrWhiteSpace($NodeName) -and -not $bound.ContainsKey('NodeName')) {
        throw '部署状态文件缺少 brokerNode，无法证明 rabbitmqctl 查询的是实际 Worker 连接的节点；请在 state 记录 rabbitNode 或显式传 -NodeName'
    }
    if ($StatePath -and $stateTargetIncomplete -and
        (-not $bound.ContainsKey('AmqpHost') -or -not $bound.ContainsKey('AmqpPort'))) {
        throw "部署状态文件缺少 rabbitHost/rabbitPort，无法证明查询的是实际 Worker 连接的 Broker；请补充 state 或显式传 -AmqpHost/-AmqpPort"
    }
    $RabbitCtl = Resolve-R4RabbitCtl $RabbitCtl
    $NodeName = Resolve-R4RabbitNode $RabbitCtl $NodeName
    $brokerBinding = Assert-R4BrokerEndpointBinding $RabbitCtl $NodeName $AmqpHost $AmqpPort
    $allQueues = @(Get-R4QueueList $RabbitCtl $NodeName $Vhost)
    $workQueue = @($allQueues | Where-Object { [string]$_.name -eq $Queue })
    if ($workQueue.Count -eq 0) {
        throw "Broker 可访问，但 vhost=$Vhost 缺少预期工作队列 $Queue；拒绝放行"
    }
    $retryQueues = @($allQueues | Where-Object {
        ([string]$_.name).StartsWith($RetryQueuePrefix, [System.StringComparison]::Ordinal)
    })
    $expectedRetryNames = @($RetryQueueSuffixes | ForEach-Object { "$RetryQueuePrefix$_" })
    $retryNames = @($retryQueues | ForEach-Object { [string]$_.name })
    $missingRetryNames = @($expectedRetryNames | Where-Object { $retryNames -notcontains $_ })
    if ($retryQueues.Count -eq 0) {
        throw "Broker 可访问，但 vhost=$Vhost 没有匹配 $RetryQueuePrefix 的重试队列；拒绝放行"
    }
    if ($missingRetryNames.Count -gt 0) {
        throw "Broker 可访问，但 vhost=$Vhost 缺少预期重试队列 [$($missingRetryNames -join ', ')]；标准拓扑必须完整声明 $($expectedRetryNames -join ', ')；拒绝放行"
    }
    $selected = @($workQueue) + @($retryQueues)
    foreach ($row in $selected) {
        $name = [string]$row.name
        $ready = [int]$row.messages_ready
        $unacked = [int]$row.messages_unacknowledged
        $consumers = [int]$row.consumers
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
    $queueTarget = [ordered]@{
        vhost = $Vhost
        node = $NodeName
        amqpHost = $AmqpHost
        amqpPort = $AmqpPort
        brokerBinding = $brokerBinding
        workQueue = $Queue
        retryQueuePrefix = $RetryQueuePrefix
        expectedRetryQueues = @($expectedRetryNames)
        foundRetryQueues = @($retryNames)
        workQueueFound = $true
        retryQueueCount = $retryQueues.Count
    }
    $brokerChecked = $true
}

$result = [ordered]@{
    schema = $SchemaName
    dbHost = $DbHost
    dbPort = $DbPort
    dbUser = $DbUser
    vhost = $(if ($Vhost) { $Vhost } else { $null })
    node = $(if ($NodeName) { $NodeName } else { 'default' })
    amqpHost = $AmqpHost
    amqpPort = $AmqpPort
    statePath = $(if ($StatePath) { $StatePath } else { $null })
    brokerChecked = $brokerChecked
    queueTarget = $queueTarget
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
    $result | ConvertTo-Json -Depth 10
    if (-not $result.pass) { exit 1 }
} else {
    Write-Host ("drain check: db={0}:{1}/{2} unpublished={3} publishing={4} processing={5} retry={6} intent={7} running={8} leases={9} queues={10}" -f `
        $DbHost, $DbPort, $SchemaName, $unpublished, $publishing, $processing, $retry, $intents, $running, $leases, $queues.Count)
    Write-Host ("retained: dead_outbox={0} terminal_consumption={1} terminal_tasks={2}" -f `
        $dead, $terminalConsumption, $terminalTasks)
    if ($blocking.Count -gt 0) {
        Write-Host ("blocking: {0}" -f ($blocking -join '; '))
    }
    if (-not $result.pass) {
        throw "拒绝切换/回退：仍有未收敛派发、执行、意图、租约或 Broker 消息；先 drain"
    }
}
Write-Host 'drain check passed'

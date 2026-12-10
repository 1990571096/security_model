param(
    [string]$NodeName = '',
    [string]$Vhost = '/',
    [string]$Queue = 'security-model.dispatch.worker',
    [string]$AmqpHost = '127.0.0.1',
    [int]$AmqpPort = 5672,
    [string]$SecretsPath = '',
    [string]$RabbitCtl = '',
    [long]$ExecutionTimeoutSeconds = 3600,
    [long]$ConsumptionClaimSeconds = 300,
    [long]$CleanupBudgetSeconds = 30,
    [long]$PersistBudgetSeconds = 30,
    [long]$AckBudgetSeconds = 30,
    [long]$MinimumConsumerTimeoutMs = 7200000,
    [int]$QueueWaitSeconds = 30,
    [switch]$AllowAnyVhost
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')

if (-not [string]::IsNullOrWhiteSpace($SecretsPath)) {
    $secrets = Get-R4Secret $SecretsPath
    $Vhost = $secrets.vhost
}
if ([string]::IsNullOrWhiteSpace($Vhost)) { $Vhost = '/' }
if ($Vhost -ne '/' -and -not $AllowAnyVhost) { Assert-R4Vhost $Vhost }
if ([string]::IsNullOrWhiteSpace($Queue)) { throw '需要 -Queue' }
if ($AmqpPort -lt 1 -or $AmqpPort -gt 65535) { throw "非法 AMQP 端口: $AmqpPort" }

$RabbitCtl = Resolve-R4RabbitCtl $RabbitCtl
$NodeName = Resolve-R4RabbitNode $RabbitCtl $NodeName
$brokerBinding = Assert-R4BrokerEndpointBinding $RabbitCtl $NodeName $AmqpHost $AmqpPort
$nodeTimeoutMs = Get-R4NodeConsumerTimeout $RabbitCtl $NodeName

$queueRow = $null
$queueDeadline = (Get-Date).AddSeconds([Math]::Max(0, $QueueWaitSeconds))
do {
    $queues = @(Get-R4QueueList $RabbitCtl $NodeName $Vhost)
    foreach ($row in $queues) {
        if ([string]$row.name -eq $Queue) {
            $queueRow = $row
            break
        }
    }
    if ($null -ne $queueRow) { break }
    if ((Get-Date) -ge $queueDeadline) { break }
    Start-Sleep -Seconds 2
} while ($true)
if ($null -eq $queueRow) {
    throw "Broker 可访问，但 vhost=$Vhost 中找不到队列 $Queue（等待 ${QueueWaitSeconds}s）；不能证明标准部署的 ACK 预算"
}

$effective = Get-R4EffectiveConsumerTimeout $queueRow $nodeTimeoutMs
$actual = [long]$effective.effectiveConsumerTimeoutMs
$amqpReachable = Test-R4TcpEndpoint -HostName $AmqpHost -Port $AmqpPort -TimeoutMs 3000
$requiredConsumerTimeoutMs = ($ExecutionTimeoutSeconds + $CleanupBudgetSeconds +
    $PersistBudgetSeconds + $AckBudgetSeconds) * 1000
$marginMs = $actual - $requiredConsumerTimeoutMs
$pass = ($amqpReachable -and $marginMs -ge 0 -and $actual -ge $MinimumConsumerTimeoutMs)

$budget = [ordered]@{
    brokerNode = $NodeName
    brokerBinding = $brokerBinding
    amqpHost = $AmqpHost
    amqpPort = $AmqpPort
    amqpReachable = $amqpReachable
    vhost = $Vhost
    queue = [ordered]@{
        name = [string]$queueRow.name
        messages = [int]$queueRow.messages
        ready = [int]$queueRow.messages_ready
        unacked = [int]$queueRow.messages_unacknowledged
        consumers = [int]$queueRow.consumers
        policy = [string]$queueRow.policy
    }
    nodeConsumerTimeoutMs = [long]$effective.nodeConsumerTimeoutMs
    queueArgumentConsumerTimeoutMs = $effective.queueArgumentConsumerTimeoutMs
    policyConsumerTimeoutMs = $effective.policyConsumerTimeoutMs
    effectiveConsumerTimeoutMs = $actual
    timeoutSource = [string]$effective.timeoutSource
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
    $observed = "effective={0}ms source={1} node={2}ms queueArg={3} policy={4} required={5}ms (execution={6}s cleanup={7}s persist={8}s ack={9}s) amqp={10}:{11} reachable={12} binding={13}" -f `
        $actual, $effective.timeoutSource, $effective.nodeConsumerTimeoutMs,
        $effective.queueArgumentConsumerTimeoutMs, $effective.policyConsumerTimeoutMs,
        $requiredConsumerTimeoutMs, $ExecutionTimeoutSeconds, $CleanupBudgetSeconds,
        $PersistBudgetSeconds, $AckBudgetSeconds, $AmqpHost, $AmqpPort, $amqpReachable,
        $brokerBinding.matchKind
    throw "Broker 健康且队列存在，但 ACK 预算不足：$observed"
}

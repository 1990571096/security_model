param(
    [int]$NodePort = 5673,
    [Parameter(Mandatory = $true)][string]$SecretsPath,
    [long]$ExecutionTimeoutSeconds = 3600,
    [long]$ConsumptionClaimSeconds = 300,
    [long]$MinimumConsumerTimeoutMs = 7200000
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')
$secrets = Get-R4Secret $SecretsPath
Assert-R4Vhost $secrets.vhost

$ctl = Join-Path $script:R4RabbitHome 'sbin\rabbitmqctl.bat'
if (!(Test-Path -LiteralPath $ctl)) { throw "rabbitmqctl 不存在: $ctl" }
$env:ERLANG_HOME = $script:R4ErlangHome
$env:Path = "$script:R4ErlangHome\bin;$env:Path"

$raw = & $ctl -n 'r4test@localhost' -q eval 'application:get_env(rabbit, consumer_timeout).' 2>&1 | Out-String
if ($LASTEXITCODE -ne 0) { throw "读取 consumer_timeout 失败: $raw" }
if ($raw -notmatch '(\d{4,})') { throw "无法从 rabbitmqctl 输出解析 consumer_timeout: $raw" }
$actual = [long]$Matches[1]

$budget = [ordered]@{
    brokerNode = 'r4test@localhost'
    brokerPort = $NodePort
    vhost = $secrets.vhost
    brokerConsumerTimeoutMs = $actual
    executionTimeoutSeconds = $ExecutionTimeoutSeconds
    consumptionClaimSeconds = $ConsumptionClaimSeconds
    ackSettleBudgetSeconds = [Math]::Max(0, ($actual / 1000) - $ExecutionTimeoutSeconds)
    minimumConsumerTimeoutMs = $MinimumConsumerTimeoutMs
    pass = ($actual -ge $MinimumConsumerTimeoutMs -and $actual -gt ($ExecutionTimeoutSeconds * 1000))
    raw = $raw.Trim()
}
$budget | ConvertTo-Json -Depth 4
if (-not $budget.pass) {
    throw "Broker consumer_timeout=$actual ms 未覆盖执行超时 ${ExecutionTimeoutSeconds}s + ACK/落库预算"
}

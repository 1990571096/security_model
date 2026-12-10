param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
. (Join-Path $PSScriptRoot 'SecurityModelStack.Common.ps1')

$failures = New-Object System.Collections.Generic.List[string]
function Assert-True([bool]$condition, [string]$message) {
    if (-not $condition) { $script:failures.Add($message) }
}

# 1) 参数引号化：含空格路径必须整体带引号，普通开关不能带引号。
$quoted = ConvertTo-ProcessArgument 'C:\path with space\security-model.jar'
Assert-True ($quoted -eq '"C:\path with space\security-model.jar"') "含空格路径未正确加引号: $quoted"
$plain = ConvertTo-ProcessArgument '-jar'
Assert-True ($plain -eq '-jar') "普通参数被错误加引号: $plain"

# 2) 默认值必须一致：无参数运行应落到 rabbit + all（单 API + 单 Worker），而不是被自身校验拒绝。
$tokens = $null
$parseErrors = $null
$startAst = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors -and $parseErrors.Count -gt 0) {
    throw "Start-SecurityModelStack.ps1 解析失败: $($parseErrors[0].Message)"
}
$defaults = @{}
foreach ($parameter in $startAst.ParamBlock.Parameters) {
    $name = $parameter.Name.VariablePath.UserPath
    if ($parameter.DefaultValue) {
        $defaults[$name] = $parameter.DefaultValue.Extent.Text.Trim().Trim("'").Trim('"')
    }
}
Assert-True ($defaults['Mode'] -eq 'rabbit') "Start 默认 Mode 不是 rabbit: $($defaults['Mode'])"
Assert-True ($defaults['Role'] -eq 'all') "Start 默认 Role 不是 all: $($defaults['Role'])"

# 3) 身份校验失败必须拒绝停止并保留 state。当前 pwsh 不是 java，且伪造 state 指向自己。
$stateRoot = Join-Path ([IO.Path]::GetTempPath()) "security-model-scripttest-$PID"
New-Item -ItemType Directory -Force -Path $stateRoot | Out-Null
$statePath = Join-Path $stateRoot 'state.json'
$current = Get-Process -Id $PID
$cim = Get-CimInstance Win32_Process -Filter "ProcessId=$PID" -ErrorAction SilentlyContinue
$state = [ordered]@{
    mode = 'db'
    role = 'api'
    schema = 'security_model_deploy_ci'
    dbHost = '127.0.0.1'
    dbPort = 3306
    dbUser = 'root'
    processes = @([ordered]@{
        name = 'api'
        role = 'api'
        pid = $PID
        port = 18299
        processStartTime = $current.StartTime.ToUniversalTime().ToString('o')
        executablePath = $current.Path
        commandLine = if ($cim) { $cim.CommandLine } else { '' }
        jarPath = 'C:\tmp\security-model-dummy.jar'
    })
}
$state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $statePath -Encoding utf8

$output = & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'Stop-SecurityModelStack.ps1') `
    -StateRoot $stateRoot -Force 2>&1 | Out-String
$stopExit = $LASTEXITCODE
Assert-True ($stopExit -ne 0) "伪造身份在 -Force 下仍被接受停止"
Assert-True (Test-Path -LiteralPath $statePath) "身份校验失败后 state.json 被删除"
Assert-True ($output -match '不是 java 进程') "缺少身份拒绝原因: $output"
Assert-True ([bool](Get-Process -Id $PID -ErrorAction SilentlyContinue)) "身份校验失败后当前测试进程被误杀"
Remove-Item -LiteralPath $stateRoot -Recurse -Force -ErrorAction SilentlyContinue

# 4) JSON ISO 时间被 PowerShell 转为 DateTime 后仍必须按 UTC 比较，不能偏移本地时区。
$stopAst = [System.Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $PSScriptRoot 'Stop-SecurityModelStack.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors -and $parseErrors.Count -gt 0) {
    throw "Stop-SecurityModelStack.ps1 解析失败: $($parseErrors[0].Message)"
}
$timeFunction = $stopAst.Find(
    { param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Convert-RecordedStartTimeToUtc' },
    $true
)
if (-not $timeFunction) { throw 'Stop 脚本缺少 UTC 启动时间转换函数' }
Invoke-Expression $timeFunction.Extent.Text
$utcSample = '2026-12-09T07:41:38.3288034Z'
$parsedSample = ('{"time":"' + $utcSample + '"}' | ConvertFrom-Json).time
$normalizedSample = Convert-RecordedStartTimeToUtc $parsedSample
Assert-True ([Math]::Abs(($normalizedSample - [DateTimeOffset]::Parse($utcSample).UtcDateTime).TotalSeconds) -lt 0.001) `
    "JSON UTC 时间被错误转换: parsed=$parsedSample normalized=$normalizedSample"

# 5) Rabbit state 不能跳过 Broker 检查；显式只传 5s 不能缩小标准重试队列范围。
$gateStateRoot = Join-Path ([IO.Path]::GetTempPath()) "security-model-gate-test-$PID"
New-Item -ItemType Directory -Force -Path $gateStateRoot | Out-Null
$gateStatePath = Join-Path $gateStateRoot 'state.json'
[ordered]@{
    mode = 'rabbit'
    role = 'all'
    schema = 'security_model_r4_deploy_ci'
    rabbitHost = '127.0.0.1'
    rabbitPort = 5673
    rabbitNode = 'r4test@localhost'
    dispatchQueue = 'security-model.dispatch.worker'
    retryQueuePrefix = 'security-model.dispatch.retry.'
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $gateStatePath -Encoding utf8
$skipOut = & pwsh -NoProfile -File (Join-Path $PSScriptRoot '..\r4\R4.DrainCheck.ps1') `
    -SchemaName security_model_r4_deploy_ci -StatePath $gateStatePath `
    -RootPassword dummy -SkipBroker -AsJson 2>&1 | Out-String
Assert-True ($LASTEXITCODE -ne 0) 'Rabbit state 使用 -SkipBroker 仍被放行'
Assert-True ($skipOut -match '拒绝 -SkipBroker') "缺少 Rabbit -SkipBroker 拒绝原因: $skipOut"
$shrinkOut = & pwsh -NoProfile -File (Join-Path $PSScriptRoot '..\r4\R4.DrainCheck.ps1') `
    -SchemaName security_model_r4_deploy_ci -StatePath $gateStatePath `
    -RootPassword dummy -RetryQueueSuffixes 5s -AsJson 2>&1 | Out-String
Assert-True ($LASTEXITCODE -ne 0) '显式只传 5s 仍缩小标准重试队列检查'
Assert-True ($shrinkOut -match '不能缩小检查范围') "缺少重试队列收缩拒绝原因: $shrinkOut"
$drainSource = Get-Content -LiteralPath (Join-Path $PSScriptRoot '..\r4\R4.DrainCheck.ps1') -Raw
Assert-True ($drainSource -match [regex]::Escape("`$requiredRetrySuffixes = @('1s', '5s', '30s', '120s')")) `
    'DrainCheck 标准重试队列未包含 .1s；M3 拓扑会漏检 1 秒重试积压'

# 6) 远端节点必须先被拒绝，不能拿它的回环监听冒充本机 Broker。
. (Join-Path $PSScriptRoot '..\r4\R4.Common.ps1')
$remoteRejected = $false
try {
    Assert-R4BrokerEndpointBinding -RabbitCtl (Join-Path $gateStateRoot 'missing-rabbitmqctl.bat') `
        -NodeName 'rabbit@remote.invalid' -AmqpHost '127.0.0.1' -AmqpPort 5672 | Out-Null
} catch {
    $remoteRejected = $_.Exception.Message -match '不属于本机'
}
Assert-True $remoteRejected '远端 Broker 节点未被拒绝'

# 7) 同机同端口必须按精确 IP 匹配；通配监听按地址族和本机地址校验。
$fakeRoot = Join-Path $gateStateRoot 'fake-rabbit'
New-Item -ItemType Directory -Force -Path $fakeRoot | Out-Null
$fakeCtl = Join-Path $fakeRoot 'rabbitmqctl.bat'
$fakeDiag = Join-Path $fakeRoot 'rabbitmq-diagnostics.bat'
Set-Content -LiteralPath $fakeCtl -Value '@echo off' -Encoding ascii
function Set-FakeR4Listener([string]$Interface) {
    @"
@echo off
echo Interface: $Interface, port: 56149, protocol: amqp
"@ | Set-Content -LiteralPath $fakeDiag -Encoding ascii
}
function Test-FakeBindingRejects([string]$Interface, [string]$Target) {
    Set-FakeR4Listener $Interface
    try {
        Assert-R4BrokerEndpointBinding -RabbitCtl $fakeCtl -NodeName 'r4test@localhost' `
            -AmqpHost $Target -AmqpPort 56149 | Out-Null
        return $false
    } catch {
        return ($_.Exception.Message -match 'Broker 目标不一致')
    }
}
Assert-True (Test-FakeBindingRejects '0.0.0.0' '::1') '0.0.0.0:56149 被错误接受为 ::1:56149'
Assert-True (Test-FakeBindingRejects '127.0.0.1' '127.0.0.2') '127.0.0.1:56149 被错误接受为 127.0.0.2:56149'
Set-FakeR4Listener '127.0.0.1'
$sameBinding = Assert-R4BrokerEndpointBinding -RabbitCtl $fakeCtl -NodeName 'r4test@localhost' `
    -AmqpHost '127.0.0.1' -AmqpPort 56149
Assert-True ($sameBinding.verified -eq $true) '同地址同端口未被接受'
Assert-True ($sameBinding.amqpHost -eq '127.0.0.1') '绑定结果未返回规范地址'

$ambiguousTargetRejected = $false
try {
    Assert-R4BrokerEndpointBinding -RabbitCtl $fakeCtl -NodeName 'r4test@localhost' `
        -AmqpHost '0177.0.0.1' -AmqpPort 56149 | Out-Null
} catch {
    $ambiguousTargetRejected = $_.Exception.Message -match '有歧义'
}
Assert-True $ambiguousTargetRejected '门禁未拒绝有歧义的 AMQP 目标 0177.0.0.1'

# 7) 有歧义的 IPv4 文本必须在启动进程前被拒绝，避免 PowerShell 与 JDK 解析成不同地址。
$ambiguousRejected = $false
try {
    Resolve-R4CanonicalIpText '0177.0.0.1' | Out-Null
} catch {
    $ambiguousRejected = $_.Exception.Message -match '有歧义'
}
Assert-True $ambiguousRejected '0177.0.0.1 未被识别为有歧义的 IP 文本'
Assert-True ((Resolve-R4CanonicalIpText '127.0.0.1') -eq '127.0.0.1') '规范 IPv4 未返回原地址'
Assert-True ((Format-R4SpringRabbitAddress '127.0.0.1' 5673) -eq '127.0.0.1:5673') 'Spring Rabbit IPv4 地址格式不正确'
Assert-True ((Format-R4SpringRabbitAddress '0:0:0:0:0:0:0:1' 5673) -eq '[::1]:5673') 'Spring Rabbit IPv6 地址未加方括号'

$ambiguousRoot = Join-Path ([IO.Path]::GetTempPath()) "security-model-ambiguous-start-$PID"
Remove-Item -LiteralPath $ambiguousRoot -Recurse -Force -ErrorAction SilentlyContinue
$ambiguousStart = & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') `
    -Mode rabbit -SchemaName security_model -StateRoot $ambiguousRoot `
    -RabbitHost '0177.0.0.1' -ApiPort 30971 -WorkerPort 30972 2>&1 | Out-String
Assert-True ($LASTEXITCODE -ne 0) '有歧义的 RabbitHost 未被启动脚本拒绝'
Assert-True ($ambiguousStart -match '有歧义') "启动脚本未给出有歧义 IP 的拒绝原因: $ambiguousStart"
Assert-True ($ambiguousStart -notmatch 'api starting|worker starting') '有歧义的 RabbitHost 已在报错前启动进程'
Assert-True (!(Test-Path -LiteralPath (Join-Path $ambiguousRoot 'state.json'))) '有歧义的 RabbitHost 仍写出了 state.json'
Remove-Item -LiteralPath $ambiguousRoot -Recurse -Force -ErrorAction SilentlyContinue

# 8) M2 多实例入口：端口冲突必须在创建目录、启动进程前拒绝；已有 state 不得覆盖。
$m2PortRoot = Join-Path ([IO.Path]::GetTempPath()) "security-model-m2-ports-$PID"
Remove-Item -LiteralPath $m2PortRoot -Recurse -Force -ErrorAction SilentlyContinue
$m2PortOut = & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'Start-SecurityModelMultiInstance.ps1') `
    -SchemaName security_model_m2_ci -StateRoot $m2PortRoot `
    -LbPort 30980 -ApiAPort 30981 -ApiBPort 30981 -WorkerPort 30983 2>&1 | Out-String
Assert-True ($LASTEXITCODE -ne 0) 'M2 重复 API 端口未被拒绝'
Assert-True ($m2PortOut -match '端口必须互不相同') "M2 端口冲突缺少明确原因: $m2PortOut"
Assert-True (!(Test-Path -LiteralPath $m2PortRoot)) 'M2 端口冲突仍创建了 StateRoot'

$m2ExistingRoot = Join-Path ([IO.Path]::GetTempPath()) "security-model-m2-existing-$PID"
New-Item -ItemType Directory -Force -Path $m2ExistingRoot | Out-Null
'{}' | Set-Content -LiteralPath (Join-Path $m2ExistingRoot 'state.json') -Encoding utf8
$m2ExistingOut = & pwsh -NoProfile -File (Join-Path $PSScriptRoot 'Start-SecurityModelMultiInstance.ps1') `
    -SchemaName security_model_m2_ci -StateRoot $m2ExistingRoot `
    -DbPassword dummy -JwtSecret ('x' * 32) 2>&1 | Out-String
Assert-True ($LASTEXITCODE -ne 0) 'M2 已有 state 仍被允许启动'
Assert-True ($m2ExistingOut -match '已有运行记录') "M2 已有 state 缺少拒绝原因: $m2ExistingOut"
Assert-True ((Get-Content -LiteralPath (Join-Path $m2ExistingRoot 'state.json') -Raw).Trim() -eq '{}') 'M2 已有 state 被覆盖'
Remove-Item -LiteralPath $m2ExistingRoot -Recurse -Force -ErrorAction SilentlyContinue

Remove-Item -LiteralPath $gateStateRoot -Recurse -Force -ErrorAction SilentlyContinue

if ($failures.Count -gt 0) {
    foreach ($failure in $failures) { Write-Host "FAIL $failure" }
    exit 1
}
Write-Host 'deployment script targeted checks OK: quoting, defaults, identity refusal, state retention, gate fail-closed, m2 port/state guards'
exit 0

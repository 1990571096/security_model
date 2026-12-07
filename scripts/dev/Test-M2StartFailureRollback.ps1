param(
    [string]$SchemaName = 'security_model_r4_m2_20261207',
    [string]$RootPassword = $env:MYSQL_IT_PASSWORD,
    [string]$JwtSecret = $env:SECURITY_MODEL_JWT_SECRET,
    [string]$StateRoot = '',
    [string]$JarPath = '',
    [string]$PythonExecutable = 'python',
    [string]$RabbitHost = '127.0.0.1',
    [int]$RabbitPort = 5673,
    [string]$RabbitUser = 'guest',
    [string]$RabbitPassword = 'guest',
    [string]$RabbitVhost = '/',
    [string]$RabbitNode = '',
    [string]$RabbitCtl = '',
    [int]$LbPort = 31280,
    [int]$ApiAPort = 31281,
    [int]$ApiBPort = 31282,
    [int]$WorkerPort = 31283
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    $StateRoot = Join-Path $repoRoot 'tmp\deploy-stack\m2-failure-test'
}
$StateRoot = [IO.Path]::GetFullPath($StateRoot)
if ([string]::IsNullOrWhiteSpace($RootPassword)) { throw '需要 MYSQL_IT_PASSWORD 或 -RootPassword' }
if ([string]::IsNullOrWhiteSpace($JwtSecret)) { throw '需要 SECURITY_MODEL_JWT_SECRET 或 -JwtSecret' }
if ([string]::IsNullOrWhiteSpace($RabbitNode)) { throw '需要 -RabbitNode' }
if ([string]::IsNullOrWhiteSpace($RabbitCtl)) { throw '需要 -RabbitCtl' }
if ([string]::IsNullOrWhiteSpace($JarPath)) {
    $JarPath = Join-Path $repoRoot 'migration-backend\target\security-model-backend-0.1.0-SNAPSHOT.jar'
}
$JarPath = (Resolve-Path -LiteralPath $JarPath).Path
$startScript = Join-Path $PSScriptRoot 'Start-SecurityModelMultiInstance.ps1'

function Test-PortListening([int]$Port) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

function Start-DummyListener([int]$Port) {
    $process = Start-Process -FilePath $PythonExecutable `
        -ArgumentList @('-m', 'http.server', "$Port", '--bind', '127.0.0.1') `
        -WorkingDirectory $repoRoot -PassThru `
        -RedirectStandardOutput (Join-Path $env:TEMP "m2-fail-listen-$Port.out") `
        -RedirectStandardError (Join-Path $env:TEMP "m2-fail-listen-$Port.err")
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline) {
        if (Test-PortListening $Port) { return $process }
        Start-Sleep -Milliseconds 200
    }
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    throw "测试监听未能在端口 $Port 启动"
}

function Stop-DummyListener($Process, [int]$Port) {
    if ($Process -and -not $Process.HasExited) {
        Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
    }
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline -and (Test-PortListening $Port)) { Start-Sleep -Milliseconds 200 }
}

function Get-FailureRoot([string]$Root) {
    return @(Get-ChildItem -Directory -Path (Split-Path -Parent $Root) -Filter ((Split-Path -Leaf $Root) + '.failed.*') |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName)
}

function Assert-NoManagedProcess([string]$Root) {
    $escaped = [Regex]::Escape($Root)
    $left = @(Get-CimInstance Win32_Process -Filter "Name='java.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match $escaped })
    if ($left.Count -gt 0) {
        throw "启动失败回滚后仍有 java 进程: $($left.ProcessId -join ',')"
    }
}

function Invoke-StartExpectFailure([string]$Root, [string]$CaseName, [int]$BlockedPort) {
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
    $before = @(Get-ChildItem -Directory -Path (Split-Path -Parent $Root) -Filter ((Split-Path -Leaf $Root) + '.failed.*') -ErrorAction SilentlyContinue).Count
    $listener = Start-DummyListener $BlockedPort
    try {
        $output = & pwsh -NoProfile -File $startScript -SchemaName $SchemaName `
            -StateRoot $Root -JarPath $JarPath -PythonExecutable $PythonExecutable `
            -DbPassword $RootPassword -JwtSecret $JwtSecret `
            -RabbitHost $RabbitHost -RabbitPort $RabbitPort -RabbitUser $RabbitUser `
            -RabbitPassword $RabbitPassword -RabbitVhost $RabbitVhost `
            -RabbitNode $RabbitNode -RabbitCtl $RabbitCtl `
            -LbPort $LbPort -ApiAPort $ApiAPort -ApiBPort $ApiBPort -WorkerPort $WorkerPort 2>&1
        $exit = $LASTEXITCODE
        $text = ($output | Out-String)
    } finally {
        Stop-DummyListener $listener $BlockedPort
    }
    if ($exit -eq 0) { throw "$CaseName 预期失败但启动成功" }
    if ($text -notmatch 'M2 启动失败，已回滚本次启动的进程') {
        throw "$CaseName 缺少整体回滚提示: $text"
    }
    $failureRoot = Get-FailureRoot $Root
    if (-not $failureRoot) { throw "$CaseName 未归档失败现场" }
    if (Test-Path -LiteralPath (Join-Path $Root 'state.json')) { throw "$CaseName 失败后仍残留 state.json" }
    Assert-NoManagedProcess $failureRoot
    foreach ($port in @($LbPort, $ApiAPort, $ApiBPort, $WorkerPort)) {
        if ($port -eq $BlockedPort) { continue }
        if (Test-PortListening $port) { throw "$CaseName 失败后端口 $port 仍被占用" }
    }
    return [ordered]@{
        case = $CaseName
        blockedPort = $BlockedPort
        exitCode = $exit
        rollback = 'ok'
        failureRoot = $failureRoot
    }
}

$results = [ordered]@{}
$results.apiBPortOccupied = Invoke-StartExpectFailure $StateRoot 'api-b-port-occupied' $ApiBPort

# 同一 state root 必须可直接重试。用不存在的 jar 让重试停在参数校验，
# 只要不是“已有运行记录”就证明失败回滚没有留下阻止重试的 state。
$missingJar = Join-Path $repoRoot 'tmp\does-not-exist-m2.jar'
$retryOutput = & pwsh -NoProfile -File $startScript -SchemaName $SchemaName `
    -StateRoot $StateRoot -JarPath $missingJar -PythonExecutable $PythonExecutable `
    -DbPassword $RootPassword -JwtSecret $JwtSecret `
    -RabbitHost $RabbitHost -RabbitPort $RabbitPort -RabbitUser $RabbitUser `
    -RabbitPassword $RabbitPassword -RabbitVhost $RabbitVhost `
    -RabbitNode $RabbitNode -RabbitCtl $RabbitCtl `
    -LbPort $LbPort -ApiAPort $ApiAPort -ApiBPort $ApiBPort -WorkerPort $WorkerPort 2>&1
$retryExit = $LASTEXITCODE
$retryText = ($retryOutput | Out-String)
if ($retryExit -eq 0 -or $retryText -match '已有运行记录') {
    throw "失败现场阻止了同一 StateRoot 重试: $retryText"
}
if ($retryText -notmatch '后端 jar 不存在') {
    throw "重试未走到预期的 jar 校验: $retryText"
}
$results.retrySameStateRoot = [ordered]@{ directRetry = 'allowed'; stoppedAt = 'jar validation' }

Remove-Item -LiteralPath $StateRoot -Recurse -Force -ErrorAction SilentlyContinue
$results.lbPortOccupied = Invoke-StartExpectFailure $StateRoot 'lb-port-occupied' $LbPort
$results.passed = $true
$results | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $repoRoot 'tmp\m2-start-failure-rollback.json') -Encoding utf8
$results | ConvertTo-Json -Depth 6
exit 0

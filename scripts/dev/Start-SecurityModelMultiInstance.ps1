param(
    [string]$SchemaName = 'security_model',
    [int]$LbPort = 31080,
    [int]$ApiAPort = 31081,
    [int]$ApiBPort = 31082,
    [int]$WorkerPort = 31083,
    [string]$DbHost = '127.0.0.1',
    [int]$DbPort = 3306,
    [string]$DbUser = 'root',
    [string]$DbPassword = $env:MYSQL_IT_PASSWORD,
    [string]$JwtSecret = $env:SECURITY_MODEL_JWT_SECRET,
    [string]$RabbitHost = '127.0.0.1',
    [int]$RabbitPort = 5673,
    [string]$RabbitUser = 'guest',
    [string]$RabbitPassword = 'guest',
    [string]$RabbitVhost = '/',
    [string]$RabbitNode = '',
    [string]$RabbitCtl = '',
    [string]$DispatchQueue = 'security-model.dispatch.worker',
    [string]$RetryQueuePrefix = 'security-model.dispatch.retry.',
    [string]$StateRoot = '',
    [string]$JarPath = '',
    [int]$QuotaMaxRunningTasks = 4,
    [int]$QuotaMaxRunningTasksPerUser = 2,
    [string]$PythonExecutable = 'python',
    [int]$HealthTimeoutSeconds = 180,
    [switch]$PrepareDatabase
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$ports = @($LbPort, $ApiAPort, $ApiBPort, $WorkerPort)
if (@($ports | Where-Object { $_ -lt 1 -or $_ -gt 65535 }).Count -gt 0) {
    throw "M2 端口必须在 1..65535: $($ports -join ',')"
}
if (@($ports | Select-Object -Unique).Count -ne $ports.Count) {
    throw "M2 的 LB、API A、API B、Worker 端口必须互不相同: $($ports -join ',')"
}
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    $StateRoot = Join-Path $repoRoot ("tmp\deploy-stack\{0}\m2" -f $SchemaName)
}
$StateRoot = [IO.Path]::GetFullPath($StateRoot)
if (Test-Path -LiteralPath $StateRoot) {
    $existing = @(Get-ChildItem -LiteralPath $StateRoot -Recurse -File -Filter state.json -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) {
        throw "M2 StateRoot 已有运行记录，先停止: $StateRoot"
    }
}
New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null
if ([string]::IsNullOrWhiteSpace($DbPassword)) { throw '需要 MYSQL_IT_PASSWORD 或 -DbPassword' }
if ([string]::IsNullOrWhiteSpace($JwtSecret) -or $JwtSecret.Length -lt 32) {
    throw '需要至少 32 字节的 SECURITY_MODEL_JWT_SECRET 或 -JwtSecret'
}
if ([string]::IsNullOrWhiteSpace($JarPath)) {
    $JarPath = Join-Path $repoRoot 'migration-backend\target\security-model-backend-0.1.0-SNAPSHOT.jar'
}
if (!(Test-Path -LiteralPath $JarPath)) { throw "后端 jar 不存在，先 mvn package: $JarPath" }
$JarPath = (Resolve-Path -LiteralPath $JarPath).Path

if ($PrepareDatabase) {
    & (Join-Path $PSScriptRoot '..\r4\R4.PrepareDatabase.ps1') -SchemaName $SchemaName `
        -RootPassword $DbPassword -DbHost $DbHost -DbPort $DbPort -DbUser $DbUser
}

$common = @{
    Mode = 'rabbit'
    SchemaName = $SchemaName
    DbHost = $DbHost
    DbPort = $DbPort
    DbUser = $DbUser
    DbPassword = $DbPassword
    JwtSecret = $JwtSecret
    RabbitHost = $RabbitHost
    RabbitPort = $RabbitPort
    RabbitUser = $RabbitUser
    RabbitPassword = $RabbitPassword
    RabbitVhost = $RabbitVhost
    RabbitNode = $RabbitNode
    RabbitCtl = $RabbitCtl
    DispatchQueue = $DispatchQueue
    RetryQueuePrefix = $RetryQueuePrefix
    JarPath = $JarPath
    HealthTimeoutSeconds = $HealthTimeoutSeconds
    QuotaMaxRunningTasks = $QuotaMaxRunningTasks
    QuotaMaxRunningTasksPerUser = $QuotaMaxRunningTasksPerUser
    PythonExecutable = $PythonExecutable
}
$apiAState = Join-Path $StateRoot 'api-a'
$apiBState = Join-Path $StateRoot 'api-b'
$workerState = Join-Path $StateRoot 'worker'
$lb = $null

function Invoke-M2StartRollback([string]$Reason) {
    if ($script:lb -and -not $script:lb.HasExited) {
        Stop-Process -Id $script:lb.Id -Force -ErrorAction SilentlyContinue
    }
    try {
        & (Join-Path $PSScriptRoot 'Stop-SecurityModelStack.ps1') `
            -StateRoot $StateRoot -Force -DbPassword $DbPassword
    } catch {
        Write-Warning "M2 启动回滚停止进程失败: $($_.Exception.Message)"
    }
    $failedRoot = "$StateRoot.failed." + (Get-Date -Format 'yyyyMMddHHmmssfff')
    if (Test-Path -LiteralPath $StateRoot) {
        try {
            Move-Item -LiteralPath $StateRoot -Destination $failedRoot
        } catch {
            Write-Warning "M2 启动回滚归档 state 失败: $($_.Exception.Message)"
        }
    }
    New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null
    throw "M2 启动失败，已回滚本次启动的进程；失败现场=$failedRoot；原因=$Reason"
}

try {
    Write-Host "starting api-a instanceId=api-a port=$ApiAPort"
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @common -Role api -ApiPort $ApiAPort -WorkerPort $WorkerPort -StateRoot $apiAState -InstanceId 'api-a'
    Write-Host "starting api-b instanceId=api-b port=$ApiBPort"
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @common -Role api -ApiPort $ApiBPort -WorkerPort $WorkerPort -StateRoot $apiBState -InstanceId 'api-b'
    Write-Host "starting single worker instanceId=worker-m2 port=$WorkerPort"
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @common -Role worker -ApiPort $ApiAPort -WorkerPort $WorkerPort -StateRoot $workerState -InstanceId 'worker-m2'

    $python = (Get-Command $PythonExecutable -ErrorAction Stop).Source
    $lbLog = Join-Path $StateRoot 'load-balancer.jsonl'
    $lbOut = Join-Path $StateRoot 'load-balancer.out.log'
    $lbErr = Join-Path $StateRoot 'load-balancer.err.log'
    $lbArgs = @(
        (Join-Path $PSScriptRoot 'm2_lb.py'),
        '--listen', "127.0.0.1:$LbPort",
        '--backend', "api-a=127.0.0.1:$ApiAPort",
        '--backend', "api-b=127.0.0.1:$ApiBPort",
        '--log', $lbLog
    )
    $lb = Start-Process -FilePath $python -ArgumentList $lbArgs -WorkingDirectory $repoRoot `
        -RedirectStandardOutput $lbOut -RedirectStandardError $lbErr -PassThru
    $deadline = (Get-Date).AddSeconds(30)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $status = Invoke-RestMethod -Uri "http://127.0.0.1:$LbPort/__lb/status" -TimeoutSec 3
            $up = @($status.backends | Where-Object { $_.up })
            if ($up.Count -eq 2) { $ready = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) {
        throw "M2 负载均衡未在两个 API 上就绪，LB pid=$($lb.Id)，日志=$lbOut"
    }

    $apiA = Get-Content -LiteralPath (Join-Path $apiAState 'state.json') -Raw | ConvertFrom-Json
    $apiB = Get-Content -LiteralPath (Join-Path $apiBState 'state.json') -Raw | ConvertFrom-Json
    $worker = Get-Content -LiteralPath (Join-Path $workerState 'state.json') -Raw | ConvertFrom-Json
    $topology = [ordered]@{
        schema = $SchemaName
        mode = 'rabbit'
        topology = 'lb + 2 api + 2 relay candidates + 1 worker'
        instanceIds = @{ apiA = $apiA.instanceId; apiB = $apiB.instanceId; worker = $worker.instanceId }
        lb = [ordered]@{ port = $LbPort; pid = $lb.Id; executable = $python; statusUrl = "http://127.0.0.1:$LbPort/__lb/status" }
        apiA = [ordered]@{ port = $ApiAPort; pid = $apiA.processes[0].pid; stateRoot = $apiAState }
        apiB = [ordered]@{ port = $ApiBPort; pid = $apiB.processes[0].pid; stateRoot = $apiBState }
        worker = [ordered]@{ port = $WorkerPort; pid = $worker.processes[0].pid; stateRoot = $workerState }
        rabbit = [ordered]@{ host = $RabbitHost; port = $RabbitPort; vhost = $RabbitVhost }
        quota = [ordered]@{ maxRunningTasks = $QuotaMaxRunningTasks; maxRunningTasksPerUser = $QuotaMaxRunningTasksPerUser }
        startedAt = (Get-Date).ToString('o')
        jarPath = $JarPath
        log = $lbLog
    }
    $topology | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $StateRoot 'topology.json') -Encoding utf8
} catch {
    Invoke-M2StartRollback $_.Exception.Message
}
Write-Host "M2 stack ready: lb=http://127.0.0.1:$LbPort api-a=$ApiAPort api-b=$ApiBPort worker=$WorkerPort state=$StateRoot"

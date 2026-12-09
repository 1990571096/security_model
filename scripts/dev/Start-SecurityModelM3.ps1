param(
    [ValidateSet('DualSlot', 'SameSlot')][string]$Topology = 'DualSlot',
    [string]$SchemaName = 'security_model_r4_m3_20261208',
    [int]$LbPort = 31080,
    [int]$ApiAPort = 31081,
    [int]$ApiBPort = 31082,
    [int]$Worker1Port = 31083,
    [int]$Worker2Port = 31084,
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
    [string]$StateRoot = '',
    [string]$JarPath = '',
    [string]$PythonExecutable = 'python',
    [int]$HealthTimeoutSeconds = 180,
    [int]$StubSeconds = 3,
    [int]$WorkerClaimSeconds = 0,
    [int]$Worker1DbPort = 0,
    [int]$GpuLeaseTtlSeconds = 0,
    [int]$GpuHeartbeatMs = 0,
    [int]$GpuBlockedProbeMs = 0,
    [int]$GpuBlockedProbeInitialDelayMs = 0,
    [int]$OwnershipHeartbeatMs = 0,
    [switch]$PrepareDatabase
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$ports = @($LbPort, $ApiAPort, $ApiBPort, $Worker1Port, $Worker2Port)
if (@($ports | Where-Object { $_ -lt 1 -or $_ -gt 65535 }).Count -gt 0) {
    throw "M3 端口必须在 1..65535: $($ports -join ',')"
}
if (@($ports | Select-Object -Unique).Count -ne $ports.Count) {
    throw "M3 的 LB、API A/B、Worker1/2 端口必须互不相同: $($ports -join ',')"
}
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    $StateRoot = Join-Path $repoRoot ("tmp\deploy-stack\{0}\m3-{1}" -f $SchemaName, $Topology.ToLowerInvariant())
}
$StateRoot = [IO.Path]::GetFullPath($StateRoot)
if (Test-Path -LiteralPath $StateRoot) {
    $existing = @(Get-ChildItem -LiteralPath $StateRoot -Recurse -File -Filter state.json -ErrorAction SilentlyContinue)
    if ($existing.Count -gt 0) {
        throw "M3 StateRoot 已有运行记录，先停止: $StateRoot"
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
$stub = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'm3_01_stub.py')).Path

if ($PrepareDatabase) {
    & (Join-Path $PSScriptRoot '..\r4\R4.PrepareDatabase.ps1') -SchemaName $SchemaName `
        -RootPassword $DbPassword -DbHost $DbHost -DbPort $DbPort -DbUser $DbUser `
        -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'
}

$stamp = Get-Date -Format 'yyyyMMddHHmmss'
$queue = "security-model.m3.dispatch.worker.$stamp"
$retryPrefix = "security-model.m3.dispatch.retry.$stamp."
$exchange = "security-model.m3.dispatch.exchange.$stamp"
$routingKey = "task.m3.$stamp.dispatch"
$deadLetterExchange = "security-model.m3.dlx.$stamp"
$deadLetterQueue = "security-model.m3.dlq.$stamp"
$deadLetterRoutingKey = "task.m3.$stamp.dead"
$slot1 = if ($Topology -eq 'DualSlot') { 'm3-slot-a' } else { 'm3-slot-shared' }
$slot2 = if ($Topology -eq 'DualSlot') { 'm3-slot-b' } else { 'm3-slot-shared' }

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
    DispatchQueue = $queue
    RetryQueuePrefix = $retryPrefix
    DispatchExchange = $exchange
    DispatchRoutingKey = $routingKey
    DeadLetterExchange = $deadLetterExchange
    DeadLetterQueue = $deadLetterQueue
    DeadLetterRoutingKey = $deadLetterRoutingKey
    JarPath = $JarPath
    HealthTimeoutSeconds = $HealthTimeoutSeconds
    QuotaMaxRunningTasks = 10
    QuotaMaxRunningTasksPerUser = 10
    PythonExecutable = $PythonExecutable
    PythonScript = $stub
    FingerprintWorkspace = "worker-local/$SchemaName"
}
$apiAState = Join-Path $StateRoot 'api-a'
$apiBState = Join-Path $StateRoot 'api-b'
$worker1State = Join-Path $StateRoot 'worker-1'
$worker2State = Join-Path $StateRoot 'worker-2'
$sharedArtifactRoot = Join-Path $StateRoot 'shared-artifacts'
$lb = $null

function Invoke-M3StartRollback([string]$Reason) {
    if ($script:lb -and -not $script:lb.HasExited) {
        Stop-Process -Id $script:lb.Id -Force -ErrorAction SilentlyContinue
    }
    try {
        & (Join-Path $PSScriptRoot 'Stop-SecurityModelStack.ps1') `
            -StateRoot $StateRoot -Force -DbPassword $DbPassword
    } catch {
        Write-Warning "M3 启动回滚停止进程失败: $($_.Exception.Message)"
    }
    $failedRoot = "$StateRoot.failed." + (Get-Date -Format 'yyyyMMddHHmmssfff')
    if (Test-Path -LiteralPath $StateRoot) {
        try { Move-Item -LiteralPath $StateRoot -Destination $failedRoot }
        catch { Write-Warning "M3 启动回滚归档 state 失败: $($_.Exception.Message)" }
    }
    New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null
    throw "M3 启动失败，已回滚本次启动的进程；失败现场=$failedRoot；原因=$Reason"
}

function Start-M3Worker([string]$name, [int]$port, [string]$slot, [string]$lockName,
                        [string]$workerId, [string]$stateRoot, [string]$marker,
                        [int]$dbPortOverride = 0) {
    $workerEnv = @{
        R4_PYTHON_MODE = 'sleep'
        R4_PYTHON_SLEEP_SECONDS = ([string]$StubSeconds)
        M3_STUB_SECONDS = ([string]$StubSeconds)
        M3_STUB_MARKER = $marker
        M3_STUB_WORKER_ID = $workerId
    }
    $workerCommon = $common.Clone()
    $effectiveDbPort = $DbPort
    if ($dbPortOverride -gt 0) {
        $effectiveDbPort = $dbPortOverride
        # Only this Worker is pointed at the cuttable proxy; API and the other Worker keep
        # the direct database port so the outage stays scoped to one instance.
        $workerCommon.DbPort = $dbPortOverride
    }
    Write-Host "starting $name workerId=$workerId port=$port slot=$slot lock=$lockName stub=$StubSeconds s claim=$WorkerClaimSeconds s dbPort=$effectiveDbPort"
    $workspace = Join-Path $stateRoot 'executor'
    New-Item -ItemType Directory -Force -Path $workspace | Out-Null
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @workerCommon `
        -Role worker -WorkerPort $port -StateRoot $stateRoot -InstanceId $workerId `
        -GpuSlotId $slot -WorkerOwnershipLockName $lockName -WorkerId $workerId `
        -WorkerMaxRetries 60 -GpuBusyRetryDelaySeconds 1 -WorkerClaimSeconds $WorkerClaimSeconds `
        -GpuLeaseTtlSeconds $GpuLeaseTtlSeconds -GpuHeartbeatMs $GpuHeartbeatMs `
        -GpuBlockedProbeMs $GpuBlockedProbeMs `
        -GpuBlockedProbeInitialDelayMs $GpuBlockedProbeInitialDelayMs `
        -OwnershipHeartbeatMs $OwnershipHeartbeatMs `
        -WorkerEnvironment $workerEnv -ExecutorWorkspace $workspace `
        -SharedArtifactRoot $script:sharedArtifactRoot
}

try {
    Write-Host "starting api-a instanceId=api-a port=$ApiAPort"
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @common -Role api `
        -ApiPort $ApiAPort -WorkerPort $Worker1Port -StateRoot $apiAState -InstanceId 'api-a'
    Write-Host "starting api-b instanceId=api-b port=$ApiBPort"
    & (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') @common -Role api `
        -ApiPort $ApiBPort -WorkerPort $Worker1Port -StateRoot $apiBState -InstanceId 'api-b'

    $worker1Marker = Join-Path $StateRoot 'worker-1-events.jsonl'
    $worker2Marker = Join-Path $StateRoot 'worker-2-events.jsonl'
    Start-M3Worker 'worker-1' $Worker1Port $slot1 'security_model_r4_worker_w1' `
        'worker-m3-w1' $worker1State $worker1Marker $Worker1DbPort
    Start-M3Worker 'worker-2' $Worker2Port $slot2 'security_model_r4_worker_w2' `
        'worker-m3-w2' $worker2State $worker2Marker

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
            if (@($status.backends | Where-Object { $_.up }).Count -eq 2) { $ready = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw "M3 负载均衡未在两个 API 上就绪，LB pid=$($lb.Id)，日志=$lbOut" }

    $apiA = Get-Content -LiteralPath (Join-Path $apiAState 'state.json') -Raw | ConvertFrom-Json
    $apiB = Get-Content -LiteralPath (Join-Path $apiBState 'state.json') -Raw | ConvertFrom-Json
    $worker1 = Get-Content -LiteralPath (Join-Path $worker1State 'state.json') -Raw | ConvertFrom-Json
    $worker2 = Get-Content -LiteralPath (Join-Path $worker2State 'state.json') -Raw | ConvertFrom-Json
    $topologyInfo = [ordered]@{
        schema = $SchemaName
        mode = 'rabbit'
        topology = "m3-01 $Topology"
        queue = $queue
        retryQueuePrefix = $retryPrefix
        dispatchExchange = $exchange
        dispatchRoutingKey = $routingKey
        deadLetterExchange = $deadLetterExchange
        deadLetterQueue = $deadLetterQueue
        deadLetterRoutingKey = $deadLetterRoutingKey
        instanceIds = @{ apiA = $apiA.instanceId; apiB = $apiB.instanceId }
        lb = [ordered]@{
            port = $LbPort
            pid = $lb.Id
            processStartTime = $lb.StartTime.ToUniversalTime().ToString('o')
            executablePath = $python
            scriptPath = (Join-Path $PSScriptRoot 'm2_lb.py')
            logPath = $lbLog
            statusUrl = "http://127.0.0.1:$LbPort/__lb/status"
        }
        apiA = [ordered]@{ port = $ApiAPort; pid = $apiA.processes[0].pid; stateRoot = $apiAState }
        apiB = [ordered]@{ port = $ApiBPort; pid = $apiB.processes[0].pid; stateRoot = $apiBState }
        workers = @(
            [ordered]@{ id = 'worker-m3-w1'; port = $Worker1Port; pid = $worker1.processes[0].pid;
                processStartTime = $worker1.processes[0].processStartTime;
                stateRoot = $worker1State; gpuSlotId = $slot1; eventLog = $worker1Marker;
                ownershipLockName = 'security_model_r4_worker_w1';
                dbPort = $worker1.dbPort; gpuLeaseTtlSeconds = $worker1.gpuLeaseTtlSeconds;
                gpuHeartbeatMs = $worker1.gpuHeartbeatMs;
                gpuBlockedProbeMs = $worker1.gpuBlockedProbeMs;
                ownershipHeartbeatMs = $worker1.ownershipHeartbeatMs;
                startedAt = $worker1.startedAt },
            [ordered]@{ id = 'worker-m3-w2'; port = $Worker2Port; pid = $worker2.processes[0].pid;
                processStartTime = $worker2.processes[0].processStartTime;
                stateRoot = $worker2State; gpuSlotId = $slot2; eventLog = $worker2Marker;
                ownershipLockName = 'security_model_r4_worker_w2';
                dbPort = $worker2.dbPort; gpuLeaseTtlSeconds = $worker2.gpuLeaseTtlSeconds;
                gpuHeartbeatMs = $worker2.gpuHeartbeatMs;
                gpuBlockedProbeMs = $worker2.gpuBlockedProbeMs;
                ownershipHeartbeatMs = $worker2.ownershipHeartbeatMs;
                startedAt = $worker2.startedAt }
        )
        rabbit = [ordered]@{ host = $RabbitHost; port = $RabbitPort; vhost = $RabbitVhost;
            user = $RabbitUser; node = $RabbitNode; ctl = $RabbitCtl }
        quota = [ordered]@{ maxRunningTasks = 10; maxRunningTasksPerUser = 10 }
        pythonExecutable = $PythonExecutable
        pythonScript = $stub
        workerClaimSeconds = $WorkerClaimSeconds
        stagingRoot = $StateRoot
        startedAt = (Get-Date).ToString('o')
        jarPath = $JarPath
    }
    $topologyInfo | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $StateRoot 'topology.json') -Encoding utf8
} catch {
    Invoke-M3StartRollback $_.Exception.Message
}
Write-Host "M3 $Topology stack ready: lb=http://127.0.0.1:$LbPort api-a=$ApiAPort api-b=$ApiBPort worker1=$Worker1Port worker2=$Worker2Port state=$StateRoot"


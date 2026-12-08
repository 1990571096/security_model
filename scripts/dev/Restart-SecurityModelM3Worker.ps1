param(
    [Parameter(Mandatory)][string]$StateRoot,
    [Parameter(Mandatory)][ValidateSet('worker-1', 'worker-2')][string]$Worker,
    [string]$DbPassword = $env:MYSQL_IT_PASSWORD,
    [string]$JwtSecret = $env:SECURITY_MODEL_JWT_SECRET,
    [string]$RabbitPassword = '',
    [int]$StubSeconds = 0,
    [string]$ExecutorWorkspaceOverride = '',
    [int]$HealthTimeoutSeconds = 180
)

# Restarts exactly one Worker of an already-described M3 topology, for the M3-04 crash drill.
# It never touches the APIs or the other Worker, and it refuses to start while the dead
# Worker still holds its port (crash must be confirmed before a restart counts as recovery).
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$runRoot = [IO.Path]::GetFullPath($StateRoot)
$topologyPath = Join-Path $runRoot 'topology.json'
if (!(Test-Path -LiteralPath $topologyPath)) { throw "缺少 topology.json: $topologyPath" }
$topology = Get-Content -LiteralPath $topologyPath -Raw | ConvertFrom-Json

$index = if ($Worker -eq 'worker-1') { 0 } else { 1 }
if (@($topology.workers).Count -le $index) { throw "topology.json 中没有 $Worker 条目" }
$entry = $topology.workers[$index]
$workerState = [IO.Path]::GetFullPath([string]$entry.stateRoot)

$listeners = @(Get-NetTCPConnection -State Listen -LocalPort ([int]$entry.port) -ErrorAction SilentlyContinue)
if ($listeners.Count -gt 0) {
    throw "worker 端口仍被占用，无法确认崩溃: port=$($entry.port) pid=$($listeners[0].OwningProcess)"
}

$crashed = Join-Path $workerState 'state.json'
if (Test-Path -LiteralPath $crashed) {
    $archived = Join-Path $workerState ("state-crashed-{0}.json" -f (Get-Date -Format 'yyyyMMdd-HHmmssfff'))
    Move-Item -LiteralPath $crashed -Destination $archived
}

$workspace = if ([string]::IsNullOrWhiteSpace($ExecutorWorkspaceOverride)) {
    Join-Path $workerState 'executor'
} else {
    $ExecutorWorkspaceOverride
}
$workspace = [IO.Path]::GetFullPath($workspace)
New-Item -ItemType Directory -Force -Path $workspace | Out-Null

$stub = [string]$topology.pythonScript
if ([string]::IsNullOrWhiteSpace($stub)) { $stub = Join-Path $PSScriptRoot 'm3_01_stub.py' }
$stub = (Resolve-Path -LiteralPath $stub).Path
$pythonExe = [string]$topology.pythonExecutable
if ([string]::IsNullOrWhiteSpace($pythonExe)) { $pythonExe = 'python' }
$knowledgeRoot = Join-Path $repoRoot 'knowledge-base'

$workerEnv = @{
    R4_PYTHON_MODE = 'sleep'
    R4_PYTHON_SLEEP_SECONDS = ([string]$StubSeconds)
    M3_STUB_SECONDS = ([string]$StubSeconds)
    M3_STUB_MARKER = [string]$entry.eventLog
    M3_STUB_WORKER_ID = [string]$entry.id
}

Write-Host "restarting $Worker instanceId=$($entry.id) port=$($entry.port) slot=$($entry.gpuSlotId) workspace=$workspace"
& (Join-Path $PSScriptRoot 'Start-SecurityModelStack.ps1') `
    -Mode 'rabbit' -SchemaName ([string]$topology.schema) `
    -DbHost '127.0.0.1' -DbPort ([int]$entry.dbPort) -DbUser 'root' -DbPassword $DbPassword `
    -JwtSecret $JwtSecret `
    -RabbitHost ([string]$topology.rabbit.host) -RabbitPort ([int]$topology.rabbit.port) `
    -RabbitUser ([string]$topology.rabbit.user) -RabbitPassword $RabbitPassword `
    -RabbitVhost ([string]$topology.rabbit.vhost) `
    -RabbitNode ([string]$topology.rabbit.node) -RabbitCtl ([string]$topology.rabbit.ctl) `
    -DispatchQueue ([string]$topology.queue) `
    -RetryQueuePrefix ([string]$topology.retryQueuePrefix) `
    -DispatchExchange ([string]$topology.dispatchExchange) `
    -DispatchRoutingKey ([string]$topology.dispatchRoutingKey) `
    -DeadLetterExchange ([string]$topology.deadLetterExchange) `
    -DeadLetterQueue ([string]$topology.deadLetterQueue) `
    -DeadLetterRoutingKey ([string]$topology.deadLetterRoutingKey) `
    -Role 'worker' -WorkerPort ([int]$entry.port) -InstanceId ([string]$entry.id) `
    -WorkerId ([string]$entry.id) -GpuSlotId ([string]$entry.gpuSlotId) `
    -WorkerOwnershipLockName ([string]$entry.ownershipLockName) `
    -WorkerMaxRetries 60 -GpuBusyRetryDelaySeconds 1 `
    -WorkerClaimSeconds ([int]$topology.workerClaimSeconds) `
    -GpuLeaseTtlSeconds ([int]$entry.gpuLeaseTtlSeconds) `
    -GpuHeartbeatMs ([int]$entry.gpuHeartbeatMs) `
    -GpuBlockedProbeMs ([int]$entry.gpuBlockedProbeMs) `
    -GpuBlockedProbeInitialDelayMs ([int]$entry.gpuBlockedProbeMs) `
    -OwnershipHeartbeatMs ([int]$entry.ownershipHeartbeatMs) `
    -QuotaMaxRunningTasks 10 -QuotaMaxRunningTasksPerUser 10 `
    -PythonExecutable $pythonExe -PythonScript $stub `
    -ExecutorWorkspace $workspace -FingerprintWorkspace ("worker-local/{0}" -f $topology.schema) `
    -KnowledgeRoot $knowledgeRoot `
    -JarPath ([string]$topology.jarPath) `
    -StateRoot $workerState -HealthTimeoutSeconds $HealthTimeoutSeconds `
    -WorkerEnvironment $workerEnv

$state = Get-Content -LiteralPath (Join-Path $workerState 'state.json') -Raw | ConvertFrom-Json
$summary = [ordered]@{
    worker = $Worker
    id = [string]$entry.id
    port = [int]$entry.port
    pid = [int]$state.processes[0].pid
    stateRoot = $workerState
    workspace = $workspace
    workspaceOverride = (-not [string]::IsNullOrWhiteSpace($ExecutorWorkspaceOverride))
    restartedAt = (Get-Date).ToString('o')
}
Write-Output ($summary | ConvertTo-Json -Compress)


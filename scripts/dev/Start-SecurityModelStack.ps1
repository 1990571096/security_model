param(
    [ValidateSet('db', 'rabbit')][string]$Mode = 'rabbit',
    [string]$SchemaName = 'security_model',
    [int]$ApiPort = 8100,
    [int]$WorkerPort = 8101,
    [string]$DbHost = '127.0.0.1',
    [int]$DbPort = 3306,
    [string]$DbUser = 'root',
    [string]$DbPassword = $env:MYSQL_IT_PASSWORD,
    [string]$RabbitHost = '127.0.0.1',
    [int]$RabbitPort = 5672,
    [string]$RabbitUser = 'guest',
    [string]$RabbitPassword = 'guest',
    [string]$RabbitVhost = '/',
    [string]$RabbitNode = '',
    [string]$RabbitCtl = '',
    [string]$DispatchQueue = 'security-model.dispatch.worker',
    [string]$RetryQueuePrefix = 'security-model.dispatch.retry.',
    [string]$DispatchExchange = 'security-model.dispatch',
    [string]$DispatchRoutingKey = 'task.dispatch',
    [string]$DeadLetterExchange = 'security-model.dispatch.dlx',
    [string]$DeadLetterQueue = 'security-model.dispatch.dlq',
    [string]$DeadLetterRoutingKey = 'task.dispatch.dead',
    [long]$ExecutionTimeoutSeconds = 3600,
    [int]$QuotaMaxRunningTasks = 4,
    [int]$QuotaMaxRunningTasksPerUser = 2,
    [string]$PythonExecutable = 'python',
    [string]$PythonScript = $env:SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT,
    [string]$ExecutorWorkspace = '',
    [string]$SharedArtifactRoot = '',
    [string]$FingerprintWorkspace = '',
    [string]$GpuSlotId = '',
    [string]$WorkerOwnershipLockName = '',
    [string]$WorkerId = '',
    [int]$WorkerMaxRetries = 0,
    [int]$GpuBusyRetryDelaySeconds = 0,
    [int]$WorkerClaimSeconds = 0,
    [int]$GpuLeaseTtlSeconds = 0,
    [int]$GpuHeartbeatMs = 0,
    [int]$GpuBlockedProbeMs = 0,
    [int]$GpuBlockedProbeInitialDelayMs = 0,
    [int]$OwnershipHeartbeatMs = 0,
    [hashtable]$WorkerEnvironment = @{},
    [long]$CleanupBudgetSeconds = 30,
    [long]$PersistBudgetSeconds = 30,
    [long]$AckBudgetSeconds = 30,
    [long]$MinimumConsumerTimeoutMs = 7200000,
    [string]$JarPath = '',
    [string]$JwtSecret = $env:SECURITY_MODEL_JWT_SECRET,
    [string]$KnowledgeRoot = $env:SECURITY_MODEL_KNOWLEDGE_ROOT,
    [string]$StateRoot = '',
    [switch]$EnableDeepSeek,
    [string]$DeepSeekKeyFile = $env:DEEPSEEK_API_KEY_FILE,
    [int]$HealthTimeoutSeconds = 120,
    [ValidateSet('all', 'api', 'worker')][string]$Role = 'all',
    [string]$InstanceId = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'SecurityModelStack.Common.ps1')
. (Join-Path $PSScriptRoot '..\r4\R4.Common.ps1')

if ($SchemaName -notmatch '^security_model(_[a-z0-9_]+)?$') {
    throw "拒绝启动：schema 必须使用 security_model 前缀，当前=$SchemaName"
}
if ($Mode -eq 'db' -and $Role -ne 'api') {
    throw 'db 模式只允许 Role=api；独立 Worker 只能用于 rabbit 模式'
}
if ([string]::IsNullOrWhiteSpace($InstanceId)) {
    $InstanceId = if ($Role -eq 'worker') { "worker-$WorkerPort" } elseif ($Role -eq 'api') { "api-$ApiPort" } else { "stack-$ApiPort" }
}
if ($InstanceId -notmatch '^[A-Za-z0-9._-]{1,128}$') {
    throw "拒绝启动：InstanceId 只允许字母数字点横线下划线，当前=$InstanceId"
}
# Reject ambiguous textual IPs before any API/Worker process starts, and use the
# same canonical string for the Java environment, ACK preflight and deployment state.
$RabbitHost = Resolve-R4CanonicalIpText $RabbitHost
if ($RabbitHost -eq '0.0.0.0' -or $RabbitHost -eq '::') {
    throw "拒绝通配地址作为 Rabbit 目标：$RabbitHost；请使用明确的本机监听地址"
}
$springRabbitAddress = Format-R4SpringRabbitAddress $RabbitHost $RabbitPort
$inheritedSpringRabbitAddresses = [string]$env:SPRING_RABBITMQ_ADDRESSES
if ([string]::IsNullOrWhiteSpace($DbPassword)) {
    throw '需要 MYSQL_IT_PASSWORD 或 -DbPassword（不要写入仓库）'
}
if ([string]::IsNullOrWhiteSpace($JwtSecret) -or $JwtSecret.Length -lt 32) {
    throw '需要至少 32 字节的 SECURITY_MODEL_JWT_SECRET 或 -JwtSecret'
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if ($EnableDeepSeek) {
    if ($Role -eq 'worker') { throw '实验助手只在 API 角色启用' }
    if ([string]::IsNullOrWhiteSpace($DeepSeekKeyFile)) {
        $DeepSeekKeyFile = Join-Path $repoRoot 'secrets\deepseek.key.txt'
    }
    $keyFile = Get-Item -LiteralPath $DeepSeekKeyFile -ErrorAction SilentlyContinue
    if (!$keyFile -or $keyFile.PSIsContainer -or $keyFile.Length -eq 0) {
        throw 'DeepSeek 密钥文件不存在或为空，请检查 -DeepSeekKeyFile'
    }
    $env:DEEPSEEK_API_KEY_FILE = $keyFile.FullName
}
if ([string]::IsNullOrWhiteSpace($JarPath)) {
    $JarPath = Join-Path $repoRoot 'migration-backend\target\security-model-backend-0.1.0-SNAPSHOT.jar'
}
if (!(Test-Path -LiteralPath $JarPath)) { throw "后端 jar 不存在，先执行 mvn package: $JarPath" }
$JarPath = (Resolve-Path -LiteralPath $JarPath).Path
if ([string]::IsNullOrWhiteSpace($KnowledgeRoot)) { $KnowledgeRoot = Join-Path $repoRoot 'knowledge-base' }
if (!(Test-Path -LiteralPath $KnowledgeRoot -PathType Container)) { throw "知识库目录不存在: $KnowledgeRoot" }
$KnowledgeRoot = (Resolve-Path -LiteralPath $KnowledgeRoot).Path
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    $StateRoot = Join-Path $repoRoot ("tmp\deploy-stack\{0}\{1}" -f $SchemaName, $Mode)
}
New-Item -ItemType Directory -Force -Path $StateRoot | Out-Null

$java = if ($env:JAVA_HOME) { Join-Path $env:JAVA_HOME 'bin\java.exe' } else { 'java' }
if (!(Test-Path -LiteralPath $java) -and $java -ne 'java') { throw "JAVA_HOME 下没有 java.exe: $java" }
if ($java -ne 'java') { $java = (Resolve-Path -LiteralPath $java).Path }

$statePath = Join-Path $StateRoot 'state.json'
if (Test-Path -LiteralPath $statePath) {
    throw "该 StateRoot 已有运行记录，先执行 Stop-SecurityModelStack.ps1: $statePath"
}

$env:DB_HOST = $DbHost
$env:DB_PORT = "$DbPort"
$env:DB_NAME = $SchemaName
$env:DB_USER = $DbUser
$env:DB_PWD = $DbPassword
$env:SECURITY_MODEL_JWT_SECRET = $JwtSecret
$env:SECURITY_MODEL_KNOWLEDGE_ROOT = $KnowledgeRoot
$env:SECURITY_MODEL_KNOWLEDGE_EMBEDDING_ENABLED = 'false'
$env:SECURITY_MODEL_KNOWLEDGE_VECTOR_ENABLED = 'false'
$env:SECURITY_MODEL_KNOWLEDGE_MODEL_ENABLED = 'false'
$env:SECURITY_MODEL_DISPATCH_MODE = $Mode
$env:SECURITY_MODEL_INSTANCE_ID = $InstanceId
$env:RABBITMQ_HOST = $RabbitHost
$env:RABBITMQ_PORT = "$RabbitPort"
$env:RABBITMQ_USERNAME = $RabbitUser
$env:RABBITMQ_PASSWORD = $RabbitPassword
$env:RABBITMQ_VHOST = $RabbitVhost
# Spring Boot's spring.rabbitmq.addresses has higher precedence than the host/port
# placeholders in application.yml. Pin all effective Spring properties to the same
# canonical target used by ACK, state and Drain, overriding any inherited override.
if (![string]::IsNullOrWhiteSpace($inheritedSpringRabbitAddresses)) {
    Write-Host 'inherited SPRING_RABBITMQ_ADDRESSES detected; standard start overrides it with the canonical Rabbit target'
}
$env:SPRING_RABBITMQ_ADDRESSES = $springRabbitAddress
$env:SPRING_RABBITMQ_HOST = $RabbitHost
$env:SPRING_RABBITMQ_PORT = "$RabbitPort"
$env:SPRING_RABBITMQ_VIRTUAL_HOST = $RabbitVhost
$env:SPRING_RABBITMQ_USERNAME = $RabbitUser
$env:SPRING_RABBITMQ_PASSWORD = $RabbitPassword
$env:SECURITY_MODEL_DISPATCH_RABBIT_QUEUE = $DispatchQueue
$env:SECURITY_MODEL_DISPATCH_RABBIT_RETRY_PREFIX = $RetryQueuePrefix
$env:SECURITY_MODEL_DISPATCH_RABBIT_EXCHANGE = $DispatchExchange
$env:SECURITY_MODEL_DISPATCH_RABBIT_ROUTING_KEY = $DispatchRoutingKey
$env:SECURITY_MODEL_DISPATCH_RABBIT_DLX = $DeadLetterExchange
$env:SECURITY_MODEL_DISPATCH_RABBIT_DLQ = $DeadLetterQueue
$env:SECURITY_MODEL_DISPATCH_RABBIT_DLQ_ROUTING_KEY = $DeadLetterRoutingKey
$env:SECURITY_MODEL_EXECUTOR_PYTHON_TIMEOUT_SECONDS = "$ExecutionTimeoutSeconds"
$env:SECURITY_MODEL_EXECUTOR_QUOTA_MAX_TASK_TIMEOUT_SECONDS = "$ExecutionTimeoutSeconds"
$env:SECURITY_MODEL_EXECUTOR_QUOTA_MAX_RUNNING_TASKS = "$QuotaMaxRunningTasks"
$env:SECURITY_MODEL_EXECUTOR_QUOTA_MAX_RUNNING_TASKS_PER_USER = "$QuotaMaxRunningTasksPerUser"
$env:SECURITY_MODEL_EXECUTOR_PYTHON_EXECUTABLE = $PythonExecutable
if (![string]::IsNullOrWhiteSpace($PythonScript)) {
    $env:SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT = $PythonScript
}
# rabbit 模式下让 /actuator/health 真正包含 broker 连接；db 模式不引入 Rabbit 健康项。
$env:MANAGEMENT_HEALTH_RABBIT_ENABLED = $(if ($Mode -eq 'rabbit') { 'true' } else { 'false' })

$commonArgs = @(
    '-jar', $JarPath,
    "--security-model.dispatch.mode=$Mode",
    "--security-model.dispatch.rabbit.queue=$DispatchQueue",
    "--security-model.dispatch.rabbit.retry-queue-prefix=$RetryQueuePrefix",
    "--security-model.dispatch.rabbit.exchange=$DispatchExchange",
    "--security-model.dispatch.rabbit.routing-key=$DispatchRoutingKey",
    "--security-model.dispatch.rabbit.dead-letter-exchange=$DeadLetterExchange",
    "--security-model.dispatch.rabbit.dead-letter-queue=$DeadLetterQueue",
    "--security-model.dispatch.rabbit.dead-letter-routing-key=$DeadLetterRoutingKey",
    "--security-model.knowledge.root=$KnowledgeRoot",
    '--security-model.knowledge.embedding.enabled=false',
    '--security-model.knowledge.vector.enabled=false',
    '--security-model.knowledge.model.enabled=false',
    "--security-model.instance.id=$InstanceId",
    "--spring.rabbitmq.addresses=$springRabbitAddress",
    "--spring.rabbitmq.host=$RabbitHost",
    "--spring.rabbitmq.port=$RabbitPort",
    "--spring.rabbitmq.virtual-host=$RabbitVhost"
)
# Pin the executor script on the command line as well: an inherited process
# environment is not a durable contract across launchers.
if (![string]::IsNullOrWhiteSpace($PythonScript)) {
    $commonArgs += "--security-model.executor.python.script=$PythonScript"
    if ([string]::IsNullOrWhiteSpace($ExecutorWorkspace)) {
        # Preserve an explicitly configured deployment workspace instead of silently
        # replacing it with a process-local default on every launch.
        if (![string]::IsNullOrWhiteSpace($env:SECURITY_MODEL_EXECUTOR_WORKSPACE)) {
            $ExecutorWorkspace = $env:SECURITY_MODEL_EXECUTOR_WORKSPACE
        } elseif (![string]::IsNullOrWhiteSpace($env:SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE)) {
            $ExecutorWorkspace = $env:SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE
        } else {
            $ExecutorWorkspace = Join-Path ([IO.Path]::GetTempPath()) 'security-model-executor'
        }
    }
    $ExecutorWorkspace = [IO.Path]::GetFullPath($ExecutorWorkspace)
    $commonArgs += "--security-model.executor.workspace=$ExecutorWorkspace"
    $commonArgs += "--security-model.executor.python.workspace=$ExecutorWorkspace"
    if (![string]::IsNullOrWhiteSpace($SharedArtifactRoot)) {
        $SharedArtifactRoot = [IO.Path]::GetFullPath($SharedArtifactRoot)
        New-Item -ItemType Directory -Force -Path $SharedArtifactRoot | Out-Null
        $commonArgs += "--security-model.executor.artifacts.shared-root=$SharedArtifactRoot"
    }
    if (![string]::IsNullOrWhiteSpace($FingerprintWorkspace)) {
        $commonArgs += "--security-model.executor.python.fingerprint-workspace=$FingerprintWorkspace"
    }
}

function Assert-PortFree([int]$port, [string]$name) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
    if ($listeners.Count -gt 0) {
        throw "$name 端口已被占用: $port (pid=$($listeners[0].OwningProcess))"
    }
}

if ($Role -in @('all', 'api')) { Assert-PortFree $ApiPort 'api' }
if ($Role -in @('all', 'worker')) { Assert-PortFree $WorkerPort 'worker' }

function Invoke-AckBudgetPreflight {
    $budgetScript = Join-Path $repoRoot 'scripts\r4\R4.AckBudgetCheck.ps1'
    if (!(Test-Path -LiteralPath $budgetScript)) {
        throw "ACK 预算脚本不存在: $budgetScript"
    }
    $budgetParams = @{
        Queue = $DispatchQueue
        AmqpHost = $RabbitHost
        AmqpPort = $RabbitPort
        Vhost = $RabbitVhost
        ExecutionTimeoutSeconds = $ExecutionTimeoutSeconds
        CleanupBudgetSeconds = $CleanupBudgetSeconds
        PersistBudgetSeconds = $PersistBudgetSeconds
        AckBudgetSeconds = $AckBudgetSeconds
        MinimumConsumerTimeoutMs = $MinimumConsumerTimeoutMs
        AllowAnyVhost = $true
    }
    if (![string]::IsNullOrWhiteSpace($RabbitNode)) { $budgetParams.NodeName = $RabbitNode }
    if (![string]::IsNullOrWhiteSpace($RabbitCtl)) { $budgetParams.RabbitCtl = $RabbitCtl }

    $script:ackBudgetResult = $null
    $budgetOutput = & $budgetScript @budgetParams 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        throw "ACK 预算预检失败，Worker 不启动: $budgetOutput"
    }
    $jsonStart = $budgetOutput.IndexOf('{')
    if ($jsonStart -ge 0) {
        try {
            $script:ackBudgetResult = $budgetOutput.Substring($jsonStart) | ConvertFrom-Json
        } catch {
            throw "ACK 预算预检输出无法解析: $budgetOutput"
        }
    }
    if ($null -eq $script:ackBudgetResult -or -not $script:ackBudgetResult.pass) {
        throw "ACK 预算预检未通过，Worker 不启动: $budgetOutput"
    }
    Write-Host ("ack budget preflight passed effective={0}ms source={1} required={2}ms margin={3}ms" -f `
        $script:ackBudgetResult.effectiveConsumerTimeoutMs, $script:ackBudgetResult.timeoutSource,
        $script:ackBudgetResult.requiredConsumerTimeoutMs, $script:ackBudgetResult.marginMs)
}

function Get-ProcessIdentity([System.Diagnostics.Process]$process) {
    $process.Refresh()
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.Id)" -ErrorAction SilentlyContinue
    if (-not $cim) {
        throw "无法读取进程身份: pid=$($process.Id)"
    }
    $executablePath = $process.Path
    if ([string]::IsNullOrWhiteSpace($executablePath)) { $executablePath = $cim.ExecutablePath }
    return [ordered]@{
        pid = $process.Id
        processStartTime = $process.StartTime.ToUniversalTime().ToString('o')
        executablePath = $executablePath
        commandLine = $cim.CommandLine
    }
}

function Start-StackProcess([string]$name, [string]$role, [int]$port) {
    $log = Join-Path $StateRoot "$name.log"
    $err = Join-Path $StateRoot "$name.err.log"
    $env:SECURITY_MODEL_DISPATCH_ROLE = $role
    if ($role -eq 'worker') {
        foreach ($entry in $WorkerEnvironment.GetEnumerator()) {
            if ([string]::IsNullOrWhiteSpace([string]$entry.Key)) {
                throw 'WorkerEnvironment 不能包含空变量名'
            }
            Set-Item -Path ("Env:" + [string]$entry.Key) -Value ([string]$entry.Value)
        }
    }
    $args = $commonArgs + @("--server.port=$port", "--security-model.dispatch.role=$role")
    if ($role -eq 'worker') {
        if (![string]::IsNullOrWhiteSpace($GpuSlotId)) {
            $args += "--security-model.executor.gpu.slot-id=$GpuSlotId"
        }
        if (![string]::IsNullOrWhiteSpace($WorkerOwnershipLockName)) {
            $args += "--security-model.dispatch.worker.ownership-lock-name=$WorkerOwnershipLockName"
        }
        if (![string]::IsNullOrWhiteSpace($WorkerId)) {
            $args += "--security-model.dispatch.worker.id=$WorkerId"
        }
        if ($WorkerMaxRetries -gt 0) {
            $args += "--security-model.dispatch.worker.max-retries=$WorkerMaxRetries"
        }
        if ($GpuBusyRetryDelaySeconds -gt 0) {
            $args += "--security-model.dispatch.worker.gpu-busy-retry-delay-seconds=$GpuBusyRetryDelaySeconds"
        }
        if ($WorkerClaimSeconds -gt 0) {
            $args += "--security-model.dispatch.worker.consumption-claim-seconds=$WorkerClaimSeconds"
        }
        if ($OwnershipHeartbeatMs -gt 0) {
            $args += "--security-model.dispatch.worker.ownership-heartbeat-ms=$OwnershipHeartbeatMs"
        }
        if ($GpuLeaseTtlSeconds -gt 0) {
            $args += "--security-model.executor.gpu.lease-ttl-seconds=$GpuLeaseTtlSeconds"
        }
        if ($GpuHeartbeatMs -gt 0) {
            $args += "--security-model.executor.gpu.heartbeat-interval-ms=$GpuHeartbeatMs"
        }
        if ($GpuBlockedProbeMs -gt 0) {
            $args += "--security-model.executor.gpu.blocked-probe-interval-ms=$GpuBlockedProbeMs"
        }
        if ($GpuBlockedProbeInitialDelayMs -gt 0) {
            $args += "--security-model.executor.gpu.blocked-probe-initial-delay-ms=$GpuBlockedProbeInitialDelayMs"
        }
    }
    if (![string]::IsNullOrWhiteSpace($PythonScript)) {
        # JVM system property is resolved before Spring's environment post-processing,
        # so it remains authoritative even when a launcher drops the child environment.
        $args = @("-Dsecurity-model.executor.python.script=$PythonScript") + $args
    }
    if ($EnableDeepSeek -and $role -eq 'api') {
        $args += @('--spring.profiles.include=deepseek', '--security-model.assistant.model.enabled=true',
            '--security-model.assistant.model.provider=deepseek')
    } else {
        $args += @('--security-model.assistant.model.enabled=false', '--security-model.assistant.model.provider=disabled')
    }
    $argString = ($args | ForEach-Object { ConvertTo-ProcessArgument ([string]$_) }) -join ' '
    $process = Start-Process -FilePath $java -ArgumentList $argString -WorkingDirectory $repoRoot `
        -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err -PassThru
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) {
        $tail = if (Test-Path -LiteralPath $err) { (Get-Content -LiteralPath $err -Tail 20) -join "`n" } else { 'no stderr' }
        throw "$name 启动后立即退出 pid=$($process.Id): $tail"
    }
    return [ordered]@{
        process = $process
        identity = (Get-ProcessIdentity $process)
        role = $role
        port = $port
    }
}

function Wait-StackHealth([string]$name, [int]$port) {
    $base = "http://127.0.0.1:$port"
    Wait-HealthEndpoint -Name "$name liveness" -Url "$base/actuator/health/liveness" -TimeoutSeconds $HealthTimeoutSeconds
    Wait-HealthEndpoint -Name "$name readiness" -Url "$base/actuator/health/readiness" -TimeoutSeconds $HealthTimeoutSeconds
    if ($Mode -eq 'rabbit') {
        # rabbit 栈还必须确认 broker 连接健康，不能只看 API 的 scheduling readiness。
        Wait-HealthEndpoint -Name "$name health" -Url "$base/actuator/health" -TimeoutSeconds $HealthTimeoutSeconds
    }
    Write-Host "$name scheduling readiness UP port=$port"
}

$started = [ordered]@{}
$ackBudgetChecked = $false
$resolvedRabbitNode = $RabbitNode
try {
    if ($Role -in @('all', 'api')) {
        $api = Start-StackProcess 'api' 'api' $ApiPort
        $started.api = $api
        Write-Host "api starting pid=$($api.process.Id) port=$ApiPort"
        Wait-StackHealth 'api' $ApiPort
    }
    if ($Mode -eq 'rabbit' -and $Role -ne 'api') {
        # The API has declared the topology by now; fail closed before any Worker can consume.
        Invoke-AckBudgetPreflight
        $ackBudgetChecked = $true
        $resolvedRabbitNode = [string]$script:ackBudgetResult.brokerNode
    }
    if ($Role -in @('all', 'worker')) {
        $worker = Start-StackProcess 'worker' 'worker' $WorkerPort
        $started.worker = $worker
        Write-Host "worker starting pid=$($worker.process.Id) port=$WorkerPort"
        Wait-StackHealth 'worker' $WorkerPort
    }

    $state = [ordered]@{
        schema = $SchemaName
        mode = $Mode
        role = $Role
        instanceId = $InstanceId
        apiPort = $ApiPort
        workerPort = $(if ($Mode -eq 'rabbit' -and $Role -in @('all', 'worker')) { $WorkerPort } else { $null })
        dbHost = $DbHost
        dbPort = $DbPort
        dbUser = $DbUser
        rabbitHost = $RabbitHost
        rabbitPort = $RabbitPort
        rabbitVhost = $RabbitVhost
        springRabbitAddresses = $springRabbitAddress
        rabbitNode = $resolvedRabbitNode
        dispatchQueue = $DispatchQueue
        retryQueuePrefix = $RetryQueuePrefix
        dispatchExchange = $DispatchExchange
        dispatchRoutingKey = $DispatchRoutingKey
        deadLetterExchange = $DeadLetterExchange
        deadLetterQueue = $DeadLetterQueue
        deadLetterRoutingKey = $DeadLetterRoutingKey
        executionTimeoutSeconds = $ExecutionTimeoutSeconds
        quotaMaxRunningTasks = $QuotaMaxRunningTasks
        quotaMaxRunningTasksPerUser = $QuotaMaxRunningTasksPerUser
        gpuSlotId = $(if ($Role -in @('all', 'worker') -and ![string]::IsNullOrWhiteSpace($GpuSlotId)) { $GpuSlotId } else { $null })
        workerId = $(if ($Role -in @('all', 'worker') -and ![string]::IsNullOrWhiteSpace($WorkerId)) { $WorkerId } else { $null })
        workerClaimSeconds = $(if ($Role -in @('all', 'worker') -and $WorkerClaimSeconds -gt 0) { $WorkerClaimSeconds } else { $null })
        gpuLeaseTtlSeconds = $(if ($Role -in @('all', 'worker') -and $GpuLeaseTtlSeconds -gt 0) { $GpuLeaseTtlSeconds } else { $null })
        gpuHeartbeatMs = $(if ($Role -in @('all', 'worker') -and $GpuHeartbeatMs -gt 0) { $GpuHeartbeatMs } else { $null })
        gpuBlockedProbeMs = $(if ($Role -in @('all', 'worker') -and $GpuBlockedProbeMs -gt 0) { $GpuBlockedProbeMs } else { $null })
        ownershipHeartbeatMs = $(if ($Role -in @('all', 'worker') -and $OwnershipHeartbeatMs -gt 0) { $OwnershipHeartbeatMs } else { $null })
        ownershipLockName = $(if ($Role -in @('all', 'worker') -and ![string]::IsNullOrWhiteSpace($WorkerOwnershipLockName)) { $WorkerOwnershipLockName } else { $null })
        pythonExecutable = $PythonExecutable
        ackBudgetChecked = $ackBudgetChecked
        ackBudget = $script:ackBudgetResult
        jarPath = $JarPath
        javaPath = $java
        knowledgeRoot = $KnowledgeRoot
        startedAt = (Get-Date).ToString('o')
        processes = @(
            foreach ($entry in $started.GetEnumerator()) {
                $identity = $entry.Value.identity
                [ordered]@{
                    name = $entry.Key
                    role = $entry.Value.role
                    pid = $identity.pid
                    port = $entry.Value.port
                    processStartTime = $identity.processStartTime
                    executablePath = $identity.executablePath
                    commandLine = $identity.commandLine
                    jarPath = $JarPath
                }
            }
        )
    }
    $state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $statePath -Encoding utf8
    Write-Host "stack ready mode=$Mode schema=$SchemaName state=$statePath"
} catch {
    foreach ($entry in $started.GetEnumerator()) {
        if ($entry.Value -and $entry.Value.process -and -not $entry.Value.process.HasExited) {
            Stop-Process -Id $entry.Value.process.Id -Force -ErrorAction SilentlyContinue
        }
    }
    throw
}

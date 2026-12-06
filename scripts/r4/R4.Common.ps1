$ErrorActionPreference = 'Stop'

$script:R4RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$script:R4Tmp = Join-Path $script:R4RepoRoot 'tmp'
$script:R4Mysql = 'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe'
$script:R4RabbitHome = Join-Path $script:R4Tmp 'rabbitmq-4.1.8\rabbitmq_server-4.1.8'
$script:R4ErlangHome = 'C:\Program Files\Erlang OTP'

function Assert-R4SchemaName([string]$SchemaName) {
    if ($SchemaName -notmatch '^security_model_r4_[a-z0-9_]+$') {
        throw "拒绝操作：schema 必须匹配 ^security_model_r4_[a-z0-9_]+$，当前=$SchemaName"
    }
    if ($SchemaName -eq 'eladmin') {
        throw '拒绝操作：R4 验收不得连接或修改 eladmin'
    }
}

function Assert-R4Vhost([string]$Vhost) {
    if ($Vhost -notmatch '^security_model_r4_[a-z0-9_]+$') {
        throw "拒绝操作：vhost 必须匹配 ^security_model_r4_[a-z0-9_]+$，当前=$Vhost"
    }
}

function Assert-SecurityModelSchemaName([string]$SchemaName) {
    if ($SchemaName -notmatch '^security_model(_[a-z0-9_]+)?$') {
        throw "拒绝操作：schema 必须匹配 ^security_model(_[a-z0-9_]+)?$，当前=$SchemaName"
    }
    if ($SchemaName -eq 'eladmin') {
        throw '拒绝操作：验收不得连接或修改 eladmin'
    }
}

function Assert-SecurityModelVhost([string]$Vhost) {
    if ($Vhost -eq '/') { return }
    if ($Vhost -notmatch '^security_model(_[a-z0-9_]+)?$') {
        throw "拒绝操作：vhost 必须为 / 或匹配 ^security_model(_[a-z0-9_]+)?$，当前=$Vhost"
    }
}

function Invoke-R4Mysql([string]$SchemaName, [string]$Sql, [string]$RootPassword,
    [string]$DbHost = '127.0.0.1', [int]$DbPort = 3306, [string]$DbUser = 'root',
    [switch]$AllowDeploymentTargets) {
    if ($AllowDeploymentTargets) {
        Assert-SecurityModelSchemaName $SchemaName
    } else {
        Assert-R4SchemaName $SchemaName
    }
    $args = @('-h', $DbHost, '-P', "$DbPort", '-u', $DbUser, "-p$RootPassword",
        '--default-character-set=utf8mb4', '-N', '-B', '-e', $Sql, $SchemaName)
    & $script:R4Mysql @args
    if ($LASTEXITCODE -ne 0) {
        throw "mysql 执行失败，host=$DbHost port=$DbPort schema=$SchemaName，exit=$LASTEXITCODE"
    }
}

function Invoke-R4MysqlFile([string]$SchemaName, [string]$Path, [string]$RootPassword,
    [string]$DbHost = '127.0.0.1', [int]$DbPort = 3306, [string]$DbUser = 'root') {
    Assert-R4SchemaName $SchemaName
    if (!(Test-Path -LiteralPath $Path)) { throw "SQL 文件不存在: $Path" }
    $asciiDir = Join-Path $env:TEMP 'r4-sql'
    New-Item -ItemType Directory -Force -Path $asciiDir | Out-Null
    $asciiPath = Join-Path $asciiDir (Split-Path -Leaf $Path)
    Copy-Item -LiteralPath $Path -Destination $asciiPath -Force
    $source = $asciiPath.Replace('\', '/')
    $args = @('-h', $DbHost, '-P', "$DbPort", '-u', $DbUser, "-p$RootPassword",
        '--default-character-set=utf8mb4', '-D', $SchemaName, '-e', "SOURCE $source")
    & $script:R4Mysql @args
    if ($LASTEXITCODE -ne 0) {
        throw "mysql SOURCE 失败，host=$DbHost port=$DbPort file=$Path，exit=$LASTEXITCODE"
    }
}

function Resolve-R4RabbitCtl([string]$RabbitCtl = '') {
    if (![string]::IsNullOrWhiteSpace($RabbitCtl)) {
        if (!(Test-Path -LiteralPath $RabbitCtl)) { throw "rabbitmqctl 不存在: $RabbitCtl" }
        return (Resolve-Path -LiteralPath $RabbitCtl).Path
    }
    $candidate = Join-Path $script:R4RabbitHome 'sbin\rabbitmqctl.bat'
    if (Test-Path -LiteralPath $candidate) {
        return (Resolve-Path -LiteralPath $candidate).Path
    }
    $command = Get-Command rabbitmqctl.bat -ErrorAction SilentlyContinue
    if (-not $command) { $command = Get-Command rabbitmqctl -ErrorAction SilentlyContinue }
    if (-not $command) { throw '找不到 rabbitmqctl，请通过 -RabbitCtl 指定' }
    return $command.Source
}

function Invoke-R4RabbitCtlText([string]$RabbitCtl, [string[]]$Arguments) {
    $savedErlangHome = $env:ERLANG_HOME
    $savedPath = $env:PATH
    try {
        if (Test-Path -LiteralPath $script:R4ErlangHome) {
            $env:ERLANG_HOME = $script:R4ErlangHome
            $env:PATH = "$script:R4ErlangHome\bin;$env:PATH"
        }
        $output = & $RabbitCtl @Arguments 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) {
            throw "rabbitmqctl $($Arguments -join ' ') 失败: $output"
        }
        return $output
    } finally {
        $env:ERLANG_HOME = $savedErlangHome
        $env:PATH = $savedPath
    }
}

function Resolve-R4RabbitNode([string]$RabbitCtl, [string]$NodeName = '') {
    if (![string]::IsNullOrWhiteSpace($NodeName)) { return $NodeName }
    $nodeRaw = Invoke-R4RabbitCtlText $RabbitCtl @('eval', 'node().')
    if ($nodeRaw -match '([A-Za-z0-9._-]+@[A-Za-z0-9._-]+)') {
        return $Matches[1]
    }
    throw "无法从 rabbitmqctl 解析当前节点名: $nodeRaw"
}

function Get-R4QueueList([string]$RabbitCtl, [string]$NodeName, [string]$Vhost) {
    $ctlArgs = @()
    if (![string]::IsNullOrWhiteSpace($NodeName)) { $ctlArgs += @('-n', $NodeName) }
    $ctlArgs += @('-p', $Vhost, '-q', '--formatter', 'json', 'list_queues',
        'name', 'messages', 'messages_ready', 'messages_unacknowledged', 'consumers',
        'arguments', 'policy', 'effective_policy_definition')
    $queueOut = Invoke-R4RabbitCtlText $RabbitCtl $ctlArgs
    $start = $queueOut.IndexOf('[')
    if ($start -lt 0) { throw "rabbitmqctl 未返回队列 JSON: $queueOut" }
    try {
        return @($queueOut.Substring($start) | ConvertFrom-Json)
    } catch {
        throw "无法解析队列 JSON: $queueOut"
    }
}

function Get-R4NodeConsumerTimeout([string]$RabbitCtl, [string]$NodeName) {
    $ctlArgs = @()
    if (![string]::IsNullOrWhiteSpace($NodeName)) { $ctlArgs += @('-n', $NodeName) }
    $ctlArgs += @('eval', 'application:get_env(rabbit, consumer_timeout, 1800000).')
    $timeoutRaw = Invoke-R4RabbitCtlText $RabbitCtl $ctlArgs
    if ($timeoutRaw -match 'undefined') { return 1800000 }
    if ($timeoutRaw -match '(\d{3,})') { return [long]$Matches[1] }
    throw "无法从 rabbitmqctl 输出解析 consumer_timeout: $timeoutRaw"
}

function Get-R4EffectiveConsumerTimeout($QueueRow, [long]$NodeTimeoutMs) {
    $policyMs = $null
    foreach ($entry in @($QueueRow.effective_policy_definition)) {
        if ($null -eq $entry -or $entry.Count -lt 2) { continue }
        if ([string]$entry[0] -eq 'consumer-timeout') {
            $policyMs = [long]$entry[1]
            break
        }
    }
    $argumentMs = $null
    foreach ($entry in @($QueueRow.arguments)) {
        if ($null -eq $entry -or $entry.Count -lt 3) { continue }
        if ([string]$entry[0] -eq 'x-consumer-timeout') {
            $argumentMs = [long]$entry[2]
            break
        }
    }

    $candidates = @()
    if ($null -ne $policyMs) { $candidates += $policyMs }
    if ($null -ne $argumentMs) { $candidates += $argumentMs }
    if ($candidates.Count -gt 0) {
        $effective = ($candidates | Measure-Object -Minimum).Minimum
        $source = if ($null -ne $policyMs -and $null -ne $argumentMs) {
            'queue-argument+policy-minimum'
        } elseif ($null -ne $argumentMs) {
            'queue-argument'
        } else {
            'policy'
        }
    } else {
        $effective = $NodeTimeoutMs
        $source = 'node-default'
    }
    return [ordered]@{
        effectiveConsumerTimeoutMs = [long]$effective
        timeoutSource = $source
        nodeConsumerTimeoutMs = [long]$NodeTimeoutMs
        queueArgumentConsumerTimeoutMs = $argumentMs
        policyConsumerTimeoutMs = $policyMs
        policyName = [string]$QueueRow.policy
    }
}

function Test-R4TcpEndpoint([string]$HostName = '127.0.0.1', [int]$Port, [int]$TimeoutMs = 3000) {
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $task = $client.ConnectAsync($HostName, $Port)
        if (-not $task.Wait($TimeoutMs)) { return $false }
        return $client.Connected
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Get-R4Secret {
    param([string]$Path)
    if (!(Test-Path -LiteralPath $Path)) { throw "凭据文件不存在: $Path" }
    return Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
}

function New-R4Secret {
    param([string]$Path)
    $alphabet = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $chars = for ($i = 0; $i -lt 32; $i++) { $alphabet[$bytes[$i] % $alphabet.Length] }
    $password = -join $chars
    $object = [ordered]@{
        schema = 'security_model_r4_' + (Get-Date -Format 'yyyyMMddHHmmss')
        vhost = 'security_model_r4_' + (Get-Date -Format 'yyyyMMddHHmmss')
        rabbitUser = 'r4_test_' + (Get-Date -Format 'HHmmss')
        rabbitPassword = $password
        mysqlRootPassword = $env:MYSQL_IT_PASSWORD
    }
    $object | ConvertTo-Json | Set-Content -LiteralPath $Path -Encoding utf8
    return [pscustomobject]$object
}

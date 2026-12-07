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

function Resolve-R4RabbitDiagnostics([string]$RabbitCtl) {
    $candidate = Join-Path (Split-Path -Parent $RabbitCtl) 'rabbitmq-diagnostics.bat'
    if (Test-Path -LiteralPath $candidate) { return (Resolve-Path -LiteralPath $candidate).Path }
    $command = Get-Command rabbitmq-diagnostics.bat -ErrorAction SilentlyContinue
    if (-not $command) { $command = Get-Command rabbitmq-diagnostics -ErrorAction SilentlyContinue }
    if (-not $command) { throw "找不到 rabbitmq-diagnostics（与 rabbitmqctl 同目录），请检查 -RabbitCtl: $RabbitCtl" }
    return $command.Source
}

function Get-R4RabbitListeners([string]$RabbitCtl, [string]$NodeName) {
    $diagnostics = Resolve-R4RabbitDiagnostics $RabbitCtl
    $output = Invoke-R4RabbitCtlText $diagnostics @('-n', $NodeName, 'listeners')
    $listeners = @()
    foreach ($line in ($output -split "`r?`n")) {
        if ($line -match 'Interface:\s*(.+?),\s*port:\s*(\d+),\s*protocol:\s*([A-Za-z0-9._/-]+)') {
            $listeners += [ordered]@{
                interface = $Matches[1].Trim()
                port = [int]$Matches[2]
                protocol = $Matches[3].Trim()
            }
        }
    }
    if ($listeners.Count -eq 0) { throw "无法从 rabbitmq-diagnostics 解析节点 $NodeName 的监听端口: $output" }
    return @($listeners)
}

function Test-R4LoopbackHost([string]$HostName) {
    $h = ([string]$HostName).Trim().Trim('[', ']').ToLowerInvariant()
    if ($h -eq 'localhost' -or $h -eq '::1' -or $h -eq '0:0:0:0:0:0:0:1') { return $true }
    return ($h -match '^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$')
}

function Test-R4NodeHostIsLocal([string]$NodeName) {
    $nodeHost = ([string]$NodeName).Split('@')[-1].Trim().Trim('[', ']')
    if ([string]::IsNullOrWhiteSpace($nodeHost)) { return $false }
    if (Test-R4LoopbackHost $nodeHost) { return $true }
    $localNames = @([System.Net.Dns]::GetHostName(), [System.Environment]::MachineName) |
        ForEach-Object { ([string]$_).ToLowerInvariant() }
    if ($localNames -contains $nodeHost.ToLowerInvariant()) { return $true }
    $localAddresses = @(Resolve-R4HostAddresses ([System.Net.Dns]::GetHostName()))
    $nodeAddresses = @(Resolve-R4HostAddresses $nodeHost)
    return (@($nodeAddresses | Where-Object { $localAddresses -contains $_ }).Count -gt 0)
}

function Get-R4AddressFamily([string]$Address) {
    $ip = ConvertTo-R4IpAddress $Address
    if ($null -ne $ip) {
        if ($ip.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) { return 'ipv4' }
        if ($ip.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) { return 'ipv6' }
    }
    $a = ([string]$Address).Trim().Trim('[', ']')
    if ($a -match '^(\d{1,3})(\.\d{1,3}){3}$') { return 'ipv4' }
    if ($a -match ':') { return 'ipv6' }
    return ''
}

function ConvertTo-R4IpAddress([string]$Address) {
    $a = ([string]$Address).Trim().Trim('[', ']')
    if ([string]::IsNullOrWhiteSpace($a)) { return $null }
    if (-not $a.Contains(':')) {
        $parts = @($a.Split('.'))
        if ($parts.Count -ne 4) { return $null }
        foreach ($octet in $parts) {
            if ($octet -notmatch '^[0-9]{1,3}$') { return $null }
            if ($octet.Length -gt 1 -and $octet.StartsWith('0')) { return $null }
            if ([int]$octet -gt 255) { return $null }
        }
        return [System.Net.IPAddress]::Parse($a)
    }
    if ($a.Contains('%')) { return $null }
    $ip = $null
    if (-not [System.Net.IPAddress]::TryParse($a, [ref]$ip)) { return $null }
    if ($ip.IsIPv4MappedToIPv6) { return $null }
    return $ip
}

function Resolve-R4CanonicalIpText([string]$Address) {
    $a = ([string]$Address).Trim().Trim('[', ']')
    if ([string]::IsNullOrWhiteSpace($a)) {
        throw 'Broker 地址不能为空；M1 需要明确的 IPv4/IPv6 地址'
    }
    if (-not $a.Contains(':') -and $a.Contains('.')) {
        $parts = @($a.Split('.'))
        if ($parts.Count -eq 4) {
            foreach ($octet in $parts) {
                if ($octet.Length -gt 1 -and $octet.StartsWith('0')) {
                    throw "拒绝有歧义的 IP 文本：$Address；请使用规范 IPv4/IPv6 地址，确保门禁、state 与 Worker 使用同一地址"
                }
            }
        }
    }
    $ip = ConvertTo-R4IpAddress $a
    if ($null -eq $ip) {
        throw "M1 只接受规范的 IPv4/IPv6 地址：$Address；拒绝主机名、缩写、IPv4-mapped IPv6 或无法唯一判定的目标"
    }
    return $ip.IPAddressToString.ToLowerInvariant()
}

function Format-R4SpringRabbitAddress([string]$HostAddress, [int]$Port) {
    $canonical = Resolve-R4CanonicalIpText $HostAddress
    if ($Port -lt 1 -or $Port -gt 65535) { throw "非法 AMQP 端口: $Port" }
    if ($canonical.Contains(':')) { return "[$canonical]:$Port" }
    return "${canonical}:$Port"
}

function Get-R4LocalUnicastAddresses {
    $set = @{}
    try {
        foreach ($ni in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            foreach ($ua in $ni.GetIPProperties().UnicastAddresses) {
                $ip = ConvertTo-R4IpAddress $ua.Address.IPAddressToString
                if ($null -ne $ip) { $set[$ip.IPAddressToString.ToLowerInvariant()] = $true }
            }
        }
    } catch {
        # 枚举失败时只保留回环地址；通配监听会因此更保守地拒绝。
    }
    $set['127.0.0.1'] = $true
    $set['::1'] = $true
    return @($set.Keys)
}

function Test-R4AddressIsLocal([System.Net.IPAddress]$Address) {
    if ($null -eq $Address) { return $false }
    $canonical = $Address.IPAddressToString.ToLowerInvariant()
    if ($canonical -eq '127.0.0.1' -or $canonical -eq '::1') { return $true }
    return (@(Get-R4LocalUnicastAddresses) -contains $canonical)
}

function Resolve-R4HostAddresses([string]$HostName) {
    $h = ([string]$HostName).Trim().Trim('[', ']')
    $addresses = @()
    try {
        $addresses = @([System.Net.Dns]::GetHostAddresses($h) | ForEach-Object { $_.IPAddressToString })
    } catch { }
    if ($addresses.Count -eq 0 -and $h -match '^\d{1,3}(\.\d{1,3}){3}$') { $addresses = @($h) }
    return @($addresses | ForEach-Object { ([string]$_).Trim('[', ']').ToLowerInvariant() })
}

function Get-R4NodeHostAddresses([string]$RabbitCtl, [string]$NodeName) {
    $raw = Invoke-R4RabbitCtlText $RabbitCtl @('-n', $NodeName, 'eval',
        '{ok, H}=inet:gethostname(), inet:getaddrs(H, inet).')
    $addresses = @()
    foreach ($match in [regex]::Matches($raw, '\{(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3})\}')) {
        $addresses += ('{0}.{1}.{2}.{3}' -f $match.Groups[1].Value, $match.Groups[2].Value,
            $match.Groups[3].Value, $match.Groups[4].Value)
    }
    return @($addresses | ForEach-Object { $_.ToLowerInvariant() })
}

function Assert-R4BrokerEndpointBinding([string]$RabbitCtl, [string]$NodeName,
    [string]$AmqpHost, [int]$AmqpPort) {
    if ([string]::IsNullOrWhiteSpace($AmqpHost)) { throw '需要 -AmqpHost 校验 Broker 目标' }
    if ($AmqpPort -lt 1 -or $AmqpPort -gt 65535) { throw "非法 AMQP 端口: $AmqpPort" }
    $nodeIsLocal = Test-R4NodeHostIsLocal $NodeName
    if (-not $nodeIsLocal) {
        throw "Broker 目标不属于本机：rabbitmqctl 节点 $NodeName 的宿主机无法判定为本机；M1 仅接受可验证的单机直连，拒绝远端回环或无法唯一确认的目标"
    }
    $listeners = @(Get-R4RabbitListeners $RabbitCtl $NodeName)
    $amqpListeners = @($listeners | Where-Object { ([string]$_.protocol).StartsWith('amqp', [System.StringComparison]::OrdinalIgnoreCase) })
    $samePort = @($amqpListeners | Where-Object { [int]$_.port -eq $AmqpPort })
    $targetCanonical = Resolve-R4CanonicalIpText $AmqpHost
    $targetIp = ConvertTo-R4IpAddress $targetCanonical
    if ($targetIp.Equals([System.Net.IPAddress]::Any) -or $targetIp.Equals([System.Net.IPAddress]::IPv6Any)) {
        throw "M1 不接受通配地址作为 Worker 目标：-AmqpHost=$AmqpHost；请使用明确的本机监听地址"
    }
    $targetCanonical = $targetIp.IPAddressToString.ToLowerInvariant()
    $targetFamily = Get-R4AddressFamily $targetCanonical
    $matched = $null
    $matchKind = ''
    foreach ($listener in $samePort) {
        $iface = ([string]$listener.interface).Trim().Trim('[', ']').ToLowerInvariant()
        $ifaceIp = ConvertTo-R4IpAddress $iface
        if ($null -ne $ifaceIp -and $ifaceIp.Equals($targetIp)) {
            $matched = $listener
            $matchKind = 'listener-interface'
            break
        }
        $wildcardFamily = ''
        if ($iface -eq '0.0.0.0') { $wildcardFamily = 'ipv4' }
        elseif ($iface -eq '::') { $wildcardFamily = 'ipv6' }
        if (-not [string]::IsNullOrWhiteSpace($wildcardFamily)) {
            if ($wildcardFamily -ne $targetFamily) { continue }
            if (-not (Test-R4AddressIsLocal $targetIp)) {
                throw "应用 AMQP 目标是通配监听覆盖范围之外的本机地址：节点 $NodeName 的监听 $iface`:$AmqpPort，目标 $AmqpHost`:$AmqpPort；拒绝放行"
            }
            $matched = $listener
            $matchKind = "listener-wildcard-$wildcardFamily-local"
            break
        }
    }
    if ($null -eq $matched) {
        $observed = ($amqpListeners | ForEach-Object { "{0}:{1}" -f $_.interface, $_.port }) -join ', '
        throw "Broker 目标不一致：rabbitmqctl 节点 $NodeName 的 AMQP 监听为 [$observed]，应用配置为 $AmqpHost`:$AmqpPort；拒绝使用其他节点的队列/超时为实际 Worker 放行"
    }
    return [ordered]@{
        node = $NodeName
        amqpHost = $targetCanonical
        amqpPort = $AmqpPort
        matchedListener = ("{0}:{1}" -f $matched.interface, $matched.port)
        matchKind = $matchKind
        listeners = @($amqpListeners)
        verified = $true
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

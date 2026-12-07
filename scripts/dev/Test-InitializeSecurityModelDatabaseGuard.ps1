param(
    [string]$RootPassword = $env:MYSQL_IT_PASSWORD,
    [string]$MysqlExe = $(if ($IsWindows -or $env:OS -eq 'Windows_NT') {
        'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe'
    } else {
        'mysql'
    }),
    [string]$DbHost = '127.0.0.1',
    [int]$Port = 3306
)

$ErrorActionPreference = 'Stop'
if ([string]::IsNullOrWhiteSpace($RootPassword)) {
    throw '需要 MYSQL_IT_PASSWORD 或 -RootPassword'
}

$scriptPath = Join-Path $PSScriptRoot 'InitializeSecurityModelDatabase.ps1'
if (!(Test-Path -LiteralPath $scriptPath)) {
    throw "初始化脚本不存在: $scriptPath"
}

$suffix = [Guid]::NewGuid().ToString('N').Substring(0, 12)
$schema = "security_model_r4_guardtest_$suffix"
$copyPath = Join-Path $PSScriptRoot "tmp-guard-$suffix.ps1"

function Invoke-Mysql([string]$sql) {
    $args = @('-h', $DbHost, '-P', "$Port", '-uroot', "-p$RootPassword",
        '--default-character-set=utf8mb4', '-N', '-B', '-e', $sql)
    & $MysqlExe @args
    if ($LASTEXITCODE -ne 0) { throw "mysql 执行失败: $sql" }
}

function Invoke-MysqlQuery([string]$sql) {
    $args = @('-h', $DbHost, '-P', "$Port", '-uroot', "-p$RootPassword",
        '--default-character-set=utf8mb4', '-N', '-B', '-e', $sql)
    $value = & $MysqlExe @args
    if ($LASTEXITCODE -ne 0) { throw "mysql 查询失败: $sql" }
    return (($value | Out-String).Trim())
}

try {
    Invoke-Mysql "CREATE DATABASE ``$schema`` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci"
    # Deliberately no sys_pre_defense and no sys_dev_init_marker: exactly the P1 case.
    # Two tables plus sentinel rows prove the guard refuses before touching any business data.
    Invoke-Mysql "CREATE TABLE ``$schema``.``sys_user`` (``user_id`` BIGINT NOT NULL PRIMARY KEY) ENGINE=InnoDB"
    Invoke-Mysql "INSERT INTO ``$schema``.``sys_user`` (``user_id``) VALUES (42)"
    Invoke-Mysql "CREATE TABLE ``$schema``.``sys_sentinel`` (``sentinel_id`` BIGINT NOT NULL PRIMARY KEY, ``payload`` VARCHAR(32) NOT NULL) ENGINE=InnoDB"
    Invoke-Mysql "INSERT INTO ``$schema``.``sys_sentinel`` (``sentinel_id``, ``payload``) VALUES (7, 'keep-me')"

    $beforeTables = Invoke-MysqlQuery "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$schema'"
    $beforeUser = Invoke-MysqlQuery "SELECT user_id FROM ``$schema``.``sys_user``"
    $beforeSentinel = Invoke-MysqlQuery "SELECT CONCAT(sentinel_id, ':', payload) FROM ``$schema``.``sys_sentinel``"

    # Exercise the real script with only the schema name changed. The replacement targets
    # the quoted default/allowlist literal, not the seed filenames.
    $content = [IO.File]::ReadAllText($scriptPath).Replace("'security_model'", "'$schema'")
    [IO.File]::WriteAllText($copyPath, $content, (New-Object Text.UTF8Encoding($false)))

    $env:MYSQL_EXE = $MysqlExe
    $output = & pwsh -NoProfile -File $copyPath -RootPassword $RootPassword `
        -DbHost $DbHost -Port $Port -MysqlExe $MysqlExe 2>&1
    $exitCode = $LASTEXITCODE
    $text = ($output | Out-String)
    if ($exitCode -eq 0) {
        throw "保护测试失败：非空库($schema)未被拒绝。输出:`n$text"
    }
    $compact = ($text -replace '\s', '') -replace '\|', ''
    if ($compact -notmatch '没有可信初始化标记') {
        throw "保护测试失败：拒绝原因不是缺少可信标记。输出:`n$text"
    }
    if ($compact -notmatch "已有$beforeTables个表或视图") {
        throw "保护测试失败：没有报告拒绝前的表数量 $beforeTables。输出:`n$text"
    }

    $afterTables = Invoke-MysqlQuery "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$schema'"
    $afterUser = Invoke-MysqlQuery "SELECT user_id FROM ``$schema``.``sys_user``"
    $afterSentinel = Invoke-MysqlQuery "SELECT CONCAT(sentinel_id, ':', payload) FROM ``$schema``.``sys_sentinel``"
    $markerCount = Invoke-MysqlQuery "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$schema' AND table_name='sys_dev_init_marker'"
    if ($afterTables -ne $beforeTables) {
        throw "保护测试失败：表数量变化 $beforeTables -> $afterTables"
    }
    if ($afterUser -ne $beforeUser) {
        throw "保护测试失败：sys_user 哨兵数据变化 '$beforeUser' -> '$afterUser'"
    }
    if ($afterSentinel -ne $beforeSentinel) {
        throw "保护测试失败：sys_sentinel 哨兵数据变化 '$beforeSentinel' -> '$afterSentinel'"
    }
    if ($markerCount -ne '0') {
        throw "保护测试失败：拒绝路径写入了 sys_dev_init_marker，count=$markerCount"
    }

    # R4.PrepareDatabase 必须复用同一保护，且必须把 host/port/user 传给初始化器。
    $r4Script = Join-Path $PSScriptRoot '..\r4\R4.PrepareDatabase.ps1'
    $r4Output = & pwsh -NoProfile -File $r4Script -SchemaName $schema -RootPassword $RootPassword `
        -DbHost $DbHost -DbPort $Port -DbUser root 2>&1
    $r4Exit = $LASTEXITCODE
    $r4Text = ($r4Output | Out-String)
    if ($r4Exit -eq 0) {
        throw "R4 保护测试失败：非空库($schema)未被拒绝。输出:`n$r4Text"
    }
    if ((($r4Text -replace '\s', '') -replace '\|', '') -notmatch '没有可信初始化标记') {
        throw "R4 保护测试失败：拒绝原因不是缺少可信标记。输出:`n$r4Text"
    }
    $r4Sentinel = Invoke-MysqlQuery "SELECT CONCAT(sentinel_id, ':', payload) FROM ``$schema``.``sys_sentinel``"
    if ($r4Sentinel -ne $beforeSentinel) {
        throw "R4 保护测试失败：哨兵数据变化 '$beforeSentinel' -> '$r4Sentinel'"
    }

    # 错端口必须真的连向错端口；若 R4 丢掉 -DbPort 就会误连 3306 并走到清库路径。
    $wrongPort = if ($Port -eq 33999) { 33998 } else { 33999 }
    $wrongOutput = & pwsh -NoProfile -File $r4Script -SchemaName $schema -RootPassword $RootPassword `
        -DbHost $DbHost -DbPort $wrongPort -DbUser root 2>&1
    $wrongExit = $LASTEXITCODE
    $wrongText = ($wrongOutput | Out-String)
    if ($wrongExit -eq 0) {
        throw "R4 目标绑定测试失败：错误端口 $wrongPort 仍执行成功。输出:`n$wrongText"
    }
    if ($wrongText -match '没有可信初始化标记') {
        throw "R4 目标绑定测试失败：错误端口实际落到了 3306 的哨兵库。输出:`n$wrongText"
    }
    $wrongSentinel = Invoke-MysqlQuery "SELECT CONCAT(sentinel_id, ':', payload) FROM ``$schema``.``sys_sentinel``"
    if ($wrongSentinel -ne $beforeSentinel) {
        throw "R4 目标绑定测试失败：错误端口路径改动了哨兵数据 '$beforeSentinel' -> '$wrongSentinel'"
    }
    Write-Host "guard test passed: schema=$schema refused by both entrypoints; tables=$beforeTables unchanged; sentinels intact; wrong port $wrongPort rejected"
} finally {
    if (Test-Path -LiteralPath $copyPath) {
        Remove-Item -LiteralPath $copyPath -Force
    }
    try {
        Invoke-Mysql "DROP DATABASE IF EXISTS ``$schema``"
    } catch {
        Write-Warning "清理测试库失败: $schema ($($_.Exception.Message))"
    }
}
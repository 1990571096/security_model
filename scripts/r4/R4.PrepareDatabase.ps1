param(
    [Parameter(Mandatory = $true)][string]$SchemaName,
    [string]$RootPassword = $env:MYSQL_IT_PASSWORD,
    [string]$DbHost = '127.0.0.1',
    [int]$DbPort = 3306,
    [string]$DbUser = 'root',
    [string]$VabDatasetRoot = $env:SECURITY_MODEL_VAB_DATASET_ROOT,
    [string]$MysqlExe = $(if ($IsWindows -or $env:OS -eq 'Windows_NT') {
        'C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe'
    } else {
        'mysql'
    })
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'R4.Common.ps1')
Assert-R4SchemaName $SchemaName
if ([string]::IsNullOrWhiteSpace($RootPassword)) { throw '需要 MYSQL_IT_PASSWORD 或 -RootPassword' }
if ([string]::IsNullOrWhiteSpace($DbUser)) { throw '需要 -DbUser（与目标 MySQL 实例一致）' }

# R4 初始化必须复用开发初始化的空库保护：sql/eladmin.sql 含 DROP TABLE，
# 不能仅凭 security_model 前缀就清空已有隔离库。目标 host/port/user 必须与应用一致。
$initializer = Join-Path $PSScriptRoot '..\dev\InitializeSecurityModelDatabase.ps1'
if (!(Test-Path -LiteralPath $initializer)) {
    throw "初始化脚本不存在: $initializer"
}
$arguments = @{
    SchemaName = $SchemaName
    RootPassword = $RootPassword
    DbHost = $DbHost
    Port = $DbPort
    DbUser = $DbUser
    MysqlExe = $MysqlExe
}
if (-not [string]::IsNullOrWhiteSpace($VabDatasetRoot)) {
    $arguments.VabDatasetRoot = $VabDatasetRoot
}
& $initializer @arguments
if ($LASTEXITCODE -ne 0) {
    throw "隔离 schema 初始化失败: $SchemaName (exit=$LASTEXITCODE)"
}

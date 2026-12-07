param(
    [string]$SchemaName = 'security_model',
    [string]$StateRoot = '',
    [switch]$Force,
    [string]$DbPassword = $env:MYSQL_IT_PASSWORD
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    $StateRoot = Join-Path $repoRoot ("tmp\deploy-stack\{0}\m2" -f $SchemaName)
}
$topologyPath = Join-Path $StateRoot 'topology.json'
if (Test-Path -LiteralPath $topologyPath) {
    $topology = Get-Content -LiteralPath $topologyPath -Raw | ConvertFrom-Json
    if ($topology.lb -and $topology.lb.pid) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($topology.lb.pid)" -ErrorAction SilentlyContinue
        if ($process -and $process.CommandLine -match 'm2_lb\.py') {
            Stop-Process -Id ([int]$topology.lb.pid) -Force -ErrorAction SilentlyContinue
            Write-Host "m2 load balancer stopped pid=$($topology.lb.pid)"
        }
    }
}
& (Join-Path $PSScriptRoot 'Stop-SecurityModelStack.ps1') -StateRoot $StateRoot -Force:$Force -DbPassword $DbPassword
Write-Host "M2 stack stop requested state=$StateRoot"

param(
    [int]$Port = 18100,
    [string]$OutFile = ''
)

$ErrorActionPreference = 'Stop'
$names = @(
    'security_model_dispatch_events',
    'security_model_dispatch_publish_duration',
    'security_model_dispatch_start_wait'
)
$result = [ordered]@{ sampledAt = (Get-Date).ToString('o'); port = $Port; metrics = [ordered]@{} }
foreach ($name in $names) {
    $uri = "http://127.0.0.1:$Port/actuator/metrics/$name"
    try {
        $result.metrics[$name] = Invoke-RestMethod -Uri $uri -TimeoutSec 10
    } catch {
        $result.metrics[$name] = [ordered]@{ error = $_.Exception.Message }
    }
}
$json = $result | ConvertTo-Json -Depth 12
if (![string]::IsNullOrWhiteSpace($OutFile)) {
    $json | Set-Content -LiteralPath $OutFile -Encoding utf8
    Write-Host "dispatch metrics written: $OutFile"
} else {
    $json
}

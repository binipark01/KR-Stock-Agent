param(
    [int]$Port = 18765
)

$ErrorActionPreference = "Stop"

$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $listeners) {
    Write-Host "No KR Stock Agent UI listener found on port $Port"
    exit 0
}

foreach ($listener in $listeners) {
    $pidToStop = $listener.OwningProcess
    if ($pidToStop -and $pidToStop -ne $PID) {
        Write-Host "Stopping KR Stock Agent UI listener: PID=$pidToStop port=$Port"
        Stop-Process -Id $pidToStop -Force -ErrorAction SilentlyContinue
    }
}

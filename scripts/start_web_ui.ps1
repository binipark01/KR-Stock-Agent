param(
    [Alias("HostName")]
    [string]$ListenHost = "127.0.0.1",
    [int]$Port = 18765,
    [string]$KiwoomEnvFile = "",
    [string]$PythonPath = "",
    [string]$Python = "python",
    [switch]$Restart,
    [switch]$Foreground,
    [switch]$NoHealthCheck
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$logsDir = Join-Path $repoRoot "logs"
New-Item -ItemType Directory -Force -Path $logsDir | Out-Null

if (-not $KiwoomEnvFile) {
    $defaultKiwoomEnvFile = Join-Path $repoRoot "config\kiwoom.env"
    $KiwoomEnvFile = if ($env:KIWOOM_ENV_FILE) { $env:KIWOOM_ENV_FILE } else { $defaultKiwoomEnvFile }
}
if (-not $PythonPath) {
    $repoPythonPath = "$repoRoot\src;$repoRoot"
    $PythonPath = if ($env:PYTHONPATH) { "$repoPythonPath;$env:PYTHONPATH" } else { $repoPythonPath }
}

function Stop-WebUiListener {
    param([int]$TargetPort)

    $listeners = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue
    foreach ($listener in $listeners) {
        $pidToStop = $listener.OwningProcess
        if ($pidToStop -and $pidToStop -ne $PID) {
            Write-Host "Stopping existing KR Stock Agent UI listener: PID=$pidToStop port=$TargetPort"
            Stop-Process -Id $pidToStop -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($Restart) {
    Stop-WebUiListener -TargetPort $Port
    Start-Sleep -Milliseconds 500
}

$env:KIWOOM_ENV_FILE = $KiwoomEnvFile
$env:PYTHONPATH = $PythonPath

$arguments = @("-m", "src.web_ui", "--host", $ListenHost, "--port", [string]$Port)
$url = "http://${ListenHost}:$Port"

if ($Foreground) {
    Write-Host "Starting KR Stock Agent UI in foreground: $url"
    Write-Host "KIWOOM_ENV_FILE=$env:KIWOOM_ENV_FILE"
    Write-Host "PYTHONPATH=$env:PYTHONPATH"
    Push-Location -LiteralPath $repoRoot
    try {
        & $Python @arguments
    }
    finally {
        Pop-Location
    }
    exit $LASTEXITCODE
}

$stdoutLog = Join-Path $logsDir "web_ui_$Port.log"
$stderrLog = Join-Path $logsDir "web_ui_$Port.err.log"

$process = Start-Process `
    -FilePath $Python `
    -ArgumentList $arguments `
    -WorkingDirectory $repoRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $stdoutLog `
    -RedirectStandardError $stderrLog `
    -PassThru

Write-Host "Started KR Stock Agent UI: PID=$($process.Id) URL=$url"
Write-Host "stdout=$stdoutLog"
Write-Host "stderr=$stderrLog"

if (-not $NoHealthCheck) {
    $healthUrl = "$url/api/health"
    $healthy = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $response = Invoke-WebRequest -Uri $healthUrl -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) {
                $healthy = $true
                Write-Host "Health OK: $healthUrl"
                break
            }
        }
        catch {
            if ($process.HasExited) {
                break
            }
        }
    }

    if (-not $healthy) {
        Write-Warning "Health check failed: $healthUrl"
        if (Test-Path -LiteralPath $stderrLog) {
            Write-Host "--- stderr tail ---"
            Get-Content -LiteralPath $stderrLog -Tail 30
        }
        exit 1
    }
}

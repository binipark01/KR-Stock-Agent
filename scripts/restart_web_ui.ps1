param(
    [Alias("HostName")]
    [string]$ListenHost = "127.0.0.1",
    [int]$Port = 18765,
    [string]$KiwoomEnvFile = "",
    [string]$PythonPath = "",
    [string]$Python = "python",
    [switch]$Foreground,
    [switch]$NoHealthCheck
)

$ErrorActionPreference = "Stop"

$startScript = Join-Path $PSScriptRoot "start_web_ui.ps1"
& $startScript `
    -ListenHost $ListenHost `
    -Port $Port `
    -KiwoomEnvFile $KiwoomEnvFile `
    -PythonPath $PythonPath `
    -Python $Python `
    -Restart `
    -Foreground:$Foreground `
    -NoHealthCheck:$NoHealthCheck

exit $LASTEXITCODE

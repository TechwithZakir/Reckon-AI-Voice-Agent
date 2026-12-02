<#
  Starts the self-hosted LiveKit server that was unpacked under .local\livekit (Windows, for testing on your own computer):
      .\scripts\start-livekit-local.ps1
  Then start the console and the agent worker with the same LIVEKIT_* values (they are in .local\livekit\credentials.env), or type them on the Integrations page.
  On the Ubuntu server LiveKit runs in Docker instead: see docs\UBUNTU.md.
#>
$root = Split-Path -Parent $PSScriptRoot
$dir = Join-Path $root ".local\livekit"
$exe = Join-Path $dir "livekit-server.exe"
if (-not (Test-Path $exe)) { Write-Host "livekit-server.exe is not in $dir. Download livekit_*_windows_amd64.zip from https://github.com/livekit/livekit/releases and unpack it there." -ForegroundColor Yellow; exit 1 }
if (-not (Test-Path (Join-Path $dir "livekit.yaml"))) { Write-Host "No livekit.yaml in $dir." -ForegroundColor Yellow; exit 1 }
if (Get-NetTCPConnection -LocalPort 7880 -State Listen -ErrorAction SilentlyContinue) { Write-Host "LiveKit is already listening on port 7880."; exit 0 }
Start-Process -FilePath $exe -ArgumentList "--config", (Join-Path $dir "livekit.yaml") -WorkingDirectory $dir -WindowStyle Hidden -RedirectStandardOutput (Join-Path $dir "server.log") -RedirectStandardError (Join-Path $dir "server.err")
Start-Sleep 3
Write-Host "LiveKit is starting on ws://127.0.0.1:7880 (log: .local\livekit\server.err)."

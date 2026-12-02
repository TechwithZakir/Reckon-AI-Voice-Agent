<#
  Starts the open-source speech server on your own computer (see docs/OPEN-SOURCE-SPEECH.md):
      .\scripts\start-speech-server.ps1                 phase 1: English only
      .\scripts\start-speech-server.ps1 -Bangla         English and Bangla together
  It runs in its own Python environment, .venv-speech, and keeps the models on the GPU. It listens on http://127.0.0.1:8000/v1.
  Then, on the console: Integrations -> "Speech: self-hosted": both addresses = http://127.0.0.1:8000/v1 and voice = af_heart (English) or female (Bangla);
  Agent settings -> Speech: choose Self-hosted for both.
#>
param([int]$Port = 8000, [switch]$Bangla)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv-speech\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Host "No .venv-speech environment: see docs\OPEN-SOURCE-SPEECH.md." -ForegroundColor Yellow; exit 1 }
$m = Join-Path $root ".local\models"
# hearing: distil-medium.en is the careful choice for accented phone English (about 0.9 s here); small.en is faster (about 0.5 s) and slightly less exact
$stt = "en=distil-medium.en"
$env:SPEECH_TTS_EN_VOICES = "af_heart,af_bella,am_michael,bf_emma"
$env:SPEECH_TTS_VOICES = ""
if ($Bangla) {
    $stt += ";bn=" + (Join-Path $m "whisper-medium-bn-ct2")
    $env:SPEECH_TTS_VOICES = "female=" + (Join-Path $m "bangla_tts_female") + ";male=" + (Join-Path $m "bangla_tts_male")
}
$env:SPEECH_STT_MODELS = $stt
$env:SPEECH_SERVER_PORT = "$Port"
$env:PYTHONIOENCODING = "utf-8"
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { Write-Host "Something is already listening on port $Port."; exit 0 }
Start-Process -FilePath $py -ArgumentList "-m", "tools.speech_server.server" -WorkingDirectory $root -WindowStyle Hidden -RedirectStandardOutput (Join-Path $root ".local\speech-server.log") -RedirectStandardError (Join-Path $root ".local\speech-server.err")
Write-Host "Speech server is loading the models (about a minute). Log: .local\speech-server.err   Check: http://127.0.0.1:$Port/health"

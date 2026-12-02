<#
  DEMO MODE: starts the console and API with sample customers, calls and articles so you can look around:   .\scripts\start-demo.ps1
  For your real data use .\scripts\start.ps1 instead. Sample data is only ever loaded here.

  - With no database settings it keeps everything in memory (demo customers; nothing is saved when you stop).
  - With -Postgres it uses the Postgres in DATABASE_URL: it creates the tables, loads the demo data once, and keeps what you do.
  - Without ANTHROPIC_API_KEY the "Try the agent" page tells you what to set; everything else works.
  No real calls are placed and no texts are sent (FakeBackend, stub SMS).
#>
param(
    [switch]$Postgres,          # use DATABASE_URL (postgresql://user:password@localhost:5432/voice_agent)
    [int]$Port = 8080,
    [string]$Token = "dev"      # the console asks for this; it is an admin token for local use only
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv312\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = Join-Path $root ".venv\Scripts\python.exe" }
if (-not (Test-Path $py)) {
    Write-Host "No virtual environment found. Create one with Python 3.12:" -ForegroundColor Yellow
    Write-Host "    py -3.12 -m venv .venv; .\.venv\Scripts\pip install -r requirements.lock"
    exit 1
}

if ($Postgres) {
    if (-not $env:DATABASE_URL) {
        Write-Host "DATABASE_URL is not set. Example:  `$env:DATABASE_URL='postgresql://user:password@localhost:5432/voice_agent'" -ForegroundColor Yellow
        Write-Host "Create the empty database first (createdb voice_agent, or in pgAdmin)."
        exit 1
    }
    Write-Host "Setting up the database tables and demo data..."
    & $py -m agent.dbinit --demo
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $env:TENANT_CONFIG = Join-Path $root "config\local-postgres.yaml"
} else {
    Remove-Item Env:\DATABASE_URL -ErrorAction SilentlyContinue
    $env:TENANT_CONFIG = Join-Path $root "config\demo-co.yaml"
}
$env:API_TOKENS = "${Token}:admin"
$env:VOICE_AGENT_SEED = "1"   # sample calls, articles and customers (demo only)

Write-Host ""
Write-Host "Console:  http://localhost:$Port/      (press Connect to the API and use the token: $Token)"
Write-Host "Try the agent: " -NoNewline
if ($env:ANTHROPIC_API_KEY) { Write-Host "ready (ANTHROPIC_API_KEY is set)" } else { Write-Host "needs ANTHROPIC_API_KEY (set it, then run this again)" }
Write-Host "Stop with Ctrl+C."
Write-Host ""
& $py -m uvicorn api.main:app --port $Port

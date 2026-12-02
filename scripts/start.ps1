<#
  Starts the real system on your computer:   .\scripts\start.ps1

  - Uses the Postgres in DATABASE_URL (create the empty database first: createdb voice_agent, or in pgAdmin).
  - Creates the tables if they are missing. It never loads demo data and never drops anything.
  - Serves the console and API at http://localhost:8080/. The first time you open it you create the administrator account; then add your API keys on the Integrations page.
  Everything you add (customers, knowledge base, settings, keys) is saved in that database. Keys are stored encrypted.
#>
param(
    [int]$Port = 8080,
    [string]$Config = ""                          # default: config\local.yaml (or TENANT_CONFIG if you set it)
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
if (-not $env:DATABASE_URL) {
    Write-Host "DATABASE_URL is not set. Example:" -ForegroundColor Yellow
    Write-Host "    `$env:DATABASE_URL = 'postgresql://user:password@localhost:5432/voice_agent'"
    exit 1
}
if ($Config) { $env:TENANT_CONFIG = $Config } elseif (-not $env:TENANT_CONFIG) { $env:TENANT_CONFIG = Join-Path $root "config\local.yaml" }
Remove-Item Env:\API_TOKENS -ErrorAction SilentlyContinue   # real accounts are used: no shared token
Remove-Item Env:\VOICE_AGENT_SEED -ErrorAction SilentlyContinue

Write-Host "Setting up the database tables..."
& $py -m agent.dbinit
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "Console:  http://localhost:$Port/      (first time: create the administrator account; after that, sign in)"
Write-Host "Config:   $env:TENANT_CONFIG"
Write-Host "Next:     open Integrations and add your keys; Dashboard shows what is still missing for real calls."
Write-Host "Stop with Ctrl+C."
Write-Host ""
& $py -m uvicorn api.main:app --port $Port

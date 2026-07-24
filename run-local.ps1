# Run the agent-core API locally against your cloud Neon DB.
# $0 — no card, no cloud host, no verification.
#
# Usage (from this folder):
#   powershell -ExecutionPolicy Bypass -File run-local.ps1
# Then the API is live at http://localhost:8000  (Ctrl+C to stop).

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

# 1) Load .env into the process environment (values may contain & and ?).
$envPath = Join-Path $root ".env"
if (-not (Test-Path $envPath)) { throw ".env not found at $envPath" }
Get-Content $envPath | ForEach-Object {
    $line = $_.Trim()
    if ($line -eq "" -or $line.StartsWith("#")) { return }
    $idx = $line.IndexOf("=")
    if ($idx -lt 1) { return }
    $name  = $line.Substring(0, $idx).Trim()
    $value = $line.Substring($idx + 1).Trim()
    Set-Item -Path "Env:$name" -Value $value
}

# 2) Locate the venv python (create it first if missing).
$py = Join-Path $root "agent-core\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Host "First run: creating venv + installing deps..." -ForegroundColor Yellow
    Push-Location (Join-Path $root "agent-core")
    python -m venv .venv
    & (Join-Path $root "agent-core\.venv\Scripts\python.exe") -m pip install --upgrade pip
    & (Join-Path $root "agent-core\.venv\Scripts\python.exe") -m pip install -r requirements.txt
    Pop-Location
}

# 3) Run the API.
Write-Host "agent-core running on http://localhost:8000  (Ctrl+C to stop)" -ForegroundColor Green
Set-Location (Join-Path $root "agent-core")
& $py -m uvicorn app.main:app --host 0.0.0.0 --port 8000

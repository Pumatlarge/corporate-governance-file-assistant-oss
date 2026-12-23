$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $project "backend"
Set-Location -LiteralPath $project
& ".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8765 --reload


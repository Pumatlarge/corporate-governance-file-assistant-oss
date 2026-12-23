$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $project

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    $python = Get-Command python -ErrorAction SilentlyContinue
    if (-not $python) {
        throw "未找到 Python 3.12。请先安装 64 位 Python 3.12。"
    }
    & $python.Source -m venv .venv
}

& ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt

$pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
if (-not $pnpm) {
    throw "未找到 pnpm。请先安装 Node.js 20+ 和 pnpm。"
}
Push-Location frontend
try {
    & $pnpm.Source install
    & $pnpm.Source build
} finally {
    Pop-Location
}

Write-Host "环境安装完成。可运行 scripts\开发模式.ps1 启动公司治理文件助手。" -ForegroundColor Green

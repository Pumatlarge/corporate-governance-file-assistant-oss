param([string]$CompilerPath = "")

$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$workspace = Split-Path -Parent $project
$releaseRoot = Join-Path $workspace "发布版本"
$scriptPath = Join-Path $project "installer\CorporateGovernanceFileAssistant.nsi"
$portableExe = Join-Path $releaseRoot "便携版\程序\CorporateGovernanceFileAssistant.exe"

if (-not (Test-Path -LiteralPath $portableExe)) {
    throw "未找到便携版 EXE，请先运行 scripts\构建Windows版.ps1。"
}

if (-not $CompilerPath) {
    $candidates = @(
        (Join-Path $project ".tmp\nsis\makensis.exe"),
        "C:\Program Files (x86)\NSIS\makensis.exe",
        "C:\Program Files\NSIS\makensis.exe"
    )
    $CompilerPath = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}

if (-not $CompilerPath -or -not (Test-Path -LiteralPath $CompilerPath)) {
    throw "未找到 NSIS 命令行编译器 makensis.exe。"
}

Push-Location (Split-Path -Parent $scriptPath)
try {
    & $CompilerPath /V3 $scriptPath
} finally {
    Pop-Location
}
if ($LASTEXITCODE -ne 0) {
    throw "安装版构建失败，退出代码：$LASTEXITCODE"
}

Write-Host "安装版构建完成：发布版本\安装版\CorporateGovernanceFileAssistant-Setup-v1.1.0.exe" -ForegroundColor Green

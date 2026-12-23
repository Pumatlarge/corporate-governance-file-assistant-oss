$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$workspace = Split-Path -Parent $project
$releaseRoot = Join-Path $workspace "发布版本"
$serverReleaseRoot = Join-Path $releaseRoot "服务器文件夹版"
$serverFolder = Join-Path $serverReleaseRoot "CorporateGovernanceFileAssistant-Server-v1.1.0"
$serverZip = Join-Path $serverReleaseRoot "CorporateGovernanceFileAssistant-Server-v1.1.0.zip"
$distRoot = Join-Path $serverReleaseRoot ".build"
Set-Location -LiteralPath $project

Push-Location frontend
try {
    $env:CI = "true"
    $pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
    if (-not $pnpm) { throw "未找到 pnpm，请先运行安装环境脚本。" }
    & $pnpm.Source build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败。" }
} finally {
    Pop-Location
}

$resolvedServerReleaseRoot = [IO.Path]::GetFullPath($serverReleaseRoot)
$resolvedDistRoot = [IO.Path]::GetFullPath($distRoot)
if (-not $resolvedDistRoot.StartsWith($resolvedServerReleaseRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "服务器构建目录越界，已停止构建。"
}
if (Test-Path -LiteralPath $distRoot) { Remove-Item -LiteralPath $distRoot -Recurse -Force }
$buildRoot = Join-Path ([IO.Path]::GetTempPath()) ("CorporateGovernanceFileAssistant-server-" + [guid]::NewGuid().ToString("N"))
try {
    & ".venv\Scripts\python.exe" -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name "CorporateGovernanceFileAssistant-Server" `
        --icon "assets\app-icon-geometry.ico" `
        --version-file "assets\windows-version-info.txt" `
        --workpath $buildRoot `
        --distpath $distRoot `
        --paths "backend" `
        --add-data "frontend\dist;frontend\dist" `
        --add-data "会议文件模板-脱敏版;会议文件模板-脱敏版" `
        --hidden-import "webview.platforms.edgechromium" `
        --hidden-import "win32com.client" `
        launcher.py
    if ($LASTEXITCODE -ne 0) { throw "服务器程序构建失败。" }
} finally {
    $resolvedBuildRoot = [IO.Path]::GetFullPath($buildRoot)
    $resolvedTempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    if ($resolvedBuildRoot.StartsWith($resolvedTempRoot, [StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolvedBuildRoot)) {
        Remove-Item -LiteralPath $resolvedBuildRoot -Recurse -Force
    }
}

$resolvedServerFolder = [IO.Path]::GetFullPath($serverFolder)
if (-not $resolvedServerFolder.StartsWith($resolvedServerReleaseRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "服务器发布目录越界，已停止构建。"
}
if (Test-Path -LiteralPath $serverFolder) { Remove-Item -LiteralPath $serverFolder -Recurse -Force }
New-Item -ItemType Directory -Path $serverFolder -Force | Out-Null
$sourceExe = Join-Path $distRoot "CorporateGovernanceFileAssistant-Server.exe"
Copy-Item -LiteralPath $sourceExe -Destination (Join-Path $serverFolder "CorporateGovernanceFileAssistant-Server.exe")
Copy-Item -Path (Join-Path $project "server-package\*") -Destination $serverFolder -Recurse
foreach ($folder in @("data", "output", "backups", "logs")) {
    $target = Join-Path $serverFolder $folder
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $target ".gitkeep") -Value "" -Encoding ascii
}
if (Test-Path -LiteralPath $serverZip) { Remove-Item -LiteralPath $serverZip -Force }
Compress-Archive -LiteralPath $serverFolder -DestinationPath $serverZip -CompressionLevel Optimal
if (Test-Path -LiteralPath $distRoot) { Remove-Item -LiteralPath $distRoot -Recurse -Force }
Write-Host "服务器文件夹版：$serverFolder" -ForegroundColor Green
Write-Host "服务器压缩包：$serverZip" -ForegroundColor Green

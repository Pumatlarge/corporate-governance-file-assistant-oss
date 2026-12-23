$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$workspace = Split-Path -Parent $project
$releaseRoot = Join-Path $workspace "发布版本"
Set-Location -LiteralPath $project

Push-Location frontend
try {
    if (Test-Path -LiteralPath ".\node_modules\.bin\tsc.cmd") {
        & ".\node_modules\.bin\tsc.cmd" -b
        if ($LASTEXITCODE -eq 0) {
            & ".\node_modules\.bin\vite.cmd" build
        }
    } else {
        $pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
        if (-not $pnpm) {
            throw "未找到 pnpm。请先安装 Node.js 20+ 和 pnpm，或先运行安装环境脚本。"
        }
        $env:CI = "true"
        & $pnpm.Source build
    }
    if ($LASTEXITCODE -ne 0) {
        throw "前端构建失败，退出代码：$LASTEXITCODE"
    }
} finally {
    Pop-Location
}

$buildRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("CorporateGovernanceFileAssistant-build-" + [guid]::NewGuid().ToString("N"))
$distRoot = Join-Path $releaseRoot ".build"
if (Test-Path -LiteralPath $distRoot) {
    Remove-Item -LiteralPath $distRoot -Recurse -Force
}
New-Item -ItemType Directory -Path $buildRoot | Out-Null
try {
    & ".venv\Scripts\python.exe" -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name "CorporateGovernanceFileAssistant" `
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
    if ($LASTEXITCODE -ne 0) {
        throw "Windows 打包失败，退出代码：$LASTEXITCODE。请确认旧版程序已经关闭。"
    }
} finally {
    $resolvedBuildRoot = [System.IO.Path]::GetFullPath($buildRoot)
    $resolvedTempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
    if ($resolvedBuildRoot.StartsWith($resolvedTempRoot) -and (Test-Path -LiteralPath $resolvedBuildRoot)) {
        Remove-Item -LiteralPath $resolvedBuildRoot -Recurse -Force
    }
}

$releaseExe = Join-Path $distRoot "CorporateGovernanceFileAssistant.exe"
$portableRoot = Join-Path $releaseRoot "便携版\程序"
$portableZip = Join-Path $releaseRoot "便携版\CorporateGovernanceFileAssistant-Portable-v1.1.0.zip"
$portableReadme = @"
公司治理文件助手 v1.1.0 - 便携版

1. 双击“CorporateGovernanceFileAssistant.exe”即可运行，无需安装。
2. 首次运行会在本目录自动创建 data 和 output 文件夹。
3. data 保存公司、人员、会议草稿和备份；output 保存生成的会议文件。
4. 搬迁或备份时请复制整个便携版程序文件夹。
5. 目标电脑需要 Microsoft Word 和 Microsoft Edge WebView2 Runtime。
6. “主持词助手”可连接 OpenAI-compatible 接口；API Key 使用当前 Windows 用户 DPAPI 加密。
7. 加密备份和 AI 附件仅创建它们的 Windows 用户可解密；更换电脑后请重新填写 API Key、必要时重新上传附件。
"@

# 不再整体删除便携版程序目录，避免误删用户已经产生的 data、output 和备份。
New-Item -ItemType Directory -Path $portableRoot -Force | Out-Null
try {
    Copy-Item -LiteralPath $releaseExe -Destination (Join-Path $portableRoot "CorporateGovernanceFileAssistant.exe") -Force
    Set-Content -LiteralPath (Join-Path $portableRoot "portable.flag") -Value "portable" -Encoding ascii
    Set-Content -LiteralPath (Join-Path $portableRoot "使用说明.txt") -Encoding utf8 -Value $portableReadme
} catch {
    $fallbackRoot = Join-Path $releaseRoot "便携版\程序-新版"
    New-Item -ItemType Directory -Path $fallbackRoot -Force | Out-Null
    Copy-Item -LiteralPath $releaseExe -Destination (Join-Path $fallbackRoot "CorporateGovernanceFileAssistant.exe") -Force
    Set-Content -LiteralPath (Join-Path $fallbackRoot "portable.flag") -Value "portable" -Encoding ascii
    Set-Content -LiteralPath (Join-Path $fallbackRoot "使用说明.txt") -Encoding utf8 -Value $portableReadme
    Write-Warning "旧便携版程序正在使用，已将新版写入：$fallbackRoot"
}

# 分享 ZIP 只包含程序文件，绝不把本机 data/output 打入分享包。
$packageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("CorporateGovernanceFileAssistant-package-" + [guid]::NewGuid().ToString("N"))
$packagePortableRoot = Join-Path $packageRoot "CorporateGovernanceFileAssistant-Portable-v1.1.0"
$packageZip = Join-Path $packageRoot "CorporateGovernanceFileAssistant-Portable-v1.1.0.zip"
New-Item -ItemType Directory -Path $packagePortableRoot | Out-Null
try {
    Copy-Item -LiteralPath $releaseExe -Destination (Join-Path $packagePortableRoot "CorporateGovernanceFileAssistant.exe")
    Set-Content -LiteralPath (Join-Path $packagePortableRoot "portable.flag") -Value "portable" -Encoding ascii
    Set-Content -LiteralPath (Join-Path $packagePortableRoot "使用说明.txt") -Encoding utf8 -Value $portableReadme
    Compress-Archive -LiteralPath $packagePortableRoot -DestinationPath $packageZip -CompressionLevel Optimal
    Move-Item -LiteralPath $packageZip -Destination $portableZip -Force
} finally {
    $resolvedPackageRoot = [System.IO.Path]::GetFullPath($packageRoot)
    $resolvedTempRoot = [System.IO.Path]::GetFullPath([System.IO.Path]::GetTempPath())
    if ($resolvedPackageRoot.StartsWith($resolvedTempRoot) -and (Test-Path -LiteralPath $resolvedPackageRoot)) {
        Remove-Item -LiteralPath $resolvedPackageRoot -Recurse -Force
    }
}
Write-Host "构建完成：$releaseExe" -ForegroundColor Green
Write-Host "便携版目录：$portableRoot" -ForegroundColor Green
Write-Host "便携版压缩包：$portableZip" -ForegroundColor Green
if (Test-Path -LiteralPath $distRoot) {
    Remove-Item -LiteralPath $distRoot -Recurse -Force
}

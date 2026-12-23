$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $root "CorporateGovernanceFileAssistant-Server.exe"
if (-not (Test-Path -LiteralPath (Join-Path $root "server-config.json"))) {
    throw "尚未初始化，请先运行【初始化服务器.ps1】。"
}
$process = Start-Process -FilePath $exe -ArgumentList "--server-backup" -WorkingDirectory $root -WindowStyle Hidden -Wait -PassThru
if ($process.ExitCode -ne 0) { throw "备份失败，请查看 logs\server.log。" }
$target = Get-Content -LiteralPath (Join-Path $root "last-manual-backup.txt") -Raw -Encoding utf8
Write-Host "备份完成：$target" -ForegroundColor Green

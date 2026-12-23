$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pidPath = Join-Path $root "server.pid"
if (-not (Test-Path -LiteralPath $pidPath)) {
    Write-Host "服务器当前未运行。" -ForegroundColor Yellow
    exit 0
}
$serverPid = [int](Get-Content -LiteralPath $pidPath -Raw)
$process = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
if ($process) {
    Stop-Process -Id $serverPid
    $process.WaitForExit(10000) | Out-Null
}
Remove-Item -LiteralPath $pidPath -Force -ErrorAction SilentlyContinue
Write-Host "服务器已停止。" -ForegroundColor Green

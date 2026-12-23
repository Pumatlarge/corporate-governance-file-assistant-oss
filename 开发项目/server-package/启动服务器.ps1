$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $root "CorporateGovernanceFileAssistant-Server.exe"
$configPath = Join-Path $root "server-config.json"
$pidPath = Join-Path $root "server.pid"
if (-not (Test-Path -LiteralPath $exe)) { throw "缺少服务器程序：$exe" }
if (-not (Test-Path -LiteralPath $configPath)) { throw "尚未初始化，请先运行【初始化服务器.ps1】。" }
if (Test-Path -LiteralPath $pidPath) {
    $existingPid = [int](Get-Content -LiteralPath $pidPath -Raw)
    if (Get-Process -Id $existingPid -ErrorAction SilentlyContinue) {
        Write-Host "服务器已在运行，进程号：$existingPid" -ForegroundColor Yellow
        exit 0
    }
    Remove-Item -LiteralPath $pidPath -Force
}
$config = Get-Content -LiteralPath $configPath -Raw -Encoding utf8 | ConvertFrom-Json
$process = Start-Process -FilePath $exe -ArgumentList "--server" -WorkingDirectory $root -WindowStyle Hidden -PassThru
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 250
    if (Test-Path -LiteralPath $pidPath) { break }
    if ($process.HasExited) { throw "服务器启动失败，请查看 logs\server.log。" }
}
$machine = [System.Net.Dns]::GetHostName()
Write-Host "公司治理文件助手服务器已启动。" -ForegroundColor Green
Write-Host "本机访问：http://127.0.0.1:$($config.port)"
Write-Host "局域网访问：http://${machine}:$($config.port)"
Write-Host "停止服务请运行【停止服务器.ps1】。"

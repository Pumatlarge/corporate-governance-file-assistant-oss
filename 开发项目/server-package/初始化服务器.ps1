param([switch]$Force)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$configPath = Join-Path $root "server-config.json"
if ((Test-Path -LiteralPath $configPath) -and -not $Force) {
    throw "server-config.json 已存在。为避免覆盖账号和目录设置，请先备份；确需重建时使用 -Force。"
}

$bytes = New-Object byte[] 24
$generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $generator.GetBytes($bytes)
} finally {
    $generator.Dispose()
}
$password = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
$config = [ordered]@{
    host = "127.0.0.1"
    port = 8765
    username = "admin"
    password = $password
    data_directory = "data"
    output_directory = "output"
    backup_directory = "backups"
    backup_retention_days = 30
}
$config | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding utf8
foreach ($folder in @("data", "output", "backups", "logs")) {
    New-Item -ItemType Directory -Path (Join-Path $root $folder) -Force | Out-Null
}

$machine = [System.Net.Dns]::GetHostName()
Write-Host "服务器初始化完成。" -ForegroundColor Green
Write-Host "访问地址：http://127.0.0.1:8765"
Write-Host "管理员账号：admin"
Write-Host "管理员密码：$password" -ForegroundColor Yellow
Write-Host "请立即把密码保存到公司的密码管理器；server-config.json 仅允许服务器管理员读取。"
Write-Host "如需把备份写到其他磁盘或 NAS 映射路径，请修改 backup_directory。"

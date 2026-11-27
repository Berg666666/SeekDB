<#
.SYNOPSIS
    停止 seekdb 并关闭 WSL 虚拟机。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\stop_db.ps1
#>

$ErrorActionPreference = 'Continue'

# 与 start_db.ps1 / status_db.ps1 保持一致：未设置环境变量时默认 Ubuntu，
# 否则 `wsl -d ''` 会失败而 systemctl stop 静默不执行，只剩下一句「已停止」的假象。
$Distro = $env:SEEKDB_WSL_DISTRO; if (-not $Distro) { $Distro = 'Ubuntu' }

Write-Host "停止 seekdb 服务 ..."
wsl -d $Distro -u root -- systemctl stop seekdb 2>$null

Write-Host "关闭 WSL 虚拟机（同时结束保活进程） ..."
wsl --shutdown
Start-Sleep -Seconds 2

$c = New-Object System.Net.Sockets.TcpClient
try {
    $c.Connect('127.0.0.1', 2881); $c.Close()
    Write-Host "警告：2881 端口仍在监听" -ForegroundColor Yellow
} catch {
    Write-Host "已停止：2881 端口不再监听" -ForegroundColor Green
}

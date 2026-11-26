<#
.SYNOPSIS
    查看 seekdb 运行状态。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\status_db.ps1
#>

$Distro = $env:SEEKDB_WSL_DISTRO; if (-not $Distro) { $Distro = 'Ubuntu' }
$env:WSL_UTF8 = 1

Write-Host "=== WSL 发行版 ==="
wsl -l -v

Write-Host "`n=== seekdb 服务 ==="
wsl -d $Distro -u root -- systemctl is-active seekdb 2>&1
wsl -d $Distro -u root -- systemctl show seekdb -p ActiveState,SubState,ExecMainStartTimestamp 2>&1

Write-Host "`n=== 端口 2881 ==="
$c = New-Object System.Net.Sockets.TcpClient
try {
    $c.Connect('127.0.0.1', 2881); $c.Close()
    Write-Host "  可连接" -ForegroundColor Green
} catch {
    Write-Host "  不可连接（先执行 scripts\start_db.ps1）" -ForegroundColor Yellow
}

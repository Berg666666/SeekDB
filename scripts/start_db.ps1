<#
.SYNOPSIS
    启动 WSL 中的 seekdb，并保持虚拟机存活（否则空闲几十秒后 WSL 会自动关机）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\start_db.ps1
#>

$ErrorActionPreference = 'Stop'
$Distro = $env:SEEKDB_WSL_DISTRO; if (-not $Distro) { $Distro = 'Ubuntu' }
$Port   = 2881

function Test-Port {
    param([int]$P)
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $c.Connect('127.0.0.1', $P)
        $c.Close()
        return $true
    } catch { return $false }
}

Write-Host "[1/4] 检查 WSLService ..."
$svc = Get-Service -Name WSLService -ErrorAction SilentlyContinue
if ($svc.StartType -eq 'Disabled') {
    Write-Host "  WSLService 处于禁用状态，请在管理员 PowerShell 中执行：" -ForegroundColor Yellow
    Write-Host "    sc.exe config WSLService start= demand" -ForegroundColor Yellow
    Write-Host "    Start-Service WSLService" -ForegroundColor Yellow
    exit 1
}
if ($svc.Status -ne 'Running') { Start-Service WSLService }

Write-Host "[2/4] 启动 seekdb 服务 ..."
$keepAlive = Start-Process -FilePath 'wsl.exe' `
    -ArgumentList @('-d', $Distro, '-u', 'root', '--', 'bash', '-c', 'systemctl start seekdb; exec tail -f /dev/null') `
    -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 1

Write-Host "[3/4] 等待端口 $Port ..."
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    if (Test-Port -P $Port) { $ok = $true; break }
    Start-Sleep -Seconds 1
}

Write-Host "[4/4] 结果"
if ($ok) {
    Write-Host "  seekdb 已就绪: 127.0.0.1:$Port" -ForegroundColor Green
    Write-Host "  保活进程 PID: $($keepAlive.Id)（关闭它或执行 stop_db.ps1 会停止数据库）"
} else {
    Write-Host "  端口 $Port 未监听，请查看日志：" -ForegroundColor Red
    Write-Host "    wsl -d $Distro -u root -- tail -50 /var/lib/seekdb/log/observer.log"
    exit 1
}

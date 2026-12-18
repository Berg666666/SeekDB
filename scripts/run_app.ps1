# 启动智能图书馆 Web 应用
#   前置：seekdb 已启动（scripts/start_db.ps1）
#   访问：http://127.0.0.1:8000
param(
    [string]$HostAddr = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "未找到虚拟环境 $python" -ForegroundColor Red
    Write-Host "请先执行：python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt -r requirements-image.txt"
    exit 1
}

if (-not (Test-Path ".env")) {
    Write-Host "提示：未找到 .env，将使用默认配置（127.0.0.1:2881/library）" -ForegroundColor Yellow
}

& $python "scripts\check_env.py"
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$uvArgs = @("-m", "uvicorn", "app.main:app", "--host", $HostAddr, "--port", $Port)
if (-not $NoReload) { $uvArgs += "--reload" }

Write-Host "启动 Web 应用 http://${HostAddr}:${Port}" -ForegroundColor Green
Write-Host "首次访问（或应用重启后）会先进入登录页 http://${HostAddr}:${Port}/login" -ForegroundColor DarkGray
Write-Host "按 Ctrl+C 停止" -ForegroundColor DarkGray
& $python @uvArgs

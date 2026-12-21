<#
.SYNOPSIS
    MeetingMind 启动脚本（默认启动原生 PyQt6 Windows 11 Fluent 桌面客户端；支持 -Exe 运行打包程序，或 -Webview/-Browser/-Dev 启动 Web 模式）。
.EXAMPLE
    .\start.ps1                   # 源码一键启动原生 PyQt6 Fluent 桌面窗口（无需 Node.js）
    .\start.ps1 -Exe              # 直接运行已构建的 dist\MeetingMind.exe
    .\start.ps1 -Portable         # 便携数据目录模式启动
    .\start.ps1 -Webview          # 旧版 WebView2 壳层启动 React 前端
    .\start.ps1 -Browser          # Edge/Chrome 独立应用窗口 + 系统托盘模式
    .\start.ps1 -Dev              # 开发者双端热重载模式 (FastAPI + Vite HMR)
#>

[CmdletBinding()]
param(
    [switch]$Exe,
    [switch]$Dev,
    [switch]$Webview,
    [switch]$Browser,
    [switch]$Portable,
    [int]$BackendPort = 18080,
    [int]$FrontendPort = 15173,
    [string]$BindHost = "127.0.0.1",
    [switch]$Reload
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $ProjectRoot "backend"
$FrontendDir = Join-Path $ProjectRoot "frontend"
$FrontendDistIndex = Join-Path $FrontendDir "dist\index.html"
$DesktopScript = Join-Path $ProjectRoot "desktop_app.py"
$VenvPython = Join-Path $env:LOCALAPPDATA "MeetingMindBuildVenv\Scripts\python.exe"

function Test-PortInUse {
    param([int]$Port)
    try {
        $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($conn) {
            return $conn | Select-Object -First 1
        }
    } catch {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
            $wait = $async.AsyncWaitHandle.WaitOne(200, $false)
            if ($wait -and $client.Connected) {
                return [pscustomobject]@{ OwningProcess = 0 }
            }
        } catch {
            return $null
        } finally {
            $client.Close()
        }
    }
    return $null
}

# ------------------------------------------------------------
# Mode 1: Launch packaged standalone EXE (-Exe)
# ------------------------------------------------------------
if ($Exe) {
    $candidates = @(
        (Join-Path $ProjectRoot "dist\MeetingMind.exe"),
        (Join-Path $ProjectRoot "dist\MeetingMind\MeetingMind.exe")
    )
    $exePath = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $exePath) {
        Write-Host "[ERROR] 未找到已打包的 MeetingMind.exe，请先执行 .\build_exe.ps1 进行打包。" -ForegroundColor Red
        exit 1
    }
    $exeArgs = @()
    if ($Portable) { $exeArgs += "--portable" }
    if ($Webview) { $exeArgs += "--webview" }
    if ($Browser) { $exeArgs += "--browser" }
    if ($PSBoundParameters.ContainsKey("BackendPort")) { $exeArgs += @("--port", "$BackendPort") }

    Write-Host "[MeetingMind] 启动独立桌面程序: $exePath" -ForegroundColor Cyan
    if ($exeArgs.Count -gt 0) {
        Start-Process -FilePath $exePath -ArgumentList $exeArgs
    } else {
        Start-Process -FilePath $exePath
    }
    exit 0
}

# ------------------------------------------------------------
# Mode 2: Legacy Dual-Server Hot-Reload Dev Mode (-Dev)
# ------------------------------------------------------------
if ($Dev) {
    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  MeetingMind 开发热重载模式 (-Dev: FastAPI + Vite HMR)" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan

    $beOccupied = Test-PortInUse -Port $BackendPort
    if ($beOccupied) {
        Write-Host "[ERROR] 后端端口 $BackendPort 已被占用 (PID: $($beOccupied.OwningProcess))。" -ForegroundColor Red
        exit 1
    }
    $feOccupied = Test-PortInUse -Port $FrontendPort
    if ($feOccupied) {
        Write-Host "[ERROR] 前端端口 $FrontendPort 已被占用 (PID: $($feOccupied.OwningProcess))。" -ForegroundColor Red
        exit 1
    }

    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
        Write-Host "[INFO] 正在安装前端依赖 (npm install) ..." -ForegroundColor Yellow
        Push-Location $FrontendDir
        npm install
        Pop-Location
    }

    $backendUrl = "http://${BindHost}:${BackendPort}"
    $frontendUrl = "http://${BindHost}:${FrontendPort}"
    $reloadFlag = if ($Reload) { "--reload" } else { "" }

    Write-Host "[1/2] 启动后端服务: $backendUrl ..." -ForegroundColor Green
    $backendCmd = "`$env:MEETINGMIND_HOST='$BindHost'; `$env:MEETINGMIND_PORT='$BackendPort'; `$env:MEETINGMIND_FRONTEND_PORT='$FrontendPort'; Set-Location '$BackendDir'; python run.py --host $BindHost --port $BackendPort $reloadFlag"
    $backendProc = Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-Command", $backendCmd) -PassThru

    Write-Host "[2/2] 启动前端开发工作台: $frontendUrl (代理 -> $backendUrl) ..." -ForegroundColor Green
    $frontendCmd = "`$env:VITE_PORT='$FrontendPort'; `$env:VITE_API_TARGET='$backendUrl'; Set-Location '$FrontendDir'; npm run dev -- --host $BindHost --port $FrontendPort"
    $frontendProc = Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-Command", $frontendCmd) -PassThru

    Write-Host "[INFO] 等待后端健康检查就绪..." -ForegroundColor DarkGray
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $resp = Invoke-RestMethod -Uri "$backendUrl/api/health" -TimeoutSec 2
            if ($resp.status -eq "ok") {
                $ready = $true
                break
            }
        } catch {
            # still booting
        }
    }

    Write-Host ""
    Write-Host "------------------------------------------------------------" -ForegroundColor DarkCyan
    Write-Host ("  后端健康状态 : " + ($(if ($ready) { "OK (已就绪)" } else { "启动中，请稍候刷新" }))) -ForegroundColor $(if ($ready) { "Green" } else { "Yellow" })
    Write-Host "  前端工作台   : $frontendUrl" -ForegroundColor Cyan
    Write-Host "  后端服务根址 : $backendUrl" -ForegroundColor Cyan
    Write-Host "  Swagger 文档 : $backendUrl/docs" -ForegroundColor Magenta
    Write-Host "  进程 PID     : 后端=$($backendProc.Id) | 前端=$($frontendProc.Id)" -ForegroundColor DarkGray
    Write-Host "------------------------------------------------------------" -ForegroundColor DarkCyan
    exit 0
}

# ------------------------------------------------------------
# Mode 3 (Default): Unified Single-Process PyQt6 Fluent Desktop App
# ------------------------------------------------------------
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  MeetingMind 原生桌面应用 (PyQt6 + Win11 Fluent) — 单进程启动" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if (($Browser -or $Webview) -and (-not (Test-Path $FrontendDistIndex))) {
    Write-Host "[INFO] 未检测到前端构建产物 (frontend/dist)，正在自动构建..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            npm install
            if ($LASTEXITCODE -ne 0) { throw "npm install 失败" }
        }
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build 失败" }
    } finally {
        Pop-Location
    }
}

$LaunchPython = "python"
if (Test-Path $VenvPython) {
    & $VenvPython -c "import qfluentwidgets" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $LaunchPython = $VenvPython
    }
}
$LaunchArgs = @($DesktopScript)
if ($Portable) { $LaunchArgs += "--portable" }
if ($Webview) { $LaunchArgs += "--webview" }
if ($Browser) { $LaunchArgs += "--browser" }
if ($PSBoundParameters.ContainsKey("BackendPort")) { $LaunchArgs += @("--port", "$BackendPort") }

Write-Host "[INFO] Python 解释器: $LaunchPython" -ForegroundColor DarkGray
Write-Host "[INFO] 正在启动 MeetingMind 原生 Windows 11 Fluent 桌面窗口（关闭窗口即自动安全退出）..." -ForegroundColor Green
& $LaunchPython @LaunchArgs
exit $LASTEXITCODE

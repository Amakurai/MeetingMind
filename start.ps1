<#
.SYNOPSIS
    MeetingMind 启动脚本（默认启动原生 PyQt6 Windows 11 Fluent 桌面客户端；支持 -Exe 运行独立打包程序）。
.EXAMPLE
    .\start.ps1                   # 源码一键启动原生 PyQt6 Fluent 桌面窗口
    .\start.ps1 -Exe              # 直接运行已构建的独立桌面程序（优先目录快启版）
    .\start.ps1 -Portable         # 便携数据目录模式启动
    .\start.ps1 -Demo             # 隔离沙箱演示模式启动
#>

[CmdletBinding()]
param(
    [switch]$Exe,
    [switch]$Demo,
    [switch]$Portable,
    [int]$BackendPort = 18080,
    [string]$BindHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$DesktopScript = Join-Path $ProjectRoot "desktop_app.py"
$VenvPython = Join-Path $env:LOCALAPPDATA "MeetingMindBuildVenv\Scripts\python.exe"

# ------------------------------------------------------------
# Mode 1: Launch packaged standalone EXE (-Exe)
# ------------------------------------------------------------
if ($Exe) {
    $candidates = @(
        (Join-Path $ProjectRoot "dist\MeetingMind\MeetingMind.exe"),
        (Join-Path $ProjectRoot "dist\MeetingMind.exe")
    )
    $exePath = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $exePath) {
        Write-Host "[ERROR] 未找到已打包的 MeetingMind.exe，请先执行 .\build_exe.ps1 进行打包。" -ForegroundColor Red
        exit 1
    }
    $exeArgs = @()
    if ($Demo) { $exeArgs += "--demo" }
    if ($Portable) { $exeArgs += "--portable" }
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
# Mode 2 (Default): Unified Single-Process PyQt6 Fluent Desktop App
# ------------------------------------------------------------
Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  MeetingMind 原生桌面应用 (PyQt6 + Win11 Fluent) — 单进程启动" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

$LaunchPython = "python"
if (Test-Path $VenvPython) {
    & $VenvPython -c "import qfluentwidgets" 2>$null
    if ($LASTEXITCODE -eq 0) {
        $LaunchPython = $VenvPython
    }
}
$LaunchArgs = @($DesktopScript)
if ($Demo) { $LaunchArgs += "--demo" }
if ($Portable) { $LaunchArgs += "--portable" }
if ($PSBoundParameters.ContainsKey("BackendPort")) { $LaunchArgs += @("--port", "$BackendPort") }

$env:MEETINGMIND_HOST = $BindHost
Write-Host "[INFO] Python 解释器: $LaunchPython" -ForegroundColor DarkGray
Write-Host "[INFO] 正在启动 MeetingMind 原生 Windows 11 Fluent 桌面窗口（关闭窗口即自动安全退出）..." -ForegroundColor Green
& $LaunchPython @LaunchArgs
exit $LASTEXITCODE

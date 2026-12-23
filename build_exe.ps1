<#
.SYNOPSIS
    MeetingMind 独立 Windows 桌面应用 (.exe) 一键洁净构建脚本。
.DESCRIPTION
    1. 构建前端生产包 (frontend/dist)
    2. 在纯 ASCII 路径 (%LOCALAPPDATA%\MeetingMindBuildVenv) 创建/复用基于官方 CPython 的洁净虚拟环境
       （避免 Anaconda 全局环境膨胀与中文目录 venv DLL 初始化限制）
    3. 调用 PyInstaller + MeetingMind.spec 输出独立桌面程序 dist\MeetingMind.exe（或 onedir）
    4. 自动运行 --smoke-test 校验打包产物
.EXAMPLE
    .\build_exe.ps1
    .\build_exe.ps1 -Mode onedir
    .\build_exe.ps1 -Mode onedir -OfflineASR
    .\build_exe.ps1 -Mode onedir -OfflineASR -OfflineTranslation
    .\build_exe.ps1 -SkipFrontendBuild
#>

[CmdletBinding()]
param(
    [ValidateSet("onefile", "onedir")]
    [string]$Mode = "onefile",
    [switch]$OfflineASR,
    [switch]$OfflineTranslation,
    [switch]$Demo,
    [switch]$SkipFrontendBuild,
    [switch]$RecreateVenv,
    [switch]$SkipSmokeTest
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$FrontendDir = Join-Path $ProjectRoot "frontend"
$FrontendDistIndex = Join-Path $FrontendDir "dist\index.html"
$DistDir = Join-Path $ProjectRoot "dist"
$SpecFile = Join-Path $ProjectRoot "MeetingMind.spec"
$VenvDir = Join-Path $env:LOCALAPPDATA "MeetingMindBuildVenv"
$WorkDir = Join-Path $env:TEMP "mm_pyinstaller_work"
$ModelDir = Join-Path $env:LOCALAPPDATA "MeetingMindModels\whisper-small"
$TranslationDir = Join-Path $env:LOCALAPPDATA "MeetingMindModels\translation"
if ($Mode -eq "onedir" -and (Test-Path -LiteralPath (Join-Path $DistDir "MeetingMind\MeetingMindData"))) {
    throw "目标目录内有便携版用户数据。请先备份并移出 MeetingMindData，再更新程序。"
}

function Resolve-BasePython {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:APPDATA\uv\python\cpython-3.12-windows-x86_64-none\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe",
        "$env:APPDATA\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe"
    )
    foreach ($p in $candidates) {
        if (Test-Path $p) {
            return $p
        }
    }
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) {
        return $pyCmd.Source
    }
    throw "未找到可用的 Python 解释器，请先安装 Python 3.11+。"
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  MeetingMind 独立桌面应用 (.exe) 一键构建  [Mode: $Mode]" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# Step 1: Optional Frontend SPA build (PyQt6 Fluent desktop does not require Node/npm)
if (-not $SkipFrontendBuild -and (Test-Path (Join-Path $FrontendDir "package.json")) -and (-not (Test-Path $FrontendDistIndex))) {
    Write-Host "[1/4] 构建可选 Web 备用静态资源 (frontend/dist) ..." -ForegroundColor Green
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            Write-Host "      检测到缺少 node_modules，正在执行 npm ci ..." -ForegroundColor Yellow
            npm.cmd ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm ci 失败 (exit $LASTEXITCODE)" }
        }
        npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build 失败 (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
} else {
    Write-Host "[1/4] 使用原生 PyQt6 Windows 11 Fluent 前端（跳过 Node/Vite 重构）" -ForegroundColor DarkGray
}

# Step 2: Prepare clean ASCII build venv
Write-Host "[2/4] 准备洁净 ASCII 构建虚拟环境: $VenvDir" -ForegroundColor Green
if ($RecreateVenv -and (Test-Path $VenvDir)) {
    Remove-Item -Recurse -Force $VenvDir
}

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    $BasePython = Resolve-BasePython
    Write-Host "      使用基础解释器: $BasePython" -ForegroundColor DarkGray
    & $BasePython -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "创建构建虚拟环境失败" }

    Write-Host "      安装精简桌面打包依赖 ..." -ForegroundColor Yellow
    & $VenvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) { throw "pip 升级失败" }

    & $VenvPython -m pip install `
        "fastapi>=0.115.0" `
        "uvicorn[standard]>=0.32.0" `
        "sqlalchemy>=2.0.36" `
        "pymysql>=1.1.0" `
        "cryptography>=42.0.0" `
        "pydantic>=2.10.0" `
        "pydantic-settings>=2.0.0" `
        "python-multipart>=0.0.12" `
        "httpx>=0.27.0" `
        "websockets>=13.1" `
        "PyQt6>=6.7.0" `
        "PyQt6-Fluent-Widgets>=1.7.0" `
        "pyinstaller>=6.15.0" `
        "pillow>=10.0.0" `
        "pystray>=0.19.5" `
        "pywin32>=308"
    if ($LASTEXITCODE -ne 0) { throw "构建依赖安装失败" }
} else {
    Write-Host "      复用已有洁净构建环境 (传 -RecreateVenv 可强制重建)" -ForegroundColor DarkGray
}

# 增量补齐 PyQt6 Fluent 桌面框架、Markdown 渲染、PDF 与 DOCX 知识库解析依赖（兼容复用的老构建环境）。
& $VenvPython -m pip install --disable-pip-version-check `
    "PyQt6>=6.7.0" "PyQt6-Fluent-Widgets>=1.7.0" `
    "markdown-it-py>=3.0,<5" "pypdf>=4.0.0" "python-docx>=1.1.0" `
    "pymysql>=1.1.0" "cryptography>=42.0.0" `
    "openpyxl>=3.1.0" "python-pptx>=1.0.0" "edge-tts>=6.1.0" "setuptools<81"
if ($LASTEXITCODE -ne 0) { throw "PyQt6 Fluent 与文档解析依赖安装失败" }

if ($OfflineASR -or $OfflineTranslation) {
    Write-Host "      准备本地模型依赖 ..." -ForegroundColor Yellow
    & $VenvPython -m pip install -r (Join-Path $ProjectRoot "backend\requirements-offline.txt")
    if ($LASTEXITCODE -ne 0) { throw "本地模型依赖安装失败" }
}
if ($OfflineTranslation) {
    & $VenvPython (Join-Path $ProjectRoot "scripts\prepare_translation_models.py") $TranslationDir
    if ($LASTEXITCODE -ne 0) { throw "离线翻译模型准备失败" }
}
if ($OfflineASR) {
    & $VenvPython (Join-Path $ProjectRoot "scripts\prepare_offline_model.py") $ModelDir
    if ($LASTEXITCODE -ne 0) { throw "离线识别模型下载或校验失败" }
}

# Ensure build icon exists
$IconIco = Join-Path $ProjectRoot "assets\app_icon.ico"
if (-not (Test-Path $IconIco)) {
    Write-Host "[WARN] 未检测到 assets\app_icon.ico，将使用默认 EXE 图标。" -ForegroundColor Yellow
}

# Step 3: Run PyInstaller
Write-Host "[3/4] 执行 PyInstaller 打包 (workpath: $WorkDir) ..." -ForegroundColor Green
if (Test-Path $WorkDir) {
    Remove-Item -Recurse -Force $WorkDir -ErrorAction SilentlyContinue
}
New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null

$PreviousMode = $env:MEETINGMIND_BUILD_MODE
$PreviousDemo = $env:MEETINGMIND_BUILD_DEMO
$env:MEETINGMIND_BUILD_DEMO = if ($Demo) { "1" } else { $null }
$PreviousModelDir = $env:MEETINGMIND_BUILD_MODEL_DIR
$PreviousTranslationDir = $env:MEETINGMIND_BUILD_TRANSLATION_DIR
$env:MEETINGMIND_BUILD_MODE = $Mode
$env:MEETINGMIND_BUILD_MODEL_DIR = if ($OfflineASR) { $ModelDir } else { $null }
$env:MEETINGMIND_BUILD_TRANSLATION_DIR = if ($OfflineTranslation) { $TranslationDir } else { $null }
Push-Location $ProjectRoot
try {
    & $VenvPython -m PyInstaller --clean --noconfirm --workpath $WorkDir --distpath $DistDir $SpecFile
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败 (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
    $env:MEETINGMIND_BUILD_MODE = $PreviousMode
    $env:MEETINGMIND_BUILD_DEMO = $PreviousDemo
    $env:MEETINGMIND_BUILD_MODEL_DIR = $PreviousModelDir
    $env:MEETINGMIND_BUILD_TRANSLATION_DIR = $PreviousTranslationDir
}

if ($Mode -eq "onefile") {
    $ExePath = Join-Path $DistDir "MeetingMind.exe"
} else {
    $ExePath = Join-Path $DistDir "MeetingMind\MeetingMind.exe"
}

if (-not (Test-Path $ExePath)) {
    throw "未找到预期构建产物: $ExePath"
}

$ExeItem = Get-Item $ExePath
$SizeMB = [Math]::Round($ExeItem.Length / 1MB, 2)

# Normalize inherited Windows Low Mandatory Level (e.g. from sandboxed workspace folders)
# so double-clicking the built EXE always launches at Medium integrity and can write %LOCALAPPDATA%\MeetingMind.
$aclText = (icacls $ExePath 2>&1) -join "`n"
if ($aclText -match "Low Mandatory Level") {
    Write-Host "      [INFO] 检测到构建产物继承了 Windows Low Mandatory Level 标签，正在恢复为 Medium 完整性级别..." -ForegroundColor Yellow
    if ($Mode -eq "onedir") {
        $OnedirRoot = Join-Path $DistDir "MeetingMind"
        & icacls $OnedirRoot /setintegritylevel "(OI)(CI)Medium" /Q 2>$null | Out-Null
        & icacls $OnedirRoot /setintegritylevel Medium /T /Q 2>$null | Out-Null
    } else {
        & icacls $ExePath /setintegritylevel Medium /Q 2>$null | Out-Null
    }
    $aclText = (icacls $ExePath 2>&1) -join "`n"
    if ($aclText -match "Low Mandatory Level") {
        Write-Host "      [WARN] 当前环境无法提升文件完整性级别；如需直接双击运行，请在普通终端执行: icacls `"$ExePath`" /setintegritylevel Medium" -ForegroundColor Yellow
    } else {
        Write-Host "      [OK] 已将构建产物恢复为 Medium Mandatory Level" -ForegroundColor Green
    }
}

# Step 4: Automated headless smoke test on the built EXE
if (-not $SkipSmokeTest) {
    Write-Host "[4/4] 对打包产物执行无窗口自检 (--smoke-test) ..." -ForegroundColor Green
    $SmokeOut = Join-Path $env:TEMP "mm_exe_smoke_report.json"
    $SmokeDataDir = Join-Path $env:TEMP "mm_exe_smoke_data"
    $SmokeStageDir = Join-Path $env:TEMP "mm_exe_smoke_stage"
    if (Test-Path $SmokeOut) { Remove-Item -Force $SmokeOut }
    if (Test-Path $SmokeDataDir) { Remove-Item -Recurse -Force $SmokeDataDir }

    # Check Windows Low Mandatory Integrity BEFORE executing so a hidden 0xC0000142 dialog never blocks headless QA.
    $aclText = (icacls $ExePath 2>&1) -join "`n"
    $SmokeTargetExe = $ExePath
    $UsedStage = $false
    if ($aclText -match "Low Mandatory Level") {
        Write-Host "      [INFO] 构建产物仍带 Low Mandatory Level 标签，将复制至正常完整性临时目录执行自检..." -ForegroundColor Yellow
        if (Test-Path $SmokeStageDir) { Remove-Item -Recurse -Force $SmokeStageDir }
        New-Item -ItemType Directory -Path $SmokeStageDir -Force | Out-Null
        if ($Mode -eq "onefile") {
            $SmokeTargetExe = Join-Path $SmokeStageDir "MeetingMind.exe"
            Copy-Item -Force $ExePath $SmokeTargetExe
        } else {
            Copy-Item -Recurse -Force (Join-Path $DistDir "MeetingMind") (Join-Path $SmokeStageDir "MeetingMind")
            $SmokeTargetExe = Join-Path $SmokeStageDir "MeetingMind\MeetingMind.exe"
        }
        $UsedStage = $true
    }

    $SmokeArguments = @(
        "--smoke-test",
        "--port", "0",
        "--data-dir", ('"{0}"' -f $SmokeDataDir),
        "--smoke-out", ('"{0}"' -f $SmokeOut)
    )
    if ($Demo -and $OfflineASR -and $OfflineTranslation) {
        $SmokeArguments += "--smoke-demo"
    }
    $proc = Start-Process -WindowStyle Hidden -FilePath $SmokeTargetExe -ArgumentList $SmokeArguments -Wait -PassThru

    if ($UsedStage) {
        Remove-Item -Recurse -Force $SmokeStageDir -ErrorAction SilentlyContinue
    }

    if ($proc.ExitCode -ne 0) {
        if (Test-Path $SmokeOut) { Get-Content $SmokeOut -Raw | Write-Host -ForegroundColor Red }
        throw "EXE 自检失败 (exit $($proc.ExitCode))"
    }
    if (-not (Test-Path $SmokeOut)) {
        throw "EXE 自检未生成报告文件: $SmokeOut"
    }
    $report = Get-Content $SmokeOut -Raw | ConvertFrom-Json
    if (-not $report.ok) {
        Write-Host (Get-Content $SmokeOut -Raw) -ForegroundColor Red
        throw "EXE 自检报告未通过 (ok != true)"
    }
    $qtOk = if ($report.checks.qt_frontend.ok) { "OK" } else { "FAIL" }
    Write-Host "      自检通过: health=200, PyQt6 Fluent=$qtOk, meetings=$($report.checks.meetings.count)" -ForegroundColor Green
    Remove-Item -Recurse -Force $SmokeDataDir -ErrorAction SilentlyContinue
    Remove-Item -Force $SmokeOut -ErrorAction SilentlyContinue
} else {
    Write-Host "[4/4] 跳过 EXE 自检 (-SkipSmokeTest)" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host "------------------------------------------------------------" -ForegroundColor DarkCyan
Write-Host "  构建成功！" -ForegroundColor Green
Write-Host "  产物路径 : $ExePath" -ForegroundColor Cyan
Write-Host "  文件大小 : $SizeMB MB ($Mode)" -ForegroundColor Cyan
Write-Host "  直接启动 : & `"$ExePath`"" -ForegroundColor White
Write-Host "  便携模式 : & `"$ExePath`" --portable" -ForegroundColor DarkGray
Write-Host "  托盘模式 : & `"$ExePath`" --browser" -ForegroundColor DarkGray
Write-Host "------------------------------------------------------------" -ForegroundColor DarkCyan
Write-Host ""

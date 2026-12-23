# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for MeetingMind standalone Windows desktop application.

Supports both single-file (`MEETINGMIND_BUILD_MODE=onefile`, default -> dist/MeetingMind.exe)
and directory (`MEETINGMIND_BUILD_MODE=onedir` -> dist/MeetingMind/MeetingMind.exe) builds.
"""

import os
import tempfile
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

PROJECT_ROOT = Path(SPECPATH).resolve()
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
ASSETS_DIR = PROJECT_ROOT / "assets"
UPLOADS_DIR = BACKEND_DIR / "uploads"

BUILD_MODE = os.environ.get("MEETINGMIND_BUILD_MODE", "onefile").strip().lower()
if BUILD_MODE not in {"onefile", "onedir", "both"}:
    BUILD_MODE = "onefile"

# Data files bundled into sys._MEIPASS
datas = []
if os.environ.get("MEETINGMIND_BUILD_DEMO") == "1":
    marker_path = Path(tempfile.gettempdir()) / "MeetingMind-Sandbox.marker"
    marker_path.write_text("sandbox\n", encoding="utf-8")
    datas.append((str(marker_path), "."))
if (FRONTEND_DIST_DIR / "index.html").is_file():
    datas.append((str(FRONTEND_DIST_DIR), "frontend_dist"))

# Bundle pre-synthesized demo WAV recordings (exclude user uploads!)
if UPLOADS_DIR.is_dir():
    for wav_file in sorted(UPLOADS_DIR.glob("demo_*.wav")):
        datas.append((str(wav_file), "demo_wavs"))

# Bundle app icons
for icon_name in ("app_icon.ico", "app_icon.png"):
    icon_file = ASSETS_DIR / icon_name
    if icon_file.is_file():
        datas.append((str(icon_file), "assets"))

binaries = []
hiddenimports = [
    # Backend application packages & routers
    "app",
    "app.main",
    "app.core",
    "app.core.config",
    "app.core.database",
    "app.models",
    "app.models.entities",
    "app.schemas.api_schemas",
    "app.routers",
    "app.routers.admin",
    "app.routers.admin.serializers",
    "app.routers.admin.system_routes",
    "app.routers.admin.resource_routes",
    "app.routers.admin.meeting_routes",
    "app.routers.transcription",
    "app.routers.knowledge",
    "app.routers.agent",
    "app.services",
    "app.services.asr_service",
    "app.services.audio_io",
    "app.services.offline_translation",
    "app.services.offline_lexicon",
    "app.services.offline_extractors",
    "app.services.simulation_scripts",
    "app.services.transcription_service",
    "app.services.glossary_miner",
    "app.services.rag_service",
    "app.services.agent",
    "app.services.agent.sql_sandbox",
    "app.services.agent.tool_registry",
    "app.services.agent.report_export",
    "app.services.agent.minutes_versions",
    "app.services.agent_service",
    "app.services.llm_service",
    "app.services.minutes_content",
    "app.prompts",
    "app.prompts.templates",
    "app.seed",
    "app.seed.audio_assets",
    "app.seed.reference_catalog",
    "app.seed.sample_meetings",
    "app.seed.seed_data",
    # Uvicorn dynamic plugins
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.protocols.websockets.websockets_sansio_impl",
    "uvicorn.protocols.websockets.wsproto_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # WebSockets / FastAPI / SQLAlchemy / HTTPX / Multipart
    "websockets",
    "websockets.sync",
    "websockets.sync.client",
    "websockets.legacy",
    "websockets.legacy.server",
    "websockets.asyncio",
    "websockets.asyncio.server",
    "websockets.server",
    "sqlalchemy.dialects.sqlite",
    "sqlalchemy.dialects.mysql",
    "sqlalchemy.dialects.mysql.pymysql",
    "sqlalchemy.sql.default_comparator",
    # Runtime-loaded MySQL driver / document parsers / neural TTS used by API routes
    "pymysql",
    "cryptography",
    "openpyxl",
    "et_xmlfile",
    "pptx",
    "edge_tts",
    "multipart",
    "python_multipart",
    "anyio._backends._asyncio",
    "httpx",
    "httpcore",
    "certifi",
    "markdown_it",
    "pypdf",
    "docx",
    # Native PyQt6 + Windows 11 Fluent Desktop Frontend
    "qt_frontend",
    "qt_frontend.theme",
    "qt_frontend.api_client",
    "qt_frontend.audio_helper",
    "qt_frontend.ui_utils",
    "qt_frontend.main_window",
    "qt_frontend.meeting_flow",
    "qt_frontend.minutes_editor",
    "qt_frontend.demo_check",
    "qt_frontend.widgets",
    "qt_frontend.widgets.charts",
    "qt_frontend.widgets.floating_caption",
    "qt_frontend.dialogs",
    "qt_frontend.dialogs.help_guide",
    "qt_frontend.dialogs.demo_guide",
    "qt_frontend.dialogs.workbench_dialogs",
    "qt_frontend.dialogs.admin_dialogs",
    "qt_frontend.dialogs.knowledge_dialogs",
    "qt_frontend.dialogs.meeting_dialog",
    "qt_frontend.dialogs.voice_qa_dialog",
    "qt_frontend.dialogs.email_draft_dialog",
    "qt_frontend.dialogs.command_palette",
    "qt_frontend.views",
    "qt_frontend.views.meetings_view",
    "qt_frontend.views.workbench_view",
    "qt_frontend.views.agent_view",
    "qt_frontend.views.knowledge_view",
    "qt_frontend.views.insights_view",
    "qt_frontend.views.admin_view",
    "qt_frontend.views.settings_view",
    "PyQt6",
    "PyQt6.sip",
    "PyQt6.QtCore",
    "PyQt6.QtGui",
    "PyQt6.QtWidgets",
    "PyQt6.QtSvg",
    "PyQt6.QtSvgWidgets",
    "PyQt6.QtNetwork",
    "qfluentwidgets",
    "qframelesswindow",
    "darkdetect",
    # Optional browser-tray fallback helpers
    "pystray",
    "pystray._win32",
    "PIL",
    "PIL.Image",
    "PIL.ImageDraw",
    "PIL.IcoImagePlugin",
    "PIL.PngImagePlugin",
    "win32api",
    "win32con",
    "win32gui",
    "pywintypes",
]

# Collect Fluent QSS/icon resources & frameless window modules
datas += collect_data_files("qfluentwidgets")
hiddenimports += collect_submodules("qfluentwidgets")
hiddenimports += collect_submodules("qframelesswindow", filter=lambda name: "webengine" not in name)

# Deduplicate hiddenimports while preserving order
hiddenimports = list(dict.fromkeys(hiddenimports))

excludes = [
    "tkinter",
    "_tkinter",
    "matplotlib",
    "scipy",
    "pandas",
    "PySide6",
    "PyQt5",
    "shiboken6",
    "wx",
    "torch",
    "tensorflow",
    "IPython",
    "jupyter",
    "notebook",
    "pytest",
    "mypy",
    "pylint",
    "black",
    "ruff",
    "sphinx",
    # Unused legacy WebView / .NET bridge & heavy Qt6 modules (zero bloat)
    "webview",
    "pythonnet",
    "clr_loader",
    "clr",
    "PyQt6.QtWebEngineCore",
    "PyQt6.QtWebEngineWidgets",
    "PyQt6.QtWebEngineQuick",
    "PyQt6.QtWebChannel",
    "PyQt6.QtQuick",
    "PyQt6.QtQuickWidgets",
    "PyQt6.QtQml",
    "PyQt6.Qt3DCore",
    "PyQt6.Qt3DRender",
    "PyQt6.QtPdf",
    "PyQt6.QtPdfWidgets",
    "PyQt6.QtBluetooth",
    "PyQt6.QtNfc",
    "PyQt6.QtPositioning",
    "PyQt6.QtSensors",
    "PyQt6.QtSerialPort",
    "PyQt6.QtMultimediaWidgets",
    "PyQt6.QtSql",
    "PyQt6.QtDesigner",
    "PyQt6.QtHelp",
    "PyQt6.QtTest",
    "PyQt6.QtOpenGL",
    "PyQt6.QtOpenGLWidgets",
    "PyQt6.QtDBus",
    "PyQt6.QtWebSockets",
]

model_dir = os.environ.get("MEETINGMIND_BUILD_MODEL_DIR", "").strip()
translation_dir = os.environ.get("MEETINGMIND_BUILD_TRANSLATION_DIR", "").strip()
if translation_dir:
    for direction in ("zh-en", "en-zh"):
        for name in ("config.json", "model.bin", "shared_vocabulary.json", "source.spm", "target.spm",
                     "LICENSE", "NOTICE.txt", "README.md", "SHA256SUMS"):
            datas.append((str(Path(translation_dir) / direction / name), f"translation/{direction}"))
    hiddenimports += ["sentencepiece", "sentencepiece._sentencepiece"]
    datas += copy_metadata("sentencepiece")
else:
    excludes += ["sentencepiece"]

if model_dir or translation_dir:
    binaries += collect_dynamic_libs("ctranslate2")
    datas += copy_metadata("ctranslate2")
    datas += copy_metadata("numpy")
else:
    excludes += ["numpy", "ctranslate2"]

if model_dir:
    # Bundle only the four verified model artifacts, never a whole local cache.
    for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        datas.append((str(Path(model_dir) / name), "whisper_model"))
    datas.append((str(PROJECT_ROOT / "docs" / "Whisper-LICENSE.txt"), "whisper_model"))
    datas += collect_data_files("faster_whisper", includes=["assets/*.onnx"])
    datas += collect_data_files("opencc")
    for name in ("faster-whisper", "onnxruntime", "opencc-python-reimplemented",
                 "huggingface-hub", "tokenizers", "av"):
        datas += copy_metadata(name)
    hiddenimports += [
        "faster_whisper", "av", "onnxruntime", "opencc", "ctranslate2.models",
        "huggingface_hub._snapshot_download", "huggingface_hub.file_download",
    ]
else:
    excludes += ["faster_whisper", "onnxruntime", "opencc", "av"]

icon_path = str(ASSETS_DIR / "app_icon.ico") if (ASSETS_DIR / "app_icon.ico").is_file() else None

a = Analysis(
    [str(PROJECT_ROOT / "desktop_app.py")],
    pathex=[str(PROJECT_ROOT), str(BACKEND_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

if BUILD_MODE in {"onefile", "both"}:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name="MeetingMind",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=icon_path,
    )
if BUILD_MODE in {"onedir", "both"}:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="MeetingMind",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        icon=icon_path,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="MeetingMind",
    )

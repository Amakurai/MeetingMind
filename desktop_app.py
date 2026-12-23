"""MeetingMind Unified Single-Process Desktop Application Entrypoint.

Embeds the FastAPI + SQLite/MySQL backend inside a single native Windows 11 desktop process
powered by PyQt6 + Fluent Design (`qt_frontend/`).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import re
import socket
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

APP_WINDOW_TITLE = "MeetingMind — 智能会议纪要与同传工作台"
SINGLE_INSTANCE_MUTEX_GLOBAL = "Global\\MeetingMindDesktopSingleInstanceMutex"
SINGLE_INSTANCE_MUTEX_LOCAL = "Local\\MeetingMindDesktopSingleInstanceMutex"
DEFAULT_PREFERRED_PORT = 18080


class _NullStream:
    """Safe no-op stream for PyInstaller --windowed mode where stdout/stderr is None."""

    encoding = "utf-8"
    errors = "replace"

    def write(self, data: str) -> int:
        return len(data) if data else 0

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True


def _ensure_std_streams() -> None:
    """Prevent uvicorn/logging crashes when running without an attached console."""
    if sys.stdout is None:
        sys.stdout = _NullStream()  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _NullStream()  # type: ignore[assignment]


_ensure_std_streams()


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_project_root() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_bundle_dir() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent)).resolve()
    return Path(__file__).resolve().parent


def get_asset_path(filename: str) -> Path | None:
    candidates = [
        get_bundle_dir() / "assets" / filename,
        get_project_root() / "assets" / filename,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _show_native_message(title: str, message: str, icon_flag: int = 0x40) -> None:
    """Show a native Windows MessageBox (0x40=info, 0x30=warning, 0x10=error)."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, str(message), str(title), int(icon_flag))
    except Exception:
        pass


_NON_APP_PROCESS_NAMES = frozenset(
    {
        "msedge.exe",
        "chrome.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "iexplore.exe",
        "explorer.exe",
        "code.exe",
        "devenv.exe",
        "windowsterminal.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
    }
)


def _get_process_image_path(pid: int) -> str:
    """Resolve the full executable path for a Windows PID without requiring admin privileges."""
    if sys.platform != "win32" or pid <= 0:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return str(buf.value)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""
    return ""


def _is_meetingmind_window(title: str, exe_path: str) -> bool:
    """Strictly verify a top-level window belongs to MeetingMind (never browsers/IDE/Explorer)."""
    clean_title = (title or "").strip()
    if not (clean_title == APP_WINDOW_TITLE or clean_title.startswith("MeetingMind —")):
        return False
    if exe_path:
        exe_name = Path(exe_path).name.lower()
        if exe_name in _NON_APP_PROCESS_NAMES:
            return False
    return True


def _focus_existing_window() -> tuple[bool, str]:
    """Find and bring an existing MeetingMind window to the foreground on Windows.

    Returns ``(focused, existing_exe_path)`` without ever touching browser/Explorer windows
    or shrinking maximized windows.
    """
    if sys.platform != "win32":
        return False, ""
    try:
        user32 = ctypes.windll.user32
        skip_pids = {os.getpid(), os.getppid()}
        found: list[tuple[int, str]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in skip_pids:
                return True
            exe_path = _get_process_image_path(int(pid.value))
            if _is_meetingmind_window(title, exe_path):
                found.append((int(hwnd), exe_path))
                return False
            return True

        user32.EnumWindows(_enum_cb, 0)

        if found:
            hwnd, existing_exe = found[0]
            sw_restore = 9
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, sw_restore)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            return True, existing_exe
    except Exception:
        return False, ""
    return False, ""


class SingleInstanceGuard:
    """Windows named mutex preventing accidental duplicate desktop instances."""

    ERROR_ALREADY_EXISTS = 183

    def __init__(self) -> None:
        self._handle: int | None = None

    def acquire(self) -> bool:
        if sys.platform != "win32":
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        for name in (SINGLE_INSTANCE_MUTEX_GLOBAL, SINGLE_INSTANCE_MUTEX_LOCAL):
            kernel32.SetLastError(0)
            handle = kernel32.CreateMutexW(None, False, name)
            last_err = kernel32.GetLastError()
            if handle:
                self._handle = int(handle)
                if last_err == self.ERROR_ALREADY_EXISTS:
                    self.release()
                    return False
                return True
        return True

    def release(self) -> None:
        if self._handle and sys.platform == "win32":
            try:
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception:
                pass
            self._handle = None


def _is_port_available(host: str, port: int) -> bool:
    if port <= 0 or port > 65535:
        return False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def _allocate_ephemeral_port(host: str = "127.0.0.1") -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def choose_bind_port(preferred_port: int | None) -> int:
    host = "127.0.0.1"
    if preferred_port is not None:
        if preferred_port == 0:
            return _allocate_ephemeral_port(host)
        if _is_port_available(host, preferred_port):
            return preferred_port
        return _allocate_ephemeral_port(host)
    if _is_port_available(host, DEFAULT_PREFERRED_PORT):
        return DEFAULT_PREFERRED_PORT
    return _allocate_ephemeral_port(host)


def _configure_logging(logs_dir: Path, debug: bool = False) -> tuple[logging.Logger, dict[str, Any]]:
    logs_dir.mkdir(parents=True, exist_ok=True)
    level_name = "DEBUG" if debug else "INFO"
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    def _open_handler(path: Path) -> RotatingFileHandler:
        handler = RotatingFileHandler(
            path,
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(formatter)
        return handler

    # A just-closed instance can still own desktop.log for a few milliseconds
    # while Windows tears down its final log handler. Prefer the standard file,
    # then move to a unique file instead of failing the whole application start.
    log_file = logs_dir / "desktop.log"
    try:
        file_handler = _open_handler(log_file)
    except PermissionError:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_file = logs_dir / f"desktop-fallback-{stamp}-{os.getpid()}.log"
        try:
            file_handler = _open_handler(log_file)
        except PermissionError:
            import tempfile

            fallback_dir = Path(tempfile.gettempdir()) / "MeetingMind" / "logs"
            fallback_dir.mkdir(parents=True, exist_ok=True)
            log_file = fallback_dir / f"desktop-fallback-{stamp}-{os.getpid()}.log"
            file_handler = _open_handler(log_file)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if debug else logging.INFO)
    # Avoid duplicating handlers if re-invoked in tests
    existing_handler = next((
        h for h in root_logger.handlers
        if getattr(h, "baseFilename", None)
        and Path(h.baseFilename).resolve() == log_file.resolve()
    ), None)
    if existing_handler is not None:
        file_handler.close()
    else:
        root_logger.addHandler(file_handler)

    desktop_logger = logging.getLogger("meetingmind.desktop")
    desktop_logger.setLevel(logging.DEBUG if debug else logging.INFO)

    uvicorn_log_config: dict[str, Any] = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "filename": str(log_file),
                "maxBytes": 5 * 1024 * 1024,
                "backupCount": 3,
                "encoding": "utf-8",
                "formatter": "default",
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["file"], "level": level_name, "propagate": False},
            "uvicorn.error": {"handlers": ["file"], "level": level_name, "propagate": False},
            "uvicorn.access": {"handlers": ["file"], "level": "WARNING", "propagate": False},
        },
    }
    return desktop_logger, uvicorn_log_config


def _is_low_integrity_process() -> bool:
    """Return True when the current Windows process runs below Medium Mandatory Integrity."""
    if sys.platform != "win32":
        return False
    try:
        from ctypes import wintypes

        advapi32 = ctypes.windll.advapi32
        kernel32 = ctypes.windll.kernel32
        TOKEN_QUERY = 0x0008
        TOKEN_INTEGRITY_LEVEL = 25
        SECURITY_MANDATORY_MEDIUM_RID = 0x2000

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            needed = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                return False
            buf = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, buf, needed.value, ctypes.byref(needed)):
                return False

            class _SID_AND_ATTRIBUTES(ctypes.Structure):
                _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

            class _TOKEN_MANDATORY_LABEL(ctypes.Structure):
                _fields_ = [("Label", _SID_AND_ATTRIBUTES)]

            label = ctypes.cast(buf, ctypes.POINTER(_TOKEN_MANDATORY_LABEL)).contents
            advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
            advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
            advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
            advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

            count_ptr = advapi32.GetSidSubAuthorityCount(label.Label.Sid)
            if not count_ptr or count_ptr.contents.value == 0:
                return False
            rid_ptr = advapi32.GetSidSubAuthority(label.Label.Sid, count_ptr.contents.value - 1)
            if not rid_ptr:
                return False
            return int(rid_ptr.contents.value) < SECURITY_MANDATORY_MEDIUM_RID
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False


def _ensure_storage_writable(data_dir: Path, db_path: Path) -> None:
    """Verify the target data directory and existing SQLite DB are writable before starting uvicorn."""
    probe = data_dir / f".meetingmind_write_probe_{os.getpid()}.tmp"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with probe.open("wb") as handle:
            handle.write(b"ok")
        probe.unlink(missing_ok=True)
        if db_path.exists():
            with db_path.open("r+b"):
                pass
    except OSError as exc:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        if _is_low_integrity_process():
            exe_hint = str(Path(sys.executable).resolve()) if is_frozen() else str(Path(__file__).resolve())
            raise PermissionError(
                f"当前程序以 Windows 低完整性级别（Low Mandatory Level）运行，无法写入本地数据目录：{data_dir}。\n"
                f"请重新运行 build_exe.ps1，或在普通 PowerShell 中执行：\n"
                f'icacls "{exe_hint}" /setintegritylevel Medium'
            ) from exc
        raise PermissionError(f"无法写入本地数据目录或数据库文件（{db_path}）：{exc}") from exc


class _StartupErrorBuffer(logging.Handler):
    """Capture the most relevant ERROR record emitted while uvicorn boots."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.last_error: str | None = None

    def emit(self, record: logging.LogRecord) -> None:
        text = self.format(record) if self.formatter else record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            exc_type = type(record.exc_info[1]).__name__
            exc_msg = str(record.exc_info[1]).strip().splitlines()[0] if str(record.exc_info[1]).strip() else ""
            self.last_error = f"{exc_type}: {exc_msg}" if exc_msg else exc_type
            return
        lines = [line.strip() for line in str(text).splitlines() if line.strip()]
        if not lines:
            return
        for line in reversed(lines):
            if "Error:" in line or "Exception:" in line:
                self.last_error = line
                return
        if not self.last_error:
            self.last_error = lines[-1]


def _wait_for_server_health(
    port: int,
    server_thread: threading.Thread,
    timeout_sec: float = 20.0,
    startup_error_getter: Callable[[], str | None] | None = None,
) -> dict[str, Any]:
    import httpx

    health_url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.monotonic() + timeout_sec
    last_error = ""
    with httpx.Client(timeout=1.5, trust_env=False) as client:
        while time.monotonic() < deadline:
            if not server_thread.is_alive():
                startup_err = startup_error_getter() if startup_error_getter is not None else None
                detail = startup_err or last_error or "无"
                raise RuntimeError(f"内置服务线程异常退出（最后错误: {detail}）")
            try:
                resp = client.get(health_url)
                if resp.status_code == 200:
                    return resp.json()
                last_error = f"HTTP {resp.status_code}"
            except Exception as exc:
                last_error = str(exc)
            time.sleep(0.15)
    raise TimeoutError(f"等待本地服务启动超时（{timeout_sec:.0f}s，最后错误: {last_error}）")


def _check_offline_workflow(client: Any, base: str, audio: Path, language: str) -> dict[str, Any]:
    """Exercise the installed runtime using a real clip in a disposable workspace."""
    meeting = client.post(f"{base}/api/meetings", json={
        "title": "Offline recognition smoke test", "language": language,
    }).raise_for_status().json()
    url = f"{base}/api/meetings/{meeting['id']}"
    with audio.open("rb") as handle:
        upload = client.post(
            f"{url}/transcripts/upload-audio", files={"file": (audio.name, handle)}, timeout=300,
        ).raise_for_status().json()
    if upload["status"] != "transcribed" or upload["engine"] != "faster_whisper":
        raise RuntimeError(upload["message"])
    transcript = client.get(f"{url}/transcripts").raise_for_status().json()
    if not transcript or transcript != upload["segments"]:
        raise RuntimeError("Offline transcript did not persist")
    agent = f"{base}/api/agent/meetings/{meeting['id']}"
    doc = client.post(f"{agent}/generate-minutes", json={}, timeout=60).raise_for_status().json()["minutes"]
    saved = client.get(f"{agent}/minutes").raise_for_status().json()
    if not saved["markdown_content"] or doc["markdown_content"] != saved["markdown_content"]:
        raise RuntimeError("Minutes did not persist")
    result = {
        "engine": upload["engine"], "language": language, "segments": len(transcript),
        "audio_seconds": upload["audio_duration_sec"], "minutes_version": saved["current_version"],
    }
    from app.services.offline_translation import model_path
    target = "en" if language.lower().startswith("zh") else "zh"
    if model_path(language, target) is not None:
        translation = client.post(f"{agent}/translate", json={
            "source_language": language, "target_language": target,
        }, timeout=300).raise_for_status().json()
        rows = client.get(f"{url}/transcripts").raise_for_status().json()
        translated = client.get(f"{agent}/minutes").raise_for_status().json()["translated_markdown"]
        if (len(rows) != len(transcript) or not translated or translated != translation["translated_markdown"]
                or "[词表参考]" in translated or any(
                    not row["translated_text"] or "[词表参考]" in row["translated_text"] for row in rows
                )):
            raise RuntimeError("Bundled translation did not persist or used glossary fallback")
        result["translation"] = f"{language}-{target}"
        result["translated_segments"] = len(rows)
    for fmt in ("md", "html"):
        export = client.get(f"{agent}/minutes/export", params={"format": fmt}).raise_for_status()
        if not export.content or "MeetingMind" not in export.text:
            raise RuntimeError(f"Missing {fmt} export")
    result["exports"] = ["md", "html"]
    return result


def _run_smoke_test(
    port: int, smoke_out: str | None, logger: logging.Logger,
    audio: Path | None = None, language: str = "zh",
    *, check_demo: bool = False,
) -> int:
    import httpx

    base = f"http://127.0.0.1:{port}"
    summary: dict[str, Any] = {"ok": False, "port": port, "checks": {}}
    try:
        with httpx.Client(timeout=10.0, trust_env=False) as client:
            # 1. /api/health
            r_health = client.get(f"{base}/api/health")
            health_json = r_health.json()
            summary["checks"]["health"] = {
                "status": r_health.status_code,
                "app_version": health_json.get("app_version") or health_json.get("version"),
                "desktop_mode": health_json.get("desktop_mode"),
                "data_dir": health_json.get("data_dir"),
                "loaded_routers": health_json.get("loaded_routers"),
            }
            assert r_health.status_code == 200 and health_json.get("status") == "ok"

            # 2. Native PyQt6 Fluent Frontend & BackendClient verification
            from qt_frontend.api_client import BackendClient
            import qt_frontend.main_window as _qt_mw  # noqa: F401

            qt_client = BackendClient(base)
            try:
                qt_health = qt_client.health()
                qt_meetings = qt_client.list_meetings()
            finally:
                qt_client.close()
            summary["checks"]["qt_frontend"] = {
                "ok": qt_health.get("status") == "ok" and len(qt_meetings) >= 1,
                "meetings_loaded": len(qt_meetings),
            }
            assert summary["checks"]["qt_frontend"]["ok"], "PyQt6 BackendClient check failed"

            # 3. Root JSON service metadata
            r_root = client.get(f"{base}/")
            root_json = r_root.json()
            summary["checks"]["root"] = {
                "status": r_root.status_code,
                "version": root_json.get("version"),
            }
            assert r_root.status_code == 200 and root_json.get("version") == summary["checks"]["health"]["app_version"]

            # 4. /api/meetings
            r_meetings = client.get(f"{base}/api/meetings")
            meetings_data = r_meetings.json()
            items = meetings_data if isinstance(meetings_data, list) else meetings_data.get("items", [])
            summary["checks"]["meetings"] = {
                "status": r_meetings.status_code,
                "count": len(items),
            }
            assert r_meetings.status_code == 200 and len(items) >= 1

            # 5. Unmatched /api/* returns JSON 404
            r_missing_api = client.get(f"{base}/api/nonexistent-smoke-check")
            summary["checks"]["api_404"] = {
                "status": r_missing_api.status_code,
                "is_json": "application/json" in r_missing_api.headers.get("content-type", "").lower(),
            }
            assert r_missing_api.status_code == 404 and summary["checks"]["api_404"]["is_json"]
            if audio is not None:
                summary["checks"]["offline"] = _check_offline_workflow(client, base, audio, language)
            if check_demo:
                from qt_frontend.demo_check import check_demo as run_demo_check
                summary["checks"]["demo"] = run_demo_check(base)

        summary["ok"] = True
        exit_code = 0
    except Exception as exc:
        logger.exception("Smoke test failed")
        summary["error"] = str(exc)
        exit_code = 1

    output_json = json.dumps(summary, ensure_ascii=False, indent=2)
    logger.info("Smoke test result: %s", output_json)
    if smoke_out:
        try:
            out_path = Path(smoke_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(output_json, encoding="utf-8")
        except OSError:
            pass
    try:
        print(output_json)
    except Exception:
        pass
    return exit_code


def _run_pyqt_mode(backend_url: str, logger: logging.Logger) -> None:
    """Primary desktop shell: Native Windows 11 PyQt6 + Fluent Design application."""
    from qt_frontend.main_window import launch_pyqt_app

    logger.info("Starting MeetingMind Native PyQt6 Fluent UI (backend=%s)", backend_url)
    exit_code = launch_pyqt_app(backend_url)
    logger.info("PyQt6 Fluent UI exited with code %s", exit_code)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MeetingMind 独立桌面应用启动器")
    parser.add_argument(
        "--demo", action="store_true",
        help="使用隔离的沙箱数据目录与本地默认配置启动（首次自动载入示例数据）",
    )
    parser.add_argument(
        "--portable",
        action="store_true",
        help="便携模式：将数据目录存放在程序同级 MeetingMindData 目录下",
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        default=None,
        help="自定义本地数据目录路径（覆盖默认 %%LOCALAPPDATA%%\\MeetingMind）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="首选本地回环端口（默认优先 18080，若占用自动分配空闲端口；0 表示自动分配）",
    )
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="无窗口自检模式：启动内置服务并验证核心接口与 PyQt6 桌面客户端后退出",
    )
    parser.add_argument(
        "--smoke-out",
        type=str,
        default=None,
        help="配合 --smoke-test 将 JSON 自检报告写入指定文件",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="启用调试日志输出",
    )
    parser.add_argument("--smoke-audio", type=Path, help="在全新的自检目录中验证本地语音识别和纪要生成")
    parser.add_argument("--smoke-demo", action="store_true", help="在空目录中运行隐藏原生窗口端到端自检")
    parser.add_argument("--smoke-language", default="zh", help="自检音频语种，默认 zh")
    args = parser.parse_args(argv)
    if args.smoke_audio is not None and not (args.smoke_test and args.data_dir):
        parser.error("--smoke-audio requires --smoke-test and --data-dir")
    if args.smoke_demo:
        if not (args.smoke_test and args.data_dir):
            parser.error("--smoke-demo requires --smoke-test and --data-dir")
        target = Path(args.data_dir).expanduser()
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            parser.error("--smoke-demo requires a new or empty directory")
        args.demo = True
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # 1. Single-instance check (bypassed during automated smoke tests)
    instance_guard = SingleInstanceGuard()
    if not args.smoke_test:
        if not instance_guard.acquire():
            focused, existing_exe = _focus_existing_window()
            same_binary = False
            if focused and is_frozen() and existing_exe:
                try:
                    same_binary = Path(existing_exe).resolve() == Path(sys.executable).resolve()
                except Exception:
                    same_binary = False
            if not focused:
                _show_native_message(
                    "MeetingMind",
                    "检测到已有 MeetingMind 正在后台运行，请先关闭旧窗口或检查任务栏/系统托盘后再重试。",
                    icon_flag=0x40,
                )
            elif is_frozen() and existing_exe and not same_binary:
                _show_native_message(
                    "MeetingMind 已在运行",
                    "检测到另一版本或路径的 MeetingMind 正在运行，已为您切换至原窗口。\n\n"
                    "如需启动新下载的版本，请先关闭当前 MeetingMind 窗口后再打开。",
                    icon_flag=0x40,
                )
            return 0

    server = None
    server_thread: threading.Thread | None = None
    db_module: Any = None
    logger: logging.Logger | None = None

    try:
        # 2. Configure environment & sys.path BEFORE importing backend modules
        if not is_frozen():
            backend_dir = get_project_root() / "backend"
            if str(backend_dir) not in sys.path:
                sys.path.insert(0, str(backend_dir))

        demo = args.demo or (is_frozen() and (get_bundle_dir() / "MeetingMind-Sandbox.marker").is_file())
        if demo:
            # Sandbox mode must never connect to the user's normal database
            # or inherit a cloud provider from the launching terminal.
            os.environ["MEETINGMIND_DEMO"] = "1"
            for name in ("DATABASE_URL", "LLM_API_KEY", "OPENAI_API_KEY", "ASR_API_KEY", "EMBEDDING_API_KEY",
                         "MEETINGMIND_SKIP_SEED", "ASR_MODEL", "ASR_BASE_URL", "LLM_BASE_URL",
                         "OPENAI_BASE_URL", "EMBEDDING_BASE_URL"):
                os.environ.pop(name, None)
            os.environ["ASR_MODE"] = "local"
            os.environ["HF_HUB_OFFLINE"] = "1"
            if is_frozen():
                os.environ.pop("MEETINGMIND_OFFLINE_MODEL_DIR", None)
                os.environ.pop("MEETINGMIND_TRANSLATION_DIR", None)
            if not args.data_dir and not args.portable:
                local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
                args.data_dir = str(local / "MeetingMind" / "sandbox")

        if args.smoke_audio is not None:
            if not args.smoke_audio.is_file():
                raise ValueError("找不到自检音频")
            # Never alter a live database or use configured cloud services in this check.
            if (Path(args.data_dir).expanduser() / "data" / "meetingmind.db").exists():
                raise ValueError("语音自检需要全新的 --data-dir 目录")
            for name in ("DATABASE_URL", "LLM_API_KEY", "OPENAI_API_KEY", "EMBEDDING_API_KEY",
                         "ASR_API_KEY", "MEETINGMIND_SKIP_SEED"):
                os.environ.pop(name, None)
            os.environ["ASR_MODE"] = "local"
            os.environ["HF_HUB_OFFLINE"] = "1"

        if args.data_dir:
            os.environ["MEETINGMIND_DATA_DIR"] = str(Path(args.data_dir).expanduser().resolve())
        elif args.portable:
            portable_dir = get_project_root() / "MeetingMindData"
            os.environ["MEETINGMIND_DATA_DIR"] = str(portable_dir)

        port = choose_bind_port(args.port)
        os.environ["MEETINGMIND_DESKTOP_MODE"] = "1"
        os.environ["MEETINGMIND_HOST"] = "127.0.0.1"
        os.environ["MEETINGMIND_PORT"] = str(port)
        # Ensure local loopback traffic (API / WebSocket / QtMultimedia audio streams)
        # never gets routed through an external system HTTP proxy.
        existing_no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
        no_proxy_items = [x.strip() for x in existing_no_proxy.split(",") if x.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in no_proxy_items:
                no_proxy_items.append(host)
        merged_no_proxy = ",".join(no_proxy_items)
        os.environ["NO_PROXY"] = merged_no_proxy
        os.environ["no_proxy"] = merged_no_proxy

        # 3. Import backend config/database/app AFTER env vars are configured
        import uvicorn
        from app.core import config as app_config
        from app.core import database as app_database
        from app.main import create_app

        db_module = app_database
        data_dir = Path(app_config.DATA_DIR)
        logs_dir = Path(getattr(app_config, "LOGS_DIR", data_dir / "logs"))
        db_path = Path(app_config.DATABASE_PATH)

        logger, uvicorn_log_config = _configure_logging(logs_dir, debug=args.debug)
        logger.info(
            "Starting MeetingMind Desktop v%s (frozen=%s, port=%d, data_dir=%s)",
            app_config.settings.app_version,
            is_frozen(),
            port,
            data_dir,
        )
        _ensure_storage_writable(data_dir, db_path)

        # Update settings port/host in case settings was instantiated before port allocation
        app_config.settings.backend_host = "127.0.0.1"
        app_config.settings.backend_port = port

        # 4. Build FastAPI app and run uvicorn on managed thread
        fastapi_app = create_app()

        uv_config = uvicorn.Config(
            fastapi_app,
            host="127.0.0.1",
            port=port,
            log_config=uvicorn_log_config,
            access_log=False,
            ws="auto",
            lifespan="on",
        )
        server = uvicorn.Server(uv_config)
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        startup_err_buf = _StartupErrorBuffer()
        uvicorn_err_logger = logging.getLogger("uvicorn.error")
        uvicorn_err_logger.addHandler(startup_err_buf)
        server_run_error: list[str] = []

        def _run_embedded_server() -> None:
            try:
                server.run()
            except Exception as run_exc:
                server_run_error.append(f"{type(run_exc).__name__}: {run_exc}")
                logger.exception("Embedded uvicorn server thread crashed")

        server_thread = threading.Thread(
            target=_run_embedded_server,
            name="meetingmind-uvicorn",
            daemon=True,
        )
        server_thread.start()

        try:
            health = _wait_for_server_health(
                port,
                server_thread,
                timeout_sec=20.0,
                startup_error_getter=lambda: (
                    server_run_error[-1] if server_run_error else startup_err_buf.last_error
                ),
            )
        finally:
            uvicorn_err_logger.removeHandler(startup_err_buf)
        logger.info("Embedded backend healthy: %s", health)

        # 5. Smoke test mode (headless verification for CI / packaging QA)
        if args.smoke_test:
            return _run_smoke_test(
                port,
                args.smoke_out,
                logger,
                args.smoke_audio,
                args.smoke_language,
                check_demo=args.smoke_demo,
            )

        # 6. Launch Native PyQt6 Fluent UI
        backend_origin = f"http://127.0.0.1:{port}"
        _run_pyqt_mode(backend_origin, logger)
        return 0

    except Exception as exc:
        if logger is not None:
            logger.exception("Fatal error in MeetingMind Desktop")
        if args.smoke_test:
            err_json = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2)
            if args.smoke_out:
                try:
                    out_path = Path(args.smoke_out)
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    out_path.write_text(err_json, encoding="utf-8")
                except OSError:
                    pass
            try:
                print(err_json)
            except Exception:
                pass
        else:
            _show_native_message(
                "MeetingMind 启动失败",
                f"应用启动时发生异常：\n{exc}\n\n请查看本地日志目录中的 desktop*.log 获取详细信息。",
                icon_flag=0x10,
            )
        return 1

    finally:
        if server is not None:
            try:
                server.should_exit = True
            except Exception:
                pass
        if server_thread is not None and server_thread.is_alive():
            server_thread.join(timeout=5.0)
        if db_module is not None:
            try:
                if hasattr(db_module, "shutdown_database"):
                    db_module.shutdown_database()
                elif hasattr(db_module, "engine"):
                    db_module.engine.dispose()
            except Exception:
                if logger is not None:
                    logger.exception("Error during database shutdown")
        instance_guard.release()
        if logger is not None:
            logger.info("MeetingMind Desktop shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())

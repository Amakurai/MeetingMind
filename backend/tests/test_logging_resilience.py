"""Desktop logging must not block startup when a previous process still owns desktop.log."""

from __future__ import annotations

import logging
import sys
import tempfile
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import desktop_app


def test_logging_falls_back_to_unique_file_when_primary_log_is_locked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_handler = desktop_app.RotatingFileHandler
    primary = (tmp_path / "desktop.log").resolve()

    def factory(filename, *args, **kwargs):
        if Path(filename).resolve() == primary:
            raise PermissionError(13, "Permission denied", str(filename))
        return real_handler(filename, *args, **kwargs)

    monkeypatch.setattr(desktop_app, "RotatingFileHandler", factory)
    root = logging.getLogger()
    desktop_logger = logging.getLogger("meetingmind.desktop")
    handlers_before = list(root.handlers)
    root_level, desktop_level = root.level, desktop_logger.level
    try:
        logger, config = desktop_app._configure_logging(tmp_path)
        fallback = Path(config["handlers"]["file"]["filename"])
        assert fallback.parent == tmp_path
        assert fallback.name.startswith("desktop-fallback-")
        assert fallback != primary

        logger.info("fallback-logging-marker")
        assert "fallback-logging-marker" in fallback.read_text(encoding="utf-8")
    finally:
        for handler in list(root.handlers):
            if handler not in handlers_before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(root_level)
        desktop_logger.setLevel(desktop_level)


def test_logging_uses_temp_directory_when_log_folder_is_also_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_handler = desktop_app.RotatingFileHandler
    logs_dir = tmp_path / "logs"
    temp_root = tmp_path / "temp"

    def factory(filename, *args, **kwargs):
        if Path(filename).resolve().is_relative_to(logs_dir.resolve()):
            raise PermissionError(13, "Permission denied", str(filename))
        return real_handler(filename, *args, **kwargs)

    monkeypatch.setattr(desktop_app, "RotatingFileHandler", factory)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp_root))
    root = logging.getLogger()
    desktop_logger = logging.getLogger("meetingmind.desktop")
    handlers_before = list(root.handlers)
    root_level, desktop_level = root.level, desktop_logger.level
    try:
        logger, config = desktop_app._configure_logging(logs_dir)
        fallback = Path(config["handlers"]["file"]["filename"])
        assert fallback.parent == temp_root / "MeetingMind" / "logs"
        assert fallback.name.startswith("desktop-fallback-")
        logger.info("temp-logging-marker")
        assert "temp-logging-marker" in fallback.read_text(encoding="utf-8")
    finally:
        for handler in list(root.handlers):
            if handler not in handlers_before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(root_level)
        desktop_logger.setLevel(desktop_level)


def test_ensure_storage_writable_reports_low_integrity_clearly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    db_path = data_dir / "meetingmind.db"

    def deny_open(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "open", deny_open)
    monkeypatch.setattr(desktop_app, "_is_low_integrity_process", lambda: True)

    with pytest.raises(PermissionError) as exc_info:
        desktop_app._ensure_storage_writable(data_dir, db_path)

    message = str(exc_info.value)
    assert "Low Mandatory Level" in message
    assert "setintegritylevel Medium" in message


def test_wait_for_server_health_prefers_captured_startup_error() -> None:
    import threading

    dead_thread = threading.Thread(target=lambda: None)
    dead_thread.start()
    dead_thread.join()

    with pytest.raises(RuntimeError) as exc_info:
        desktop_app._wait_for_server_health(
            18080,
            dead_thread,
            timeout_sec=1.0,
            startup_error_getter=lambda: "OperationalError: unable to open database file",
        )

    assert "unable to open database file" in str(exc_info.value)

"""Convenient backend launcher supporting MEETINGMIND_PORT (default 18080) and frozen/windowed safety."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _ensure_stdio_streams() -> None:
    """Prevent crashes when running under PyInstaller windowed mode (console=False) where stdout/stderr is None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _safe_log_config(log_file: Path) -> dict[str, Any]:
    """Return a uvicorn log config that never calls `.isatty()` on None streams."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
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
        "root": {"level": "INFO", "handlers": ["file"]},
        "loggers": {
            "uvicorn": {"level": "INFO", "handlers": ["file"], "propagate": False},
            "uvicorn.error": {"level": "INFO", "handlers": ["file"], "propagate": False},
            "uvicorn.access": {"level": "INFO", "handlers": ["file"], "propagate": False},
        },
    }


def main() -> None:
    had_console = sys.stdout is not None and sys.stderr is not None
    _ensure_stdio_streams()

    import uvicorn

    from app.core.config import LOGS_DIR, is_frozen, settings
    from app.main import create_app

    parser = argparse.ArgumentParser(description="Start MeetingMind FastAPI backend server.")
    parser.add_argument(
        "--host",
        default=os.getenv("MEETINGMIND_HOST", settings.backend_host),
        help=f"Bind host (default: {settings.backend_host})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("MEETINGMIND_PORT", str(settings.backend_port))),
        help=f"Bind port (default: {settings.backend_port})",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        default=os.getenv("MEETINGMIND_RELOAD", "0").strip().lower() in {"1", "true", "yes"},
        help="Enable auto-reload for development (ignored in frozen builds)",
    )
    parser.add_argument(
        "--serve-frontend",
        action="store_true",
        default=settings.serve_frontend,
        help="Serve built frontend SPA static files from the same FastAPI server",
    )
    args = parser.parse_args()

    # Reflect active runtime config so /api/health reports accurate values.
    os.environ["MEETINGMIND_HOST"] = args.host
    os.environ["MEETINGMIND_PORT"] = str(args.port)
    settings.backend_host = args.host
    settings.backend_port = args.port
    settings.serve_frontend = bool(args.serve_frontend)

    use_reload = bool(args.reload) and not is_frozen()
    run_kwargs: dict[str, Any] = {
        "host": args.host,
        "port": args.port,
        "reload": use_reload,
    }
    if not had_console:
        run_kwargs["log_config"] = _safe_log_config(LOGS_DIR / "backend.log")

    if had_console:
        print(
            f"[MeetingMind v{settings.app_version}] Starting backend on "
            f"http://{args.host}:{args.port} (docs: /docs, serve_frontend: {settings.serve_frontend})"
        )

    if use_reload:
        uvicorn.run("app.main:app", **run_kwargs)
    else:
        app_instance = create_app(serve_frontend=settings.serve_frontend)
        uvicorn.run(app_instance, **run_kwargs)


if __name__ == "__main__":
    main()

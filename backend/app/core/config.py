"""Application configuration with frozen-EXE path safety, environment defaults, and SQLite dynamic overrides."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.engine import URL

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller / frozen executable bundle."""
    return bool(getattr(sys, "frozen", False))


def _resolve_backend_dir() -> Path:
    resolved = Path(__file__).resolve()
    if len(resolved.parents) > 2:
        return resolved.parents[2]
    return resolved.parent


BACKEND_DIR: Path = _resolve_backend_dir()
PROJECT_ROOT: Path = BACKEND_DIR.parent


def _load_dotenv_file(path: Path) -> None:
    """Load key=value pairs from a local .env file without overriding existing OS env vars."""
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


_load_dotenv_file(PROJECT_ROOT / ".env")
_load_dotenv_file(BACKEND_DIR / ".env")


def get_bundle_dir() -> Path:
    """Return read-only bundled resource root (`sys._MEIPASS` when frozen, else project root)."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return PROJECT_ROOT


def get_data_root() -> Path:
    """Return writable user data root for SQLite DB, uploads, and logs.

    Priority:
    1. `MEETINGMIND_DATA_DIR` environment variable if set.
    2. When frozen on Windows: `%LOCALAPPDATA%\\MeetingMind` (or `~/.meetingmind` on non-Windows).
    3. In development mode: `BACKEND_DIR` (`backend/`).
    """
    env_dir = os.getenv("MEETINGMIND_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    if is_frozen():
        local_app_data = os.getenv("LOCALAPPDATA", "").strip()
        if local_app_data:
            return (Path(local_app_data) / "MeetingMind").resolve()
        if os.name == "nt":
            return (Path.home() / "AppData" / "Local" / "MeetingMind").resolve()
        return (Path.home() / ".meetingmind").resolve()
    return BACKEND_DIR


def get_frontend_dist_dir() -> Path:
    """Return path to built React/Vite frontend static assets."""
    env_dist = os.getenv("MEETINGMIND_FRONTEND_DIST", "").strip()
    if env_dist:
        return Path(env_dist).expanduser().resolve()
    if is_frozen():
        return get_bundle_dir() / "frontend_dist"
    return PROJECT_ROOT / "frontend" / "dist"


def get_bundled_demo_wavs_dir() -> Path:
    """Return path to pre-bundled read-only demo WAV assets (when packaged or present in repo)."""
    if is_frozen():
        return get_bundle_dir() / "demo_wavs"
    return BACKEND_DIR / "uploads"


DATA_ROOT: Path = get_data_root()
DATA_DIR: Path = DATA_ROOT / "data"
UPLOADS_DIR: Path = DATA_ROOT / "uploads"
LOGS_DIR: Path = DATA_ROOT / "logs"
DATABASE_PATH: Path = DATA_DIR / "meetingmind.db"

SETTING_KEYS: tuple[str, ...] = (
    "llm_api_key",
    "llm_base_url",
    "llm_model",
    "embedding_provider",
    "embedding_api_key",
    "embedding_base_url",
    "embedding_model",
    "rerank_api_key",
    "rerank_base_url",
    "rerank_model",
    "asr_mode",
    "asr_app_id",
    "asr_api_key",
    "asr_base_url",
    "asr_model",
    "tts_voice",
    "smtp_host",
    "smtp_port",
    "smtp_username",
    "smtp_password",
    "smtp_from",
    "smtp_use_tls",
    "default_language",
    "default_target_language",
)


def utc_now() -> datetime:
    """Return timezone-naive UTC datetime without triggering Python 3.12+ deprecation warnings."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def desktop_time(value: datetime) -> datetime:
    """Convert a UTC database timestamp to the desktop's local calendar."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone()


def get_database_url(db_path: Path | None = None) -> URL | str:
    """Return MySQL 8.0 URL when DATABASE_URL/MYSQL_* is configured, else local SQLite URL."""
    if db_path is None:
        env_url = os.getenv("DATABASE_URL", "").strip()
        if env_url:
            if env_url.startswith("mysql://"):
                env_url = "mysql+pymysql://" + env_url[len("mysql://") :]
            return env_url
        mysql_host = os.getenv("MYSQL_HOST", "").strip()
        mysql_db = os.getenv("MYSQL_DATABASE", "").strip()
        mysql_user = os.getenv("MYSQL_USER", "").strip()
        if mysql_host or mysql_db or mysql_user:
            return URL.create(
                "mysql+pymysql",
                username=mysql_user or "root",
                password=os.getenv("MYSQL_PASSWORD", ""),
                host=mysql_host or "127.0.0.1",
                port=_env_int("MYSQL_PORT", 3306),
                database=mysql_db or "meetingmind",
                query={"charset": "utf8mb4"},
            )
    target = (db_path or DATABASE_PATH).resolve()
    return URL.create("sqlite", database=str(target))


def _default_database_url() -> URL | str:
    return get_database_url()


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _default_cors_origins() -> list[str]:
    env_origins = os.getenv("MEETINGMIND_CORS_ORIGINS", "").strip()
    if env_origins:
        return [o.strip() for o in env_origins.split(",") if o.strip()]
    return [
        "http://127.0.0.1:15173",
        "http://localhost:15173",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]


@dataclass
class Settings:
    """Static + env-initialized application settings."""

    app_name: str = "MeetingMind AI 会议纪要与同传系统"
    app_version: str = "2.4.2"
    environment: str = field(
        default_factory=lambda: os.getenv("MEETINGMIND_ENV")
        or ("desktop" if is_frozen() else "development")
    )
    desktop_mode: bool = field(
        default_factory=lambda: is_frozen() or _env_bool("MEETINGMIND_DESKTOP_MODE", False)
    )
    serve_frontend: bool = field(
        default_factory=lambda: is_frozen() or _env_bool("MEETINGMIND_SERVE_FRONTEND", False)
    )
    max_audio_upload_mb: int = field(
        default_factory=lambda: max(1, _env_int("MEETINGMIND_MAX_AUDIO_UPLOAD_MB", 200))
    )
    backend_host: str = field(default_factory=lambda: os.getenv("MEETINGMIND_HOST") or "127.0.0.1")
    backend_port: int = field(default_factory=lambda: _env_int("MEETINGMIND_PORT", 18080))
    frontend_port: int = field(default_factory=lambda: _env_int("MEETINGMIND_FRONTEND_PORT", 15173))
    database_url: URL | str = field(default_factory=_default_database_url)
    llm_api_key: str = field(
        default_factory=lambda: os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
    )
    llm_base_url: str = field(
        default_factory=lambda: os.getenv("LLM_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or "https://api.deepseek.com/v1"
    )
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL") or "deepseek-flash")
    embedding_provider: str = field(
        default_factory=lambda: (os.getenv("EMBEDDING_PROVIDER") or "auto").strip().lower()
    )
    embedding_api_key: str = field(
        default_factory=lambda: os.getenv("EMBEDDING_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or ""
    )
    embedding_base_url: str = field(default_factory=lambda: os.getenv("EMBEDDING_BASE_URL") or "")
    embedding_model: str = field(
        default_factory=lambda: os.getenv("EMBEDDING_MODEL") or "gemini-embedding-001"
    )
    rerank_api_key: str = field(default_factory=lambda: os.getenv("RERANK_API_KEY") or "")
    rerank_base_url: str = field(default_factory=lambda: os.getenv("RERANK_BASE_URL") or "")
    rerank_model: str = field(default_factory=lambda: os.getenv("RERANK_MODEL") or "BAAI/bge-reranker-v2-m3")
    asr_mode: str = field(default_factory=lambda: os.getenv("ASR_MODE") or "local")
    asr_app_id: str = field(default_factory=lambda: os.getenv("ASR_APP_ID") or "")
    asr_api_key: str = field(default_factory=lambda: os.getenv("ASR_API_KEY") or "")
    asr_base_url: str = field(
        default_factory=lambda: os.getenv("ASR_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    )
    asr_model: str = field(default_factory=lambda: os.getenv("ASR_MODEL") or "whisper-1")
    tts_voice: str = field(default_factory=lambda: os.getenv("TTS_VOICE") or "zh-CN-XiaoxiaoNeural")
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST") or "")
    smtp_port: str = field(default_factory=lambda: os.getenv("SMTP_PORT") or "465")
    smtp_username: str = field(default_factory=lambda: os.getenv("SMTP_USERNAME") or "")
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD") or "")
    smtp_from: str = field(default_factory=lambda: os.getenv("SMTP_FROM") or "")
    smtp_use_tls: str = field(default_factory=lambda: os.getenv("SMTP_USE_TLS") or "true")
    default_language: str = field(default_factory=lambda: os.getenv("DEFAULT_LANGUAGE") or "zh")
    default_target_language: str = field(
        default_factory=lambda: os.getenv("DEFAULT_TARGET_LANGUAGE") or "en"
    )
    cors_origins: list[str] = field(default_factory=_default_cors_origins)

    def to_runtime_dict(self) -> dict[str, str]:
        return {key: str(getattr(self, key, "") or "") for key in SETTING_KEYS}


settings = Settings()


def get_runtime_settings(db: Session | None = None) -> dict[str, str]:
    """Return effective settings combining environment defaults with SQLite `system_settings` overrides."""
    effective = settings.to_runtime_dict()
    if db is None:
        return effective

    from app.models.entities import SystemSetting

    rows = db.query(SystemSetting).all()
    for row in rows:
        if row.key in effective or row.key:
            effective[row.key] = row.value if row.value is not None else ""
    return effective


def get_setting(db: Session | None, key: str, default: str = "") -> str:
    """Get a single effective setting value."""
    runtime = get_runtime_settings(db)
    val = runtime.get(key)
    if val is None:
        return default
    return val


def set_setting(db: Session, key: str, value: str, commit: bool = True) -> Any:
    """Persist a single setting key-value pair in SQLite `system_settings`."""
    from app.models.entities import SystemSetting

    existing = db.get(SystemSetting, key)
    now = utc_now()
    if existing is None:
        existing = SystemSetting(key=key, value=str(value), updated_at=now)
        db.add(existing)
    else:
        existing.value = str(value)
        existing.updated_at = now
    if commit:
        db.commit()
        db.refresh(existing)
    return existing


def update_runtime_settings(db: Session, updates: dict[str, Any]) -> dict[str, str]:
    """Batch upsert settings into `system_settings` and return the latest effective configuration."""
    for key, value in updates.items():
        if value is None:
            continue
        set_setting(db, key, str(value), commit=False)
    db.commit()
    return get_runtime_settings(db)

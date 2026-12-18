"""Core configuration and database utilities."""

from app.core.config import (
    BACKEND_DIR,
    DATA_DIR,
    DATABASE_PATH,
    PROJECT_ROOT,
    SETTING_KEYS,
    UPLOADS_DIR,
    Settings,
    get_runtime_settings,
    get_setting,
    set_setting,
    settings,
    update_runtime_settings,
)
from app.core.database import Base, SessionLocal, engine, get_db, init_db

__all__ = [
    "BACKEND_DIR",
    "DATA_DIR",
    "DATABASE_PATH",
    "PROJECT_ROOT",
    "SETTING_KEYS",
    "UPLOADS_DIR",
    "Settings",
    "settings",
    "get_runtime_settings",
    "get_setting",
    "set_setting",
    "update_runtime_settings",
    "Base",
    "engine",
    "SessionLocal",
    "get_db",
    "init_db",
]

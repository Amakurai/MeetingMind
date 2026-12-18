"""SQLite + SQLAlchemy 2.0 synchronous database engine, WAL tuning, indexes, and clean shutdown."""

from __future__ import annotations

import logging
from collections.abc import Generator

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

import app.core.config as app_config
from app.core.config import settings

logger = logging.getLogger("meetingmind.database")

_PERFORMANCE_INDEX_SQL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS ix_meetings_status ON meetings (status)",
    "CREATE INDEX IF NOT EXISTS ix_meetings_scene_type ON meetings (scene_type)",
    "CREATE INDEX IF NOT EXISTS ix_meetings_created_at ON meetings (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_meetings_status_scene_created ON meetings (status, scene_type, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_action_items_status ON action_items (status)",
    "CREATE INDEX IF NOT EXISTS ix_action_items_priority ON action_items (priority)",
    "CREATE INDEX IF NOT EXISTS ix_action_items_status_priority ON action_items (status, priority)",
    "CREATE INDEX IF NOT EXISTS ix_transcript_segments_meeting_seq ON transcript_segments (meeting_id, seq_no)",
)


def ensure_data_dirs() -> None:
    """Ensure local data, upload, and log folders exist."""
    app_config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    app_config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    app_config.LOGS_DIR.mkdir(parents=True, exist_ok=True)


ensure_directories = ensure_data_dirs
ensure_data_dirs()


class Base(DeclarativeBase):
    """Declarative base for all ORM entities."""


def _is_sqlite_url(database_url: str | URL) -> bool:
    if isinstance(database_url, URL):
        return database_url.drivername.startswith("sqlite")
    return str(database_url).startswith("sqlite")


def _make_engine(database_url: str | URL) -> Engine:
    connect_args = {"check_same_thread": False, "timeout": 15} if _is_sqlite_url(database_url) else {}
    return create_engine(database_url, connect_args=connect_args, future=True)


engine: Engine = _make_engine(settings.database_url)


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    """Enable foreign keys, WAL mode, NORMAL sync, and busy timeout on SQLite connections."""
    module_name = type(dbapi_connection).__module__
    if "sqlite3" in module_name:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=10000")
        except Exception:
            pass
        finally:
            cursor.close()


SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
    class_=Session,
)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a synchronous SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _ensure_performance_indexes(target_engine: Engine) -> None:
    """Idempotently create performance indexes for both brand-new and upgraded existing SQLite DBs."""
    if not str(target_engine.dialect.name).lower().startswith("sqlite"):
        return
    try:
        with target_engine.begin() as conn:
            for ddl in _PERFORMANCE_INDEX_SQL:
                conn.execute(text(ddl))
    except Exception as exc:
        logger.warning("Skipping optional index check due to: %s", exc)


def init_db(bind_engine: Engine | None = None) -> None:
    """Create all ORM tables and ensure performance indexes exist."""
    ensure_data_dirs()
    # Import entities so SQLAlchemy metadata registers all 15 tables
    import app.models.entities  # noqa: F401

    target_engine = bind_engine or engine
    Base.metadata.create_all(bind=target_engine)
    _ensure_performance_indexes(target_engine)


def shutdown_database(bind_engine: Engine | None = None) -> None:
    """Flush SQLite WAL cleanly and dispose the SQLAlchemy connection pool before app exit."""
    target_engine = bind_engine or engine
    if target_engine is None:
        return
    try:
        if str(target_engine.dialect.name).lower().startswith("sqlite"):
            with target_engine.connect() as conn:
                conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    except Exception as exc:
        logger.debug("SQLite WAL checkpoint skipped during shutdown: %s", exc)
    finally:
        try:
            target_engine.dispose()
        except Exception as exc:
            logger.debug("Engine dispose warning during shutdown: %s", exc)

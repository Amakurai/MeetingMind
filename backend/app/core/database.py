"""SQLite + SQLAlchemy 2.0 synchronous database engine, WAL tuning, indexes, and clean shutdown."""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator

from sqlalchemy import Connection, Engine, create_engine, event, inspect, text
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


def _is_mysql_url(database_url: str | URL) -> bool:
    if isinstance(database_url, URL):
        return database_url.drivername.startswith("mysql")
    return str(database_url).startswith("mysql")


def _ensure_mysql_database_exists(database_url: str | URL) -> None:
    """Create the target MySQL schema automatically if it does not yet exist."""
    if not _is_mysql_url(database_url):
        return
    try:
        from sqlalchemy.engine import make_url

        parsed = database_url if isinstance(database_url, URL) else make_url(str(database_url))
        db_name = (parsed.database or "").strip()
        if not db_name or not db_name.replace("_", "").isalnum():
            return
        admin_url = URL.create(
            drivername=parsed.drivername,
            username=parsed.username,
            password=parsed.password,
            host=parsed.host,
            port=parsed.port,
            database=None,
            query=dict(parsed.query),
        )
        tmp_engine = create_engine(admin_url, future=True)
        try:
            with tmp_engine.begin() as conn:
                conn.execute(
                    text(
                        f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                    )
                )
        finally:
            tmp_engine.dispose()
    except Exception as exc:
        logger.warning("Skipping automatic MySQL database creation check: %s", exc)


def _make_engine(database_url: str | URL) -> Engine:
    if _is_sqlite_url(database_url):
        return create_engine(
            database_url,
            connect_args={"check_same_thread": False, "timeout": 15},
            future=True,
        )
    if _is_mysql_url(database_url):
        _ensure_mysql_database_exists(database_url)
        return create_engine(
            database_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            pool_size=10,
            max_overflow=20,
            future=True,
        )
    return create_engine(database_url, pool_pre_ping=True, future=True)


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


def _ensure_schema_columns(target_engine: Engine) -> None:
    """Idempotently add newly introduced optional columns to pre-existing SQLite or MySQL tables."""
    migrations: tuple[tuple[str, str, str], ...] = (
        ("meetings", "duration_min", "INTEGER NOT NULL DEFAULT 60"),
        ("knowledge_documents", "stored_file_path", "VARCHAR(500)"),
    )
    try:
        insp = inspect(target_engine)
        existing_tables = set(insp.get_table_names())
        with target_engine.begin() as conn:
            for table_name, col_name, col_ddl in migrations:
                if table_name not in existing_tables:
                    continue
                cols = {c["name"] for c in insp.get_columns(table_name)}
                if col_name not in cols:
                    conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))
    except Exception as exc:
        logger.warning("Skipping optional schema column migration: %s", exc)


def _ensure_performance_indexes(target_engine: Engine) -> None:
    """Idempotently create performance indexes for both brand-new and upgraded existing DBs."""
    if not str(target_engine.dialect.name).lower().startswith("sqlite"):
        return
    try:
        with target_engine.begin() as conn:
            for ddl in _PERFORMANCE_INDEX_SQL:
                conn.execute(text(ddl))
    except Exception as exc:
        logger.warning("Skipping optional index check due to: %s", exc)


def init_db(
    bind_engine: Engine | None = None,
    *,
    on_create: Callable[[Connection], None] | None = None,
) -> None:
    """Ensure the schema exists and initialize only databases that had no tables."""
    ensure_data_dirs()
    # Import entities so SQLAlchemy metadata registers all tables
    import app.models.entities  # noqa: F401

    target_engine = bind_engine or engine
    with target_engine.begin() as conn:
        # sqlite3 legacy transaction mode skips BEGIN for both SELECT and DDL.
        # Serialize first launches and roll back the schema too if seeding fails.
        if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        # An existing schema may be intentionally empty or from an older release.
        is_new = not inspect(conn).get_table_names()
        Base.metadata.create_all(bind=conn)
        if is_new and on_create is not None:
            on_create(conn)
    _ensure_schema_columns(target_engine)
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

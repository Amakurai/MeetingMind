"""One-command migration script: copy all MeetingMind data from SQLite to MySQL 8.0.

Usage:
    set DATABASE_URL=mysql+pymysql://root:password@127.0.0.1:3306/meetingmind?charset=utf8mb4
    python scripts/migrate_sqlite_to_mysql.py [--sqlite backend/data/meetingmind.db] [--truncate]
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from app.core.config import DATABASE_PATH, get_database_url
from app.core.database import Base, _make_engine, init_db
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    GlossaryTerm,
    KnowledgeDocument,
    KnowledgeEmbeddingCache,
    Meeting,
    MeetingParticipant,
    MeetingRoom,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Organization,
    Participant,
    SystemSetting,
    TranscriptSegment,
)

ORDERED_MODELS = (
    Organization,
    MeetingRoom,
    Participant,
    MeetingTemplate,
    Meeting,
    MeetingParticipant,
    TranscriptSegment,
    MinutesDocument,
    MinutesVersion,
    ActionItem,
    KnowledgeDocument,
    GlossaryTerm,
    AgentRunLog,
    EmailDraft,
    SystemSetting,
    KnowledgeEmbeddingCache,
)


def migrate(sqlite_path: Path, mysql_url: str | URL, truncate: bool = False) -> dict[str, int]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"SQLite database not found: {sqlite_path}")
    if not str(mysql_url).startswith("mysql"):
        raise ValueError("Target DATABASE_URL / MYSQL_* must point to a MySQL database")

    src_engine = create_engine(URL.create("sqlite", database=str(sqlite_path.resolve())), future=True)
    dst_engine = _make_engine(mysql_url)
    init_db(bind_engine=dst_engine, on_create=None)

    from datetime import datetime
    from sqlalchemy import DateTime, inspect as sa_inspect

    src_inspector = sa_inspect(src_engine)
    src_tables = set(src_inspector.get_table_names())

    counts: dict[str, int] = {}
    with Session(src_engine) as src_db, Session(dst_engine) as dst_db:
        dst_db.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        if truncate:
            for model in reversed(ORDERED_MODELS):
                dst_db.execute(text(f"DELETE FROM `{model.__tablename__}`"))
            dst_db.commit()

        for model in ORDERED_MODELS:
            table_name = model.__tablename__
            if table_name not in src_tables:
                counts[table_name] = 0
                print(f"[SKIP] {table_name}: not present in source SQLite")
                continue
            src_col_names = {c["name"] for c in src_inspector.get_columns(table_name)}
            cols = [c.name for c in model.__table__.columns if c.name in src_col_names]
            dt_cols = {
                c.name
                for c in model.__table__.columns
                if isinstance(c.type, DateTime) or "DATETIME" in str(c.type).upper()
            }
            rows = src_db.execute(text(f"SELECT {', '.join(cols)} FROM {table_name}")).mappings().all()
            migrated = 0
            for row in rows:
                payload = dict(row)
                for col_name in dt_cols:
                    val = payload.get(col_name)
                    if isinstance(val, str) and val.strip():
                        try:
                            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
                            payload[col_name] = dt.replace(tzinfo=None)
                        except ValueError:
                            pass
                dst_db.merge(model(**payload))
                migrated += 1
            dst_db.commit()
            counts[table_name] = migrated
            print(f"[OK] {table_name}: migrated {migrated} rows")

        dst_db.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        dst_db.commit()

    src_engine.dispose()
    dst_engine.dispose()
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate MeetingMind SQLite DB to MySQL 8.0")
    parser.add_argument("--sqlite", type=Path, default=DATABASE_PATH, help="Source SQLite DB path")
    parser.add_argument("--mysql-url", type=str, default="", help="Target MySQL SQLAlchemy URL")
    parser.add_argument("--truncate", action="store_true", help="Clear target MySQL tables before migrating")
    args = parser.parse_args()

    target_url = args.mysql_url.strip() or get_database_url()
    print(f"Source SQLite : {args.sqlite}")
    print(f"Target MySQL  : {str(target_url).split('@')[-1]}")
    summary = migrate(args.sqlite, target_url, truncate=args.truncate)
    print(f"Migration complete! Total rows: {sum(summary.values())}")


if __name__ == "__main__":
    main()

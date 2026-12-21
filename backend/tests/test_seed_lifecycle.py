"""First-run and explicit reset behavior against isolated SQLite workspaces."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event, inspect

import app.main as app_main
from app.core.config import get_runtime_settings, settings
from app.core.database import Base
from app.models.entities import Meeting, Organization, SystemSetting
from app.routers.admin import reset_demo_database


def _start_app() -> None:
    async def run() -> None:
        async with app_main.lifespan(app_main.app):
            pass

    asyncio.run(run())


@pytest.fixture()
def fresh_workspace(test_db_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    # The shared fixture normally creates the schema and disables auto-seeding.
    Base.metadata.drop_all(test_db_env["engine"])
    monkeypatch.delenv("MEETINGMIND_SKIP_SEED")
    return test_db_env


@contextmanager
def _fail_meeting_insert() -> Iterator[None]:
    def fail(*_args: Any) -> None:
        raise RuntimeError("injected meeting insert failure")

    event.listen(Meeting, "before_insert", fail)
    try:
        yield
    finally:
        event.remove(Meeting, "before_insert", fail)


def test_first_launch_only_preserves_edits_and_an_emptied_workspace(
    fresh_workspace: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = fresh_workspace["session_factory"]
    monkeypatch.setattr(settings, "asr_mode", "whisper")
    monkeypatch.setattr(settings, "llm_model", "environment-model")
    _start_app()
    with sessions.begin() as db:
        assert db.query(Meeting).count() == 6
        assert db.query(SystemSetting).count() == 0
        runtime = get_runtime_settings(db)
        assert runtime["asr_mode"] == "whisper"
        assert runtime["llm_model"] == "environment-model"
        db.get(Meeting, 1).title = "Renamed by user"
        db.delete(db.get(Meeting, 2))

    _start_app()
    with sessions.begin() as db:
        assert db.query(Meeting).count() == 5
        assert db.get(Meeting, 1).title == "Renamed by user"
        assert db.get(Meeting, 2) is None
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())

    _start_app()
    with sessions() as db:
        assert db.query(Meeting).count() == db.query(Organization).count() == 0


def test_skip_seed_keeps_the_workspace_empty_across_restarts(
    fresh_workspace: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setenv("MEETINGMIND_SKIP_SEED", " YES ")
        _start_app()
    _start_app()
    with fresh_workspace["session_factory"]() as db:
        assert db.query(Meeting).count() == db.query(Organization).count() == 0
    assert not list(fresh_workspace["uploads_dir"].iterdir())


def test_existing_partial_schema_gets_missing_tables_without_demo_data(
    fresh_workspace: dict[str, Any],
) -> None:
    SystemSetting.__table__.create(fresh_workspace["engine"])
    sessions = fresh_workspace["session_factory"]
    with sessions.begin() as db:
        db.add(SystemSetting(key="llm_model", value="saved-model"))
    _start_app()
    with sessions() as db:
        assert db.query(Meeting).count() == db.query(Organization).count() == 0
        assert get_runtime_settings(db)["llm_model"] == "saved-model"
    assert not list(fresh_workspace["uploads_dir"].iterdir())


def test_failed_first_launch_can_retry(fresh_workspace: dict[str, Any]) -> None:
    with _fail_meeting_insert(), pytest.raises(RuntimeError, match="injected meeting insert failure"):
        _start_app()
    assert inspect(fresh_workspace["engine"]).get_table_names() == []
    _start_app()
    with fresh_workspace["session_factory"]() as db:
        assert db.query(Meeting).count() == 6


def test_failed_reset_rolls_back_original_rows_settings_and_recording(test_db_env: dict[str, Any]) -> None:
    sessions = test_db_env["session_factory"]
    recording = test_db_env["uploads_dir"] / "meeting_1_123456789abc.wav"
    recording.write_bytes(b"original recording")
    with sessions.begin() as db:
        db.add(Meeting(title="Original", audio_file_path=recording.as_posix()))
        db.add(SystemSetting(key="llm_model", value="saved-model"))

    with sessions() as db, _fail_meeting_insert(), pytest.raises(RuntimeError, match="injected"):
        reset_demo_database(db)
    with sessions() as db:
        assert db.query(Meeting).one().title == "Original"
        assert db.query(Organization).count() == 0
        assert get_runtime_settings(db)["llm_model"] == "saved-model"
    assert recording.read_bytes() == b"original recording"


def test_reset_cleans_only_referenced_uploads_after_commit(
    test_db_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = test_db_env["session_factory"]
    uploads: Path = test_db_env["uploads_dir"]
    recording = uploads / "meeting_1_123456789abc.wav"
    unrelated = uploads / "meeting_2_abcdef123456.wav"
    missing = uploads.parent / "old-location" / unrelated.name
    outside = uploads.parent / "meeting_3_0123456789ab.wav"
    for path in (recording, unrelated, outside):
        path.write_bytes(b"original recording")
    monkeypatch.setattr(settings, "llm_model", "environment-model")
    with sessions.begin() as db:
        db.add(Meeting(title="Original", audio_file_path=recording.as_posix()))
        db.add(Meeting(title="Missing upload", audio_file_path=missing.as_posix()))
        db.add(Meeting(title="External", audio_file_path=outside.as_posix()))
        db.add(SystemSetting(key="llm_model", value="saved-model"))

    with sessions() as db:

        @event.listens_for(db, "before_commit")
        def check_recording(_session: Any) -> None:
            assert recording.is_file()

        result = reset_demo_database(db)
        assert result.reset and result.summary["meetings"] == 6

    assert not recording.exists()
    assert unrelated.read_bytes() == outside.read_bytes() == b"original recording"
    with sessions() as db:
        assert db.query(Meeting).count() == 6
        assert get_runtime_settings(db)["llm_model"] == "environment-model"
        demo_paths = [Path(path) for (path,) in db.query(Meeting.audio_file_path) if path]
        assert len(demo_paths) == 3
        assert all(path.read_bytes().startswith(b"RIFF") for path in demo_paths)

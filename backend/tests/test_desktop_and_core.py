"""Tests for PyInstaller EXE readiness, SPA static serving, SQLite tuning, audio hygiene, and WS session lifecycle."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

import app.core.config as app_config
import app.main as app_main
from app.core.config import (
    get_bundle_dir,
    get_bundled_demo_wavs_dir,
    get_data_root,
    get_database_url,
    get_frontend_dist_dir,
    is_frozen,
    settings,
)
from app.core.database import _make_engine, get_db, init_db, shutdown_database
from app.models.entities import Meeting, MinutesDocument, MinutesVersion


def _create_meeting(client: TestClient, title: str = "桌面版测试会议") -> dict[str, Any]:
    resp = client.post(
        "/api/meetings",
        json={
            "title": title,
            "scene_type": "meeting",
            "status": "in_progress",
            "language": "zh",
            "target_language": "en",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Single-Origin SPA Static Serving, /api 404, Path Traversal & JSON / Compat
# ---------------------------------------------------------------------------
def test_spa_static_serving_fallback_and_traversal_guard(
    tmp_path: Path,
    test_db_env: dict[str, Any],
) -> None:
    dist_dir = tmp_path / "frontend_dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    (dist_dir / "index.html").write_text(
        "<!doctype html><html><body><div id='root'>MeetingMind SPA</div></body></html>",
        encoding="utf-8",
    )
    (dist_dir / "favicon.svg").write_text("<svg>icon</svg>", encoding="utf-8")
    (assets_dir / "main.js").write_text("console.log('meetingmind');", encoding="utf-8")

    # Sensitive sibling file outside dist_dir that must NEVER be readable via HTTP
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET_DATA", encoding="utf-8")

    spa_app = app_main.create_app(serve_frontend=True, frontend_dist_dir=dist_dir)
    session_factory = test_db_env["session_factory"]

    def _override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    spa_app.dependency_overrides[get_db] = _override_get_db

    with TestClient(spa_app) as spa_client:
        # Root serves SPA index.html with no-cache
        r_root = spa_client.get("/")
        assert r_root.status_code == 200
        assert "MeetingMind SPA" in r_root.text
        assert "no-cache" in r_root.headers.get("cache-control", "")

        # Bundled /assets/* files serve directly
        r_asset = spa_client.get("/assets/main.js")
        assert r_asset.status_code == 200
        assert "meetingmind" in r_asset.text

        # Direct root static file serves directly
        r_fav = spa_client.get("/favicon.svg")
        assert r_fav.status_code == 200
        assert "<svg>icon</svg>" in r_fav.text

        # Arbitrary client-side SPA route falls back to index.html
        r_spa = spa_client.get("/workbench/meetings/123")
        assert r_spa.status_code == 200
        assert "MeetingMind SPA" in r_spa.text

        # Unmatched /api/* and /ws/* MUST return JSON 404 (never index.html)
        r_api_404 = spa_client.get("/api/nonexistent-endpoint")
        assert r_api_404.status_code == 404
        assert "MeetingMind SPA" not in r_api_404.text
        assert "detail" in r_api_404.json()

        r_ws_404 = spa_client.get("/ws/unknown/channel")
        assert r_ws_404.status_code == 404
        assert "MeetingMind SPA" not in r_ws_404.text

        # Valid API routes continue working normally
        r_health = spa_client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        # Path traversal attacks (encoded to bypass httpx client-side URL normalization) MUST return 404
        for bad_path in (
            "/..%2Fsecret.txt",
            "/%2e%2e/secret.txt",
            "/..%5csecret.txt",
            "/sub/%2e%2e/%2e%2e/secret.txt",
        ):
            r_bad = spa_client.get(bad_path)
            assert "TOP_SECRET_DATA" not in r_bad.text
            assert r_bad.status_code == 404, f"Expected 404 for {bad_path}, got {r_bad.status_code}"

        # Even client-normalized traversal paths must never leak sibling files
        for norm_path in ("/../secret.txt", "/assets/../../secret.txt"):
            r_norm = spa_client.get(norm_path)
            assert "TOP_SECRET_DATA" not in r_norm.text

    spa_app.dependency_overrides.clear()


def test_default_api_root_json_compatibility(client: TestClient) -> None:
    r_root = client.get("/")
    assert r_root.status_code == 200
    data = r_root.json()
    assert data["version"] == settings.app_version
    assert set(data["loaded_routers"]) == {"admin", "transcription", "knowledge", "agent"}


# ---------------------------------------------------------------------------
# 2. Extended /api/health Desktop Metadata
# ---------------------------------------------------------------------------
def test_health_includes_desktop_metadata(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "desktop_mode", True)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()

    assert data["status"] == "ok"
    assert data["version"] == settings.app_version
    assert data["app_version"] == settings.app_version == "2.4.2"
    assert data["desktop_mode"] is True
    assert isinstance(data["data_dir"], str) and len(data["data_dir"]) > 0
    assert isinstance(data["db_size_bytes"], int) and data["db_size_bytes"] > 0
    assert set(data["loaded_routers"]) == {"admin", "transcription", "knowledge", "agent"}


# ---------------------------------------------------------------------------
# 3. Audio Inline Content-Disposition & Range Support
# ---------------------------------------------------------------------------
def test_audio_playback_inline_header_and_range_request(
    client: TestClient,
    sample_wav_bytes: bytes,
) -> None:
    meeting = _create_meeting(client, title="音频内联播放测试")
    mid = meeting["id"]

    up = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("clip.wav", sample_wav_bytes, "audio/wav")},
    )
    assert up.status_code == 200, up.text

    audio_resp = client.get(f"/api/meetings/{mid}/audio")
    assert audio_resp.status_code == 200
    cd = audio_resp.headers.get("content-disposition", "").lower()
    assert cd.startswith("inline"), f"Expected inline Content-Disposition, got: {cd}"
    assert "audio/wav" in audio_resp.headers.get("content-type", "")
    assert audio_resp.content == sample_wav_bytes

    # Verify HTTP Range request works for <audio> seeking in WebView2
    range_resp = client.get(
        f"/api/meetings/{mid}/audio",
        headers={"Range": "bytes=0-43"},
    )
    assert range_resp.status_code == 206
    assert len(range_resp.content) == 44
    assert range_resp.content[:4] == b"RIFF"


# ---------------------------------------------------------------------------
# 4. Audio Upload Size Limit (413) & Clean Rollback of Partial File
# ---------------------------------------------------------------------------
def test_audio_upload_size_limit_rejects_with_413_and_leaves_no_orphan(
    client: TestClient,
    test_db_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meeting = _create_meeting(client, title="上传大小限制测试")
    mid = meeting["id"]
    uploads_dir: Path = test_db_env["uploads_dir"]

    # Lower cap to 1 MB for fast deterministic test
    monkeypatch.setattr(settings, "max_audio_upload_mb", 1)
    oversized_payload = b"RIFF" + (b"\x00" * (1024 * 1024 + 64 * 1024))

    resp = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("too_big.wav", oversized_payload, "audio/wav")},
    )
    assert resp.status_code == 413, resp.text
    assert "限制" in resp.json()["detail"]

    leftovers = list(uploads_dir.glob(f"meeting_{mid}_*"))
    assert leftovers == [], f"Oversized upload left orphan file(s): {leftovers}"


# ---------------------------------------------------------------------------
# 5. SQLite Pragmas (WAL, busy_timeout, synchronous), Indexes, Unicode URL & Shutdown
# ---------------------------------------------------------------------------
def test_sqlite_pragmas_indexes_unicode_special_path_and_shutdown(tmp_path: Path) -> None:
    # Includes Chinese characters plus URL-reserved characters (# and %)
    weird_dir = tmp_path / "中文路径#1%数据"
    weird_dir.mkdir(parents=True, exist_ok=True)
    db_path = weird_dir / "meetingmind.db"

    db_url = get_database_url(db_path)
    custom_engine = _make_engine(db_url)
    try:
        init_db(bind_engine=custom_engine)
        with custom_engine.connect() as conn:
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar()
            journal = str(conn.execute(text("PRAGMA journal_mode")).scalar()).lower()
            busy_timeout = int(conn.execute(text("PRAGMA busy_timeout")).scalar())
            sync_mode = int(conn.execute(text("PRAGMA synchronous")).scalar())
            index_names = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='index'")
                ).fetchall()
            }

        assert fk == 1
        assert journal == "wal"
        assert busy_timeout >= 10000
        assert sync_mode == 1  # NORMAL
        assert {
            "ix_meetings_status",
            "ix_meetings_scene_type",
            "ix_meetings_created_at",
            "ix_action_items_status",
            "ix_action_items_priority",
            "ix_transcript_segments_meeting_seq",
        }.issubset(index_names)
    finally:
        shutdown_database(bind_engine=custom_engine)

    # DB file should be cleanly checkpointed and still valid on reopen
    assert db_path.is_file() and db_path.stat().st_size > 0
    reopen_engine = _make_engine(db_url)
    try:
        with reopen_engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1
    finally:
        shutdown_database(bind_engine=reopen_engine)


# ---------------------------------------------------------------------------
# 6. Orphan Uploaded Audio Cleanup (Preserving Shared demo_*.wav)
# ---------------------------------------------------------------------------
def test_orphan_audio_cleanup_on_replace_and_delete_preserves_demo_wav(
    seeded_client: TestClient,
    sample_wav_bytes: bytes,
) -> None:
    # Part A: Replacing & deleting a user-uploaded meeting cleans up meeting_* files
    meeting = _create_meeting(seeded_client, title="孤儿音频清理测试")
    mid = meeting["id"]

    r1 = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("first.wav", sample_wav_bytes, "audio/wav")},
    )
    assert r1.status_code == 200
    first_path = Path(r1.json()["audio_file_path"])
    assert first_path.is_file()

    r2 = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("second.wav", sample_wav_bytes, "audio/wav")},
        data={"replace_audio": "true", "replace_existing": "true"},
    )
    assert r2.status_code == 200
    second_path = Path(r2.json()["audio_file_path"])
    assert second_path.is_file()
    assert not first_path.exists(), "Replacing meeting audio must clean up previous uploaded file"

    del_resp = seeded_client.delete(f"/api/meetings/{mid}")
    assert del_resp.status_code == 200
    assert not second_path.exists(), "Deleting meeting must clean up its uploaded audio file"

    # Part B: Deleting a seeded demo meeting must NEVER delete shared demo_*.wav
    meetings = seeded_client.get("/api/meetings").json()
    demo_meeting = next(
        m for m in meetings if m.get("audio_file_path") and "demo_" in str(m["audio_file_path"])
    )
    demo_path = Path(demo_meeting["audio_file_path"])
    assert demo_path.is_file()

    del_demo = seeded_client.delete(f"/api/meetings/{demo_meeting['id']}")
    assert del_demo.status_code == 200
    assert demo_path.is_file(), "Shared demo_*.wav must NEVER be deleted when removing a meeting"


# ---------------------------------------------------------------------------
# 7. WebSocket Short-Lived DB Session Hygiene
# ---------------------------------------------------------------------------
def test_websocket_does_not_hold_db_session_open_while_idle(
    test_db_env: dict[str, Any],
) -> None:
    session_factory = test_db_env["session_factory"]
    stats = {"opened": 0, "active": 0, "max_active": 0}

    def _tracked_get_db() -> Generator[Session, None, None]:
        stats["opened"] += 1
        stats["active"] += 1
        stats["max_active"] = max(stats["max_active"], stats["active"])
        db = session_factory()
        try:
            yield db
        finally:
            db.close()
            stats["active"] -= 1

    app_instance = app_main.create_app(serve_frontend=False)
    app_instance.dependency_overrides[get_db] = _tracked_get_db

    with TestClient(app_instance) as tracked_client:
        meeting = _create_meeting(tracked_client, title="WebSocket 会话生命周期测试")
        mid = meeting["id"]

        opened_before_ws = stats["opened"]
        with tracked_client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws:
            # Connection check opened and ALREADY closed its short-lived session
            assert stats["active"] == 0, "WebSocket must not hold a DB session open while idle"
            opened_after_connect = stats["opened"]
            assert opened_after_connect == opened_before_ws + 1

            # Heartbeat ping must NOT open any DB session at all
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"
            assert stats["opened"] == opened_after_connect
            assert stats["active"] == 0

            # Transcript message opens one short-lived DB session and closes it immediately
            ws.send_json(
                {
                    "type": "transcript",
                    "speaker_name": "测试员",
                    "text": "验证短生命周期数据库连接释放正常。",
                }
            )
            evt = ws.receive_json()
            assert evt["type"] == "transcript"
            assert evt["segment"]["text"] == "验证短生命周期数据库连接释放正常。"
            assert stats["opened"] == opened_after_connect + 1
            assert stats["active"] == 0

        # Confirm segment persisted cleanly
        segs = tracked_client.get(f"/api/meetings/{mid}/transcripts").json()
        assert len(segs) == 1
        assert segs[0]["speaker_name"] == "测试员"

    app_instance.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 8. Frozen Path Helpers & Admin Minutes Version Sync
# ---------------------------------------------------------------------------
def test_frozen_config_path_helpers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_frozen() is False

    # Override via MEETINGMIND_DATA_DIR
    custom_data = tmp_path / "portable_data"
    monkeypatch.setenv("MEETINGMIND_DATA_DIR", str(custom_data))
    assert get_data_root() == custom_data.resolve()

    # Simulated frozen EXE environment (sys.frozen + sys._MEIPASS + LOCALAPPDATA)
    monkeypatch.delenv("MEETINGMIND_DATA_DIR", raising=False)
    fake_meipass = tmp_path / "meipass_bundle"
    fake_localappdata = tmp_path / "LocalAppData"
    monkeypatch.setattr(app_config.sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_config.sys, "_MEIPASS", str(fake_meipass), raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))

    assert is_frozen() is True
    assert get_bundle_dir() == fake_meipass.resolve()
    assert get_frontend_dist_dir() == fake_meipass.resolve() / "frontend_dist"
    assert get_bundled_demo_wavs_dir() == fake_meipass.resolve() / "demo_wavs"
    assert get_data_root() == (fake_localappdata / "MeetingMind").resolve()


def test_admin_minutes_update_syncs_with_max_version_number(
    client: TestClient,
    db_session: Session,
) -> None:
    meeting = _create_meeting(client, title="纪要版本号同步测试")
    mid = meeting["id"]

    r_create = client.post(
        "/api/admin/minutes",
        json={
            "meeting_id": mid,
            "title": "初始纪要",
            "summary": "摘要 v1",
            "markdown_content": "# 初始纪要",
        },
    )
    assert r_create.status_code == 201
    minutes_id = r_create.json()["id"]

    # Simulate an out-of-band higher MinutesVersion row (e.g., v3 while current_version=1)
    db_session.add(
        MinutesVersion(
            minutes_id=minutes_id,
            meeting_id=mid,
            version_number=3,
            title="历史版本3",
            summary="摘要 v3",
            markdown_content="# v3",
            change_note="模拟历史版本",
            created_by="agent",
        )
    )
    db_session.commit()

    # Content edit should jump cleanly to max(current_version=1, max_ver=3) + 1 = 4
    r_upd = client.put(
        f"/api/admin/minutes/{minutes_id}",
        json={"summary": "修订摘要 v4", "change_note": "人工校对"},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["current_version"] == 4

    # Status-only update should not bump version
    r_st = client.put(
        f"/api/admin/minutes/{minutes_id}",
        json={"status": "published"},
    )
    assert r_st.status_code == 200
    assert r_st.json()["current_version"] == 4

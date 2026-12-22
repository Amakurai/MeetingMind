"""Regression coverage for cross-layer bug fixes found during hardening."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect

import app.services.transcription_service as transcription_service
from app.core.database import Base
from app.models.entities import EmailDraft, Meeting
from app.services.agent.sql_sandbox import (
    SqlSafetyError,
    _execute_readonly_sql,
    validate_readonly_sql,
)
from app.services.llm_service import LLMConfig, LLMService


EVIL_ORIGIN = {"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"}


def test_cross_site_writes_and_websocket_are_rejected_but_local_clients_work(
    client: TestClient,
) -> None:
    blocked = client.post("/api/meetings", json={"title": "不应被创建"}, headers=EVIL_ORIGIN)
    assert blocked.status_code == 403
    assert client.get("/api/meetings").json() == []

    created = client.post("/api/meetings", json={"title": "原始会议"})
    assert created.status_code == 201
    meeting_id = created.json()["id"]

    # A cross-site HTML form carries Origin/Sec-Fetch-Site and must not wipe data.
    reset = client.post("/api/admin/demo/reset", headers=EVIL_ORIGIN)
    assert reset.status_code == 403
    assert client.get(f"/api/meetings/{meeting_id}").status_code == 200

    # Browser clients without Origin cannot silently bypass with the fetch metadata.
    assert client.post(
        "/api/meetings", json={"title": "x"}, headers={"Sec-Fetch-Site": "cross-site"}
    ).status_code == 403

    # Trusted dev-server, same-origin browser and non-browser clients stay usable.
    assert client.post(
        "/api/meetings", json={"title": "本地开发界面"},
        headers={"Origin": "http://127.0.0.1:15173"},
    ).status_code == 201
    assert client.post(
        "/api/meetings", json={"title": "同源页面"},
        headers={"Origin": "http://testserver"},
    ).status_code == 201
    assert client.post("/api/meetings", json={"title": "桌面客户端"}).status_code == 201

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/ws/meetings/{meeting_id}/transcript",
            headers={"origin": "https://evil.example"},
        ):
            pass  # pragma: no cover

    with client.websocket_connect(
        f"/ws/meetings/{meeting_id}/transcript",
        headers={"origin": "http://localhost:15173"},
    ) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"


def test_audio_path_is_not_client_writable_and_cleanup_requires_ownership(
    client: TestClient, db_session: Session, test_db_env: dict, tmp_path: Path
) -> None:
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("PRIVATE-OUTSIDE-UPLOADS", encoding="utf-8")
    a = client.post("/api/meetings", json={"title": "A"}).json()
    b = client.post("/api/meetings", json={"title": "B"}).json()

    updated = client.put(f"/api/meetings/{a['id']}", json={"audio_file_path": str(secret)})
    assert updated.status_code == 200
    assert updated.json()["audio_file_path"] is None
    assert client.get(f"/api/meetings/{a['id']}/audio").status_code == 404

    uploads: Path = test_db_env["uploads_dir"]
    b_recording = uploads / f"meeting_{b['id']}_abcdef123456.wav"
    b_recording.write_bytes(b"RIFF-b-recording")

    # Even a tampered/legacy row must not expose arbitrary files...
    db_session.expire_all()
    row_a = db_session.get(Meeting, a["id"])
    row_a.audio_file_path = str(secret)
    db_session.commit()
    assert client.get(f"/api/meetings/{a['id']}/audio").status_code == 404

    # ...and deleting A must not delete a recording that belongs to B.
    db_session.expire_all()
    row_a = db_session.get(Meeting, a["id"])
    row_a.audio_file_path = b_recording.as_posix()
    db_session.commit()
    assert client.get(f"/api/meetings/{a['id']}/audio").status_code == 200
    assert client.delete(f"/api/meetings/{a['id']}").status_code == 200
    assert b_recording.is_file()


def test_admin_minutes_update_enforces_expected_version(client: TestClient) -> None:
    mid = client.post("/api/meetings", json={"title": "并发纪要"}).json()["id"]
    doc = client.post(
        "/api/admin/minutes",
        json={"meeting_id": mid, "title": "初始纪要", "summary": "v1 摘要"},
    ).json()
    url = f"/api/admin/minutes/{doc['id']}"

    first = client.put(url, json={"summary": "v2 摘要", "expected_version": 1})
    assert first.status_code == 200, first.text
    assert first.json()["current_version"] == 2

    stale = client.put(url, json={"summary": "旧编辑器覆盖", "expected_version": 1})
    assert stale.status_code == 409
    current = client.get(url).json()
    assert current["current_version"] == 2
    assert current["summary"] == "v2 摘要"

    # Clients that do not send a version keep working via the meeting write lock.
    unlocked = client.put(url, json={"summary": "v3 摘要"})
    assert unlocked.status_code == 200
    assert unlocked.json()["current_version"] == 3


def test_room_conflict_checks_cover_status_restore_and_default_start(client: TestClient) -> None:
    room = client.post("/api/admin/rooms", json={"name": "冲突回归会议室"}).json()
    first = client.post(
        "/api/meetings",
        json={
            "title": "占用 10:00-11:00",
            "room_id": room["id"],
            "scheduled_start": "2030-01-01T10:00:00Z",
        },
    )
    assert first.status_code == 201, first.text
    completed = client.post(
        "/api/meetings",
        json={
            "title": "已结束但恢复后重叠",
            "room_id": room["id"],
            "scheduled_start": "2030-01-01T10:30:00Z",
            "status": "completed",
        },
    )
    assert completed.status_code == 201, completed.text
    restored = client.put(f"/api/meetings/{completed.json()['id']}", json={"status": "scheduled"})
    assert restored.status_code == 409

    second_room = client.post("/api/admin/rooms", json={"name": "默认开始时间会议室"}).json()
    default_one = client.post(
        "/api/meetings", json={"title": "默认时段一", "room_id": second_room["id"]}
    )
    assert default_one.status_code == 201, default_one.text
    default_two = client.post(
        "/api/meetings", json={"title": "默认时段二", "room_id": second_room["id"]}
    )
    assert default_two.status_code == 409
    forced = client.post(
        "/api/meetings",
        json={"title": "强制默认时段", "room_id": second_room["id"], "force_schedule": True},
    )
    assert forced.status_code == 201, forced.text


def test_merge_next_does_not_duplicate_cleaned_text(client: TestClient) -> None:
    mid = client.post("/api/meetings", json={"title": "合并片段"}).json()["id"]
    created = client.post(
        f"/api/meetings/{mid}/transcripts/realtime",
        json=[
            {"speaker_name": "甲", "text": "甲原句"},
            {"speaker_name": "甲", "text": "呃乙原句", "cleaned_text": "乙净句"},
        ],
    )
    assert created.status_code == 200, created.text
    segments = created.json()
    assert len(segments) == 2

    merged = client.post(f"/api/meetings/{mid}/transcripts/{segments[0]['id']}/merge-next")
    assert merged.status_code == 200, merged.text
    rows = merged.json()
    assert len(rows) == 1
    assert rows[0]["text"] == "甲原句呃乙原句"
    assert rows[0]["cleaned_text"] == "甲原句乙净句"
    assert "呃" not in rows[0]["cleaned_text"]


def test_invalid_references_and_explicit_nulls_return_client_errors(client: TestClient) -> None:
    assert client.post(
        "/api/meetings", json={"title": "坏组织", "organization_id": 999999}
    ).status_code == 404
    assert client.post(
        "/api/admin/rooms", json={"name": "坏组织会议室", "organization_id": 999999}
    ).status_code == 404

    a = client.post("/api/meetings", json={"title": "会议 A"}).json()
    b = client.post("/api/meetings", json={"title": "会议 B"}).json()
    b_minutes = client.post(
        "/api/admin/minutes", json={"meeting_id": b["id"], "title": "B 的纪要"}
    ).json()

    cross = client.post(
        "/api/action-items",
        json={"meeting_id": a["id"], "minutes_id": b_minutes["id"], "title": "挂错纪要"},
    )
    assert cross.status_code == 400
    missing_minutes = client.post(
        "/api/action-items",
        json={"meeting_id": a["id"], "minutes_id": 999999, "title": "悬空纪要"},
    )
    assert missing_minutes.status_code == 400
    missing_assignee = client.post(
        "/api/action-items",
        json={"meeting_id": a["id"], "title": "悬空负责人", "assignee_id": 999999},
    )
    assert missing_assignee.status_code == 404

    assert client.put(f"/api/meetings/{a['id']}", json={"title": None}).status_code == 422
    item = client.post("/api/action-items", json={"meeting_id": a["id"], "title": "合法待办"})
    assert item.status_code == 201, item.text
    assert client.put(
        f"/api/action-items/{item.json()['id']}", json={"title": None}
    ).status_code == 422

    segs = client.post(
        f"/api/meetings/{a['id']}/transcripts/realtime", json={"text": "一句合法转写"}
    ).json()
    seg_url = f"/api/meetings/{a['id']}/transcripts/{segs[0]['id']}"
    assert client.put(seg_url, json={"start_time": None}).status_code == 422
    assert client.put(seg_url, json={"confidence": None}).status_code == 422
    assert client.put(seg_url, json={"text": "校对后的转写"}).status_code == 200


def test_email_header_fields_are_validated_and_legacy_export_is_sanitized(
    client: TestClient, db_session: Session
) -> None:
    mid = client.post("/api/meetings", json={"title": "邮件草稿"}).json()["id"]
    draft = EmailDraft(
        meeting_id=mid,
        subject="Hello\nBcc: evil@example.com",
        recipients="a@example.com\nCc: evil@example.com",
        body_markdown="正文",
        language="zh",
        status="draft",
    )
    db_session.add(draft)
    db_session.commit()
    base = f"/api/agent/meetings/{mid}/email-drafts/{draft.id}"

    assert client.put(base, json={"subject": "x\ny"}).status_code == 422
    assert client.put(base, json={"recipients": "a@example.com\r\nBcc: evil@example.com"}).status_code == 422
    assert client.put(base, json={"subject": None}).status_code == 422
    exported = client.get(f"{base}/export-eml")
    assert exported.status_code == 200, exported.text
    assert b"\nBcc:" not in exported.content
    assert b"\nCc:" not in exported.content


def test_replace_import_uses_precomputed_translations(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mid = client.post("/api/meetings", json={"title": "导入翻译"}).json()["id"]
    monkeypatch.setattr(
        transcription_service,
        "_safe_auto_translate_text",
        lambda db, meeting, text, language: f"EN:{text}",
    )
    first = client.post(
        f"/api/meetings/{mid}/transcripts/realtime", json={"text": "旧内容"}
    )
    assert first.status_code == 200
    imported = client.post(
        f"/api/meetings/{mid}/transcripts/import-text",
        json={
            "raw_text": "甲：你好\n乙：再见",
            "replace_existing": True,
            "auto_translate": True,
        },
    )
    assert imported.status_code == 200, imported.text
    rows = imported.json()
    assert len(rows) == 2
    assert all(str(row.get("translated_text", "")).startswith("EN:") for row in rows)
    assert all(row["text"] != "旧内容" for row in rows)


def test_readonly_sql_aborts_unbounded_recursive_query(tmp_path: Path) -> None:
    query = (
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
        "SELECT count(*) FROM c"
    )
    assert validate_readonly_sql(query) == query
    for name in ("file.db", ":memory:"):
        url = f"sqlite:///{tmp_path / name}" if name != ":memory:" else "sqlite:///:memory:"
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        try:
            with Session(engine) as session:
                started = time.monotonic()
                with pytest.raises(SqlSafetyError, match="上限"):
                    _execute_readonly_sql(session, query, timeout_sec=0.15)
                assert time.monotonic() - started < 5.0
        finally:
            engine.dispose()


def test_long_meetings_are_chunked_and_participants_match_exactly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = LLMService()
    segments = [
        {"speaker_name": "甲", "start_time": i * 20.0, "text": f"第{i:03d}段讨论普通项目进度与风险记录。" * 3}
        for i in range(160)
    ]
    segments.append({"speaker_name": "乙", "start_time": 3200.0, "text": "TAIL_MARKER 最终批准预算。"})
    seen_prompts: list[str] = []

    def fake_chat(messages, **kwargs):
        prompt = messages[-1]["content"]
        seen_prompts.append(prompt)
        if "TAIL_MARKER" in prompt:
            return '[{"decision": "最终批准预算", "risk": "尾部风险", "title": "尾部待办", "assignee_name": "Alice", "priority": "high"}]'
        return '[{"decision": "前期决议", "risk": "前期风险", "title": "前期待办", "assignee_name": "Alice", "priority": "medium"}]'

    monkeypatch.setattr(svc, "chat_completion_sync", fake_chat)

    summary = svc.generate_summary(
        db=None, meeting_title="长会议", scene_type="meeting", segments=segments, participants=[]
    )
    assert summary and len(seen_prompts) >= 2
    assert any("TAIL_MARKER" in p for p in seen_prompts)

    seen_prompts.clear()
    decisions = svc.extract_decisions(db=None, meeting_title="长会议", segments=segments)
    assert {d["decision"] for d in decisions} == {"前期决议", "最终批准预算"}
    assert len(seen_prompts) >= 2 and any("TAIL_MARKER" in p for p in seen_prompts)

    seen_prompts.clear()
    risks = svc.extract_risks(db=None, meeting_title="长会议", segments=segments)
    assert {r["risk"] for r in risks} == {"前期风险", "尾部风险"}
    assert any("TAIL_MARKER" in p for p in seen_prompts)

    seen_prompts.clear()
    participants = [
        {"id": 1, "name": "Li", "aliases": ""},
        {"id": 2, "name": "Alice", "aliases": ""},
    ]
    tasks = svc.extract_action_items(
        db=None,
        meeting_title="长会议",
        segments=segments,
        participants=participants,
    )
    assert {t["title"] for t in tasks} == {"前期待办", "尾部待办"}
    assert all(t["assignee_id"] == 2 and t["assignee_name"] == "Alice" for t in tasks)
    assert any("TAIL_MARKER" in p for p in seen_prompts)

    # Ambiguous partial names must not be assigned to an arbitrary first participant.
    assert svc._match_participant("Li", participants) == participants[0]
    assert svc._match_participant("Alice", participants) == participants[1]
    assert svc._match_participant("L", participants) is None
    assert svc._match_participant(
        "敏", [{"id": 1, "name": "王敏"}, {"id": 2, "name": "李敏"}]
    ) is None
    assert svc._match_participant("王敏华", [{"id": 1, "name": "王敏"}, {"id": 2, "name": "王敏华"}])["id"] == 2


def test_long_single_utterance_skips_lossy_llm_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = LLMService()
    cfg = LLMConfig(api_key="sk-test", base_url="https://example.invalid/v1", model="m")
    called: list[str] = []
    monkeypatch.setattr(
        svc, "chat_completion_sync", lambda *a, **k: called.append("call") or "short"
    )
    long_text = "这是一段很长的单句转写。" * 200 + "重要结尾"
    assert svc.organize_utterance(None, "甲", long_text, llm_config=cfg) is None
    assert svc.correct_terminology_with_llm(
        None, long_text, [{"source_term": "术语"}], llm_config=cfg
    ) is None
    assert called == []
    assert len(long_text) > 1500

"""Persistence and document integrity checks using isolated SQLite sessions."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import event

from app.core.config import utc_now
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    Meeting,
    MinutesDocument,
    MinutesVersion,
    TranscriptSegment,
)
from app.services import agent_service as agent


def _meeting(db, *, count=2):
    meeting = Meeting(title="发布讨论")
    db.add(meeting)
    db.flush()
    for i in range(count):
        db.add(TranscriptSegment(
            meeting_id=meeting.id, seq_no=i + 1, language="zh",
            start_time=i * 3.0, end_time=i * 3.0 + 2.0, speaker_name="李文",
            text="嗯，我们决定周一发布" if i == 0 else f"清单第{i}项",
        ))
    db.commit()
    return meeting.id


@pytest.mark.parametrize("existing", [False, True])
def test_generation_failure_rolls_back_every_stage(db_session, test_db_env, monkeypatch, existing):
    db = db_session
    mid = _meeting(db)
    if existing:
        agent.update_minutes_with_version(db, mid, title="已审校", markdown_content="保留正文")
    monkeypatch.setattr(agent.llm_service, "extract_action_items", lambda **kw: [{"title": "校对报告"}])

    def interrupted(**kwargs):
        # Failure after the actual inserts, not before the first write.
        assert db.query(ActionItem).count() == 1
        assert db.query(MinutesDocument).count() == 1
        raise RuntimeError("interrupted render")

    monkeypatch.setattr(agent, "_render_minutes_markdown", interrupted)
    with pytest.raises(RuntimeError, match="interrupted render"):
        agent.generate_minutes(db, mid)

    assert not db.in_transaction()
    with test_db_env["session_factory"]() as fresh:
        assert fresh.query(ActionItem).count() == fresh.query(AgentRunLog).count() == 0
        assert fresh.query(MinutesVersion).count() == int(existing)
        assert fresh.query(MinutesDocument).count() == int(existing)
        if existing:
            doc = fresh.query(MinutesDocument).one()
            assert (doc.current_version, doc.title, doc.markdown_content) == (1, "已审校", "保留正文")
        assert fresh.query(TranscriptSegment).count() == 2
        assert not any(s.cleaned_text for s in fresh.query(TranscriptSegment))


def test_generation_keeps_source_boundaries_and_avoids_per_row_refresh(db_session):
    db = db_session
    mid = _meeting(db, count=75)
    source = [(s.id, s.text, s.start_time, s.end_time) for s in db.query(TranscriptSegment).order_by(TranscriptSegment.id)]
    individual_reads = []

    def count_refresh(conn, cursor, statement, parameters, context, executemany):
        if "FROM transcript_segments" in statement and "WHERE transcript_segments.id =" in statement:
            individual_reads.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", count_refresh)
    try:
        result = agent.generate_minutes(db, mid, extract_actions=False)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", count_refresh)
    db.expire_all()
    rows = db.query(TranscriptSegment).order_by(TranscriptSegment.id).all()
    assert [(s.id, s.text, s.start_time, s.end_time) for s in rows] == source
    assert result["minutes"].markdown_content == db.query(MinutesVersion).one().markdown_content
    assert not individual_reads


def test_inference_does_not_block_or_overwrite_concurrent_edits(db_session, test_db_env, monkeypatch):
    db = db_session
    mid = _meeting(db)

    def edit_concurrently(**kwargs):
        with test_db_env["session_factory"]() as editor:
            row = editor.query(TranscriptSegment).order_by(TranscriptSegment.id).first()
            row.text = "人工确认需延期"
            editor.get(Meeting, mid).updated_at = utc_now()
            editor.commit()
        return [{"title": "旧的任务"}]

    monkeypatch.setattr(agent.llm_service, "extract_action_items", edit_concurrently)
    with pytest.raises(agent.MeetingWriteConflict):
        agent.generate_minutes(db, mid)
    assert db.query(TranscriptSegment).order_by(TranscriptSegment.id).first().text == "人工确认需延期"
    assert db.query(MinutesDocument).count() == db.query(ActionItem).count() == 0


def test_stale_editor_is_rejected_for_save_generate_and_rollback(client, db_session):
    mid = _meeting(db_session)
    first = agent.update_minutes_with_version(db_session, mid, markdown_content="初稿")
    assert first.current_version == 1
    url = f"/api/agent/meetings/{mid}"
    saved = client.put(f"{url}/minutes", json={"expected_version": 1, "markdown_content": "最新"})
    assert saved.status_code == 200 and saved.json()["current_version"] == 2
    for method, suffix in [(client.put, "minutes"), (client.post, "generate-minutes"),
                           (client.post, "minutes/versions/1/rollback")]:
        response = method(f"{url}/{suffix}", json={"expected_version": 1, "markdown_content": "过期"})
        assert response.status_code == 409 and "v2" in response.json()["detail"]
    db_session.expire_all()
    assert db_session.query(MinutesDocument).one().markdown_content == "最新"
    assert db_session.query(MinutesVersion).count() == 2
    assert db_session.query(ActionItem).count() == 0


def test_action_dedup_preserves_different_owners_dates_and_similar_titles(db_session, monkeypatch):
    db = db_session
    mid = _meeting(db)
    item = {"title": "提交 1.2 版本的完整测试报告", "assignee_name": "陈经理", "due_date": "2026-12-21"}
    actions = [
        item, {**item, "title": "提交 1.2 版本的完整测试报告。"},
        {**item, "assignee_name": "刘经理"},
        {**item, "due_date": "2026-12-28"},
        {**item, "title": "提交 1.3 版本的完整测试报告"},
    ]
    monkeypatch.setattr(agent.llm_service, "extract_action_items", lambda **kw: actions)
    agent.extract_action_items(db, mid)
    assert db.query(ActionItem).count() == 4
    agent.extract_action_items(db, mid)
    assert db.query(ActionItem).count() == 4


def test_manual_revision_replaces_stale_extract_in_both_exports(db_session, client):
    db = db_session
    mid = _meeting(db)
    agent.update_minutes_with_version(
        db, mid, summary="项目进度", decisions_json='["原定今天上线"]',
        markdown_content="# 发布安排\n\n原定今天上线", translated_markdown="Old translation",
    )
    revised = "## 修订决议\n\n推迟至周五\n\n| 模块 | 进度 |\n| --- | --- |\n| 客户端 | 回归中 |\n\n<备注>已签字</备注>"
    endpoint = f"/api/agent/meetings/{mid}/minutes"
    saved = client.put(endpoint, json={"markdown_content": revised, "expected_version": 1})
    assert saved.status_code == 200 and saved.json()["prefer_markdown"]
    assert saved.json()["translated_markdown"] is None
    md = client.get(endpoint + "/export?format=md").text
    html = client.get(endpoint + "/export?format=html").text
    assert revised in md and "原定今天上线" not in md
    assert "<h2>修订决议</h2>" in html and "<td>回归中</td>" in html
    assert "原定今天上线" not in html and "&lt;备注&gt;" in html
    assert db.query(MinutesVersion).filter_by(version_number=1).one().decisions_json == '["原定今天上线"]'


def test_time_offset_normalized_and_local_calendar_used_in_minute_reports(client, db_session, monkeypatch):
    start = "2026-12-21T02:30:00+08:00"
    saved = client.post("/api/meetings", json={"title": "时区核对", "scheduled_start": start})
    assert saved.status_code == 201
    mid = saved.json()["id"]
    db = db_session
    expected_utc = datetime(2026, 12, 20, 18, 30)
    assert db.get(Meeting, mid).scheduled_start == expected_utc
    local = expected_utc.replace(tzinfo=timezone.utc).astimezone()
    captured = {}

    def capture_date(**kwargs):
        captured["date"] = kwargs["meeting_date"]
        return []

    monkeypatch.setattr(agent.llm_service, "extract_action_items", capture_date)
    agent.extract_action_items(db, mid)
    assert captured["date"].isoformat() == local.isoformat()
    agent.update_minutes_with_version(db, mid, markdown_content="时区核对")
    for fmt in ("md", "html"):
        text, *_ = agent.export_minutes_report(db, mid, fmt)
        assert local.strftime("%Y-%m-%d %H:%M") in text


def test_english_markdown_keeps_unknowns_and_cells_well_formed():
    md = agent._render_minutes_markdown(
        "Review", "Review notes", [], [{"decision": "Proceed", "owner": "未标注"}],
        [], [{"title": "Plan A | Plan B\nReview", "assignee_name": "待分配"}], language="en-US",
    )
    assert "## Decisions" in md and "## Action items" in md
    assert "未标注" not in md and "待分配" not in md
    row = next(line for line in md.splitlines() if "Plan A" in line)
    assert row.count("|") == 5 and "Review" in row and "Unassigned" in row

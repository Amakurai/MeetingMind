"""A saved revision is a point-in-time document, independent of the live task list."""
from __future__ import annotations

import pytest

from app.models.entities import ActionItem, Meeting, MinutesDocument, MinutesVersion
from app.services import agent_service as agent


def _report(db, language="zh"):
    meeting = Meeting(title="校订会议", language=language)
    db.add(meeting)
    db.flush()
    task = dict(title="提交报告", assignee_name="王经理", due_date="2026-12-21", priority="medium")
    db.add(ActionItem(meeting_id=meeting.id, **task))
    db.commit()
    old = agent._render_minutes_markdown(
        "发布纪要", "周一发布", [{"title": "进度", "points": ["排期"]}], [], [], [task], language
    )
    doc = agent.update_minutes_with_version(
        db, meeting.id, title="发布纪要", summary="周一发布", markdown_content=old,
        sections_json='[{"title":"进度","points":["排期"]}]', translated_markdown="Release Monday.",
    )
    return doc, old


@pytest.mark.parametrize("language", ["zh", "en"])
def test_edited_report_has_one_summary_and_one_task_snapshot(db_session, client, language):
    doc, old = _report(db_session, language)
    revised = old.replace("周一发布", "周五发布").replace("2026-12-21", "2026-12-25").replace("王经理", "李经理")
    url = f"/api/agent/meetings/{doc.meeting_id}/minutes"
    # The editor also sends the unchanged summary field when only the body was edited.
    response = client.put(url, json={"summary": doc.summary, "markdown_content": revised, "expected_version": 1})
    assert response.status_code == 200
    saved = response.json()
    assert saved["summary"] == "周五发布" and saved["markdown_has_summary"] and saved["prefer_markdown"]
    assert saved["translated_markdown"] is None
    for fmt in ("md", "html"):
        content = client.get(f"{url}/export?format={fmt}").text
        assert "周一发布" not in content and "王经理" not in content
        # The report's creation timestamp can fall on either date. Inspect date cells only.
        assert ("| 2026-12-21 |" if fmt == "md" else ">2026-12-21<") not in content
        assert content.count("| 2026-12-25 |" if fmt == "md" else ">2026-12-25<") == 1
        assert all(content.count(value) == 1 for value in ("周五发布", "李经理", "提交报告"))
        assert content.count("# 发布纪要" if fmt == "md" else "<h1>发布纪要</h1>") == 1
    # Saving a report must never rewrite tracked tasks or earlier snapshots.
    assert db_session.query(ActionItem).one().due_date == "2026-12-21"
    assert db_session.query(MinutesVersion).filter_by(version_number=1).one().markdown_content == old
    assert db_session.query(MinutesVersion).filter_by(version_number=2).one().markdown_content == revised


def test_removing_task_section_does_not_reinsert_live_tasks(db_session):
    doc, old = _report(db_session)
    revised = old.split("## 行动待办清单")[0]
    agent.update_minutes_with_version(db_session, doc.meeting_id, markdown_content=revised)
    for fmt in ("md", "html"):
        body = agent.export_minutes_report(db_session, doc.meeting_id, fmt)[0]
        assert "提交报告" not in body and "王经理" not in body
        assert body.count("周一发布") == 1


@pytest.mark.parametrize("admin", [False, True])
def test_summary_and_title_edits_update_embedded_fields_and_clear_stale_translation(db_session, client, admin):
    doc, old = _report(db_session)
    url = f"/api/admin/minutes/{doc.id}" if admin else f"/api/agent/meetings/{doc.meeting_id}/minutes"
    r = client.put(url, json={
        "title": "审定版", "summary": "推迟发布", "markdown_content": old + "\n新备注\n",
        "translated_markdown": doc.translated_markdown,
    })
    assert r.status_code == 200
    data = r.json()
    assert data["translated_markdown"] is None
    assert data["markdown_content"].startswith("# 审定版\n") and "新备注" in data["markdown_content"]
    assert "周一发布" not in data["markdown_content"] and data["markdown_content"].count("推迟发布") == 1
    assert client.put(url, json={"translated_markdown": "Postponed."}).json()["translated_markdown"] == "Postponed."


def test_conflicting_edits_to_two_summary_fields_are_not_silently_discarded(db_session, client):
    doc, old = _report(db_session)
    url = f"/api/agent/meetings/{doc.meeting_id}/minutes"
    result = client.put(url, json={"summary": "推迟一周", "markdown_content": old.replace("周一发布", "取消发布")})
    assert result.status_code == 400 and "摘要" in result.json()["detail"]
    db_session.expire_all()
    assert db_session.query(MinutesDocument).one().markdown_content == old
    assert db_session.query(MinutesVersion).count() == 1


def test_saving_a_draft_after_regeneration_uses_both_versions(db_session, client):
    doc, old = _report(db_session)
    url = f"/api/agent/meetings/{doc.meeting_id}/minutes"
    # Simulate a new summary while the user edits only the old Markdown.
    current = client.put(url, json={"expected_version": 1, "summary": "周三发布"})
    assert current.status_code == 200 and "周三发布" in current.json()["markdown_content"]
    draft = {
        "expected_version": 2, "draft_base_version": 1, "title": "发布纪要", "summary": "周一发布",
        "markdown_content": old.replace("周一发布", "周五发布"),
    }
    saved = client.put(url, json=draft)
    assert saved.status_code == 200
    assert saved.json()["current_version"] == 3 and saved.json()["summary"] == "周五发布"
    assert client.put(url, json=draft).status_code == 409
    assert db_session.query(MinutesVersion).filter_by(version_number=2).one().summary == "周三发布"
    assert db_session.query(MinutesVersion).count() == 3


@pytest.mark.parametrize("heading", ["摘要", "Executive Summary"])
def test_seeded_summary_headings_and_crlf_are_preserved(db_session, heading):
    doc, old = _report(db_session)
    body = old.replace("执行摘要", heading).replace("\n", "\r\n")
    agent.update_minutes_with_version(db_session, doc.meeting_id, markdown_content=body)
    agent.update_minutes_with_version(db_session, doc.meeting_id, summary="周三发布")
    assert doc.markdown_content == body.replace("周一发布", "周三发布")
    assert agent.export_minutes_report(db_session, doc.meeting_id, "html")[0].count("周三发布") == 1


def test_custom_notes_keep_independent_summary_and_code_examples(db_session):
    doc, _ = _report(db_session)
    custom = "## 评审记录\n\n```md\n## 执行摘要\n此为模板示例\n```\n"
    agent.update_minutes_with_version(db_session, doc.meeting_id, summary="已审阅", markdown_content=custom)
    assert doc.markdown_content == custom
    for fmt in ("md", "html"):
        body = agent.export_minutes_report(db_session, doc.meeting_id, fmt)[0]
        assert body.count("已审阅") == body.count("此为模板示例") == 1
        assert "提交报告" not in body

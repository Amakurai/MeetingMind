"""Comprehensive test suite for Prompt Library, LLM Service, 9 Agent Tools, SQL Sandbox, Versioning & SSE QA."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import set_setting
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingTemplate,
    MinutesDocument,
    Organization,
    Participant,
    TranscriptSegment,
)
from app.prompts.templates import (
    ACTION_ITEMS_PROMPT,
    DECISIONS_PROMPT,
    EMAIL_DRAFT_PROMPT,
    MEETING_QA_PROMPT,
    RISKS_PROMPT,
    SECTIONS_PROMPT,
    SQL_AGENT_PROMPT,
    SUMMARY_PROMPT,
    TRANSLATION_POLISH_PROMPT,
    list_prompts,
    render_prompt,
)
from app.services import agent_service
from app.services.agent_service import SqlSafetyError, validate_readonly_sql
from app.services.llm_service import LLMService


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _parse_sse_stream(raw_body: str) -> list[tuple[str, Any]]:
    """Parse standard SSE response text into a list of (event_name, parsed_json_or_str)."""
    events: list[tuple[str, Any]] = []
    for block in raw_body.strip().split("\n\n"):
        if not block.strip():
            continue
        evt = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                evt = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            raw_data = "\n".join(data_lines)
            try:
                parsed: Any = json.loads(raw_data)
            except Exception:
                parsed = raw_data
            events.append((evt, parsed))
    return events


def _create_fresh_meeting_with_raw_transcripts(db: Session) -> int:
    """Create a fresh meeting with raw spoken transcripts containing fillers, ASR typos, decisions, risks & tasks."""
    org = db.query(Organization).filter(Organization.code == "LT-RD").first() or db.query(Organization).first()
    org_id = org.id if org else None
    tpl = db.query(MeetingTemplate).filter(MeetingTemplate.scene_type == "meeting").first()
    participants = db.query(Participant).limit(3).all()

    meeting = Meeting(
        title="Agent 端到端全流程专项评审会",
        scene_type="meeting",
        status="in_progress",
        language="zh",
        target_language="en",
        organization_id=org_id,
        template_id=tpl.id if tpl else None,
        host_id=participants[0].id if participants else None,
    )
    db.add(meeting)
    db.flush()

    for idx, p in enumerate(participants):
        db.add(
            MeetingParticipant(
                meeting_id=meeting.id,
                participant_id=p.id,
                attendance_role="host" if idx == 0 else "attendee",
            )
        )

    sp1 = participants[0].name if len(participants) > 0 else "张磊"
    sp2 = participants[1].name if len(participants) > 1 else "李敏"
    sp3 = participants[2].name if len(participants) > 2 else "王鹏"

    # Intentionally include adjacent short fragment (seq 1 + 2), fillers, and ASR homophone typos
    segs = [
        TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=1,
            speaker_name=sp1,
            start_time=0.0,
            end_time=4.0,
            text="嗯，那个，大家好",
            language="zh",
            source="realtime",
        ),
        TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=2,
            speaker_name=sp1,
            start_time=4.8,
            end_time=18.0,
            text="就是说，今天我们评审仓储系统和拉比特MQ的接口联调进度",
            language="zh",
            source="realtime",
        ),
        TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=3,
            speaker_name=sp2,
            start_time=20.0,
            end_time=45.0,
            text="那个，库存编码和威布胡克回调已经跑通，P95压到210毫秒。我们正式决定把幂等键校验作为上线必选步骤。",
            language="zh",
            source="realtime",
        ),
        TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=4,
            speaker_name=sp3,
            start_time=46.0,
            end_time=75.0,
            text="优A T用例和扫码枪已就绪，但存在一个明显风险：旧款扫码枪偶尔断网，需要本周三前补充离线补传实测报告。",
            language="zh",
            source="realtime",
        ),
        TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=5,
            speaker_name=sp1,
            start_time=76.0,
            end_time=105.0,
            text=f"好，正式拍板：请{sp2}本周五前完成试点验证压测报告；请{sp3}明天提交扫码枪重连优化方案。",
            language="zh",
            source="realtime",
        ),
    ]
    db.add_all(segs)
    db.commit()
    return meeting.id


# ---------------------------------------------------------------------------
# 1. Prompt Engineering Library Tests
# ---------------------------------------------------------------------------
def test_prompt_templates_library_and_api(seeded_client: TestClient) -> None:
    core_prompts = [
        SUMMARY_PROMPT,
        SECTIONS_PROMPT,
        DECISIONS_PROMPT,
        ACTION_ITEMS_PROMPT,
        RISKS_PROMPT,
        TRANSLATION_POLISH_PROMPT,
        SQL_AGENT_PROMPT,
        MEETING_QA_PROMPT,
        EMAIL_DRAFT_PROMPT,
    ]
    for p in core_prompts:
        assert p["key"]
        assert p["system"]
        assert p["user"]
        assert p["system_en"]
        assert p["user_en"]

    # Verify bilingual rendering & schema injection in SQL_AGENT_PROMPT
    sys_zh, usr_zh = render_prompt(SQL_AGENT_PROMPT, language="zh", question="统计会议数量", meeting_id="1")
    assert "action_items" in sys_zh
    assert "transcript_segments" in sys_zh
    assert "SELECT" in sys_zh
    assert "统计会议数量" in usr_zh

    sys_en, usr_en = render_prompt(SUMMARY_PROMPT, language="en", meeting_title="Demo", transcript="Hello")
    assert "executive-ready summary" in sys_en.lower()
    assert "Demo" in usr_en

    # API endpoint GET /api/agent/prompts
    resp = seeded_client.get("/api/agent/prompts")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] >= 9
    keys = {p["key"] for p in data["prompts"]}
    assert {
        "summary",
        "sections",
        "decisions",
        "action_items",
        "risks",
        "translation_polish",
        "sql_agent",
        "meeting_qa",
        "email_draft",
    }.issubset(keys)
    assert len(list_prompts()) == data["total"]


# ---------------------------------------------------------------------------
# 2. LLM Service Fallback & Online Error Resilience Tests
# ---------------------------------------------------------------------------
def test_llm_service_graceful_fallback_on_unreachable_api(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Configure an unreachable API endpoint with a dummy key
    set_setting(db_session, "llm_api_key", "sk-test-unreachable-key")
    set_setting(db_session, "llm_base_url", "http://127.0.0.1:1/v1")
    set_setting(db_session, "llm_model", "gpt-4o-mini")

    svc = LLMService(timeout=0.5)

    def _boom(*args, **kwargs):
        raise httpx.ConnectError("simulated network failure")

    monkeypatch.setattr(httpx.Client, "post", _boom)

    # Sync chat returns None instead of crashing
    out = svc.chat_completion_sync([{"role": "user", "content": "hi"}], db=db_session)
    assert out is None

    # High-level summary still produces real grounded text via offline fallback
    summary = svc.generate_summary(
        db=db_session,
        meeting_title="网络故障降级测试会",
        scene_type="meeting",
        segments=[
            {"speaker_name": "张磊", "start_time": 0.0, "end_time": 12.0, "text": "我们决定启用离线降级引擎确保内网环境稳定运行。"}
        ],
        participants=["张磊"],
    )
    assert "网络故障降级测试会" in summary
    assert len(summary) > 20


# ---------------------------------------------------------------------------
# 3. SQL Safety Sandbox & Injection Blocking Tests (Tool 2)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE meetings",
        "DELETE FROM action_items WHERE id = 1",
        "UPDATE meetings SET status = 'archived'",
        "INSERT INTO organizations(name, code) VALUES ('x', 'y')",
        "ALTER TABLE meetings ADD COLUMN hacked TEXT",
        "CREATE TABLE evil (id INT)",
        "PRAGMA table_info(meetings)",
        "ATTACH DATABASE ':memory:' AS hacked",
        "VACUUM",
        "SELECT * FROM meetings; DROP TABLE meetings;",
        "SELECT * FROM meetings -- comment injection",
        "SELECT * FROM meetings /* block comment */",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM unknown_secret_table",
        "WITH cte AS (SELECT id FROM meetings) DELETE FROM meetings",
    ],
)
def test_validate_readonly_sql_blocks_injections(malicious_sql: str) -> None:
    with pytest.raises(SqlSafetyError):
        validate_readonly_sql(malicious_sql)


def test_validate_readonly_sql_allows_safe_selects() -> None:
    q1 = validate_readonly_sql("SELECT id, title FROM meetings LIMIT 10;")
    assert q1.startswith("SELECT")
    assert not q1.endswith(";")

    q2 = validate_readonly_sql(
        "WITH stats AS (SELECT priority, COUNT(*) AS cnt FROM action_items GROUP BY priority) "
        "SELECT priority, cnt FROM stats ORDER BY cnt DESC"
    )
    assert q2.upper().startswith("WITH")


def test_sql_agent_api_queries_and_injection_rejection(seeded_client: TestClient) -> None:
    # 1. Valid high-frequency analytical questions
    questions = [
        "统计各优先级待办事项数量",
        "查看各会议室的占用状态和关联会议数量",
        "统计各组织的会议数和参会人数分布",
        "列出所有未确认的待办事项",
        "统计参会人名单和参会场次",
        "统计不同场景的会议数量",
    ]
    for q in questions:
        resp = seeded_client.post("/api/agent/sql-query", json={"question": q})
        assert resp.status_code == 200, f"Failed for question: {q} -> {resp.text}"
        body = resp.json()
        assert body["sql"].upper().startswith("SELECT")
        assert isinstance(body["columns"], list) and len(body["columns"]) >= 1
        assert isinstance(body["rows"], list)
        assert body["row_count"] == len(body["rows"])
        assert body["summary"]

    # 2. Malicious injection prompts must be rejected with HTTP 400
    for evil in [
        "DROP TABLE meetings;",
        "DELETE FROM action_items WHERE 1=1",
        "SELECT * FROM meetings; DROP TABLE action_items;",
        "PRAGMA user_version",
        "请帮我删库清空表 organizations",
    ]:
        bad_resp = seeded_client.post("/api/agent/sql-query", json={"question": evil})
        assert bad_resp.status_code == 400, f"Expected 400 for malicious input: {evil}"
        assert "安全拦截" in bad_resp.json()["detail"]


# ---------------------------------------------------------------------------
# 4. Tools 1, 3, 4, 5, 6, 7, 9 End-to-End Agent Workflow & Versioning Tests
# ---------------------------------------------------------------------------
def test_full_agent_tools_pipeline_and_versioning(
    seeded_client: TestClient, test_db_env: dict[str, Any]
) -> None:
    # Seed a dedicated meeting with raw noisy transcripts
    session: Session = test_db_env["session_factory"]()
    try:
        meeting_id = _create_fresh_meeting_with_raw_transcripts(session)
    finally:
        session.close()

    # Tool 1: Organize Transcript (filler removal + adjacent same-speaker fragment merge + punctuation)
    org_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/organize-transcript")
    assert org_resp.status_code == 200
    org_data = org_resp.json()
    assert org_data["merged_count"] >= 1
    assert len(org_data["segments"]) == 4  # seq 1 + 2 merged into one segment
    first_cleaned = org_data["segments"][0]["cleaned_text"]
    assert first_cleaned
    assert not first_cleaned.startswith("嗯")
    assert "就是说" not in first_cleaned
    assert first_cleaned.endswith(("。", "？", "！", "."))

    # Tool 3: Correct Terminology (ASR homophone aliases -> canonical terms)
    term_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/correct-terminology")
    assert term_resp.status_code == 200
    term_data = term_resp.json()
    assert term_data["corrected_count"] >= 5
    corrected_terms = {d["source_term"] for d in term_data["corrections"]}
    assert {"WMS", "RabbitMQ", "SKU", "Webhook", "UAT", "POC"}.issubset(corrected_terms)
    all_cleaned = " ".join(s["cleaned_text"] or "" for s in term_data["segments"])
    assert "WMS" in all_cleaned
    assert "RabbitMQ" in all_cleaned
    assert "Webhook" in all_cleaned
    assert "拉比特MQ" not in all_cleaned

    # Tool 4: Retrieve Knowledge (via live rag_service integration)
    session = test_db_env["session_factory"]()
    try:
        rag_res = agent_service.retrieve_knowledge(
            session, meeting_id, query_text="WMS RabbitMQ POC 幂等键", top_k=6
        )
        assert rag_res["total_hits"] >= 1
        assert rag_res["context_text"]
        assert isinstance(rag_res["citations"], list)
    finally:
        session.close()

    # Tool 5: Full Minutes Generation Pipeline
    gen_resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/generate-minutes",
        json={"language": "zh", "extract_actions": True},
    )
    assert gen_resp.status_code == 200
    gen_data = gen_resp.json()
    minutes = gen_data["minutes"]
    assert minutes["current_version"] == 1
    assert minutes["summary"]
    assert len(minutes["sections"]) >= 2
    assert len(minutes["decisions"]) >= 1
    assert len(minutes["risks"]) >= 1
    assert "# " in minutes["markdown_content"]
    assert len(gen_data["tool_traces"]) == 5
    trace_tools = [t["tool"] for t in gen_data["tool_traces"]]
    assert trace_tools == [
        "organize_transcript",
        "correct_terminology",
        "retrieve_knowledge",
        "generate_minutes",
        "extract_action_items",
    ]
    assert len(gen_data["action_items"]) >= 2
    assert all(a["status"] == "pending_confirm" for a in gen_data["action_items"])

    # GET Minutes
    get_min = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes")
    assert get_min.status_code == 200
    assert get_min.json()["current_version"] == 1

    # Tool 6: Extract Action Items again -> deduplication should avoid duplicating identical tasks
    ext_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/extract-action-items")
    assert ext_resp.status_code == 200
    ext_data = ext_resp.json()
    assert ext_data["newly_created_count"] == 0
    assert ext_data["skipped_duplicates"] >= 1

    # Human edit minutes -> auto-creates MinutesVersion v2
    v1_md = minutes["markdown_content"]
    v2_md = v1_md + "\n## 人工审校补充\n- 确认周五 18:00 冻结 POC 发布分支。\n"
    put_resp = seeded_client.put(
        f"/api/agent/meetings/{meeting_id}/minutes",
        json={
            "title": "Agent 专项评审纪要（v2 审校版）",
            "summary": minutes["summary"] + "（已补充冻结时间）",
            "markdown_content": v2_md,
            "status": "reviewed",
            "change_note": "补充发布冻结节点",
            "created_by": "张磊",
        },
    )
    assert put_resp.status_code == 200
    v2_doc = put_resp.json()
    assert v2_doc["current_version"] == 2
    assert v2_doc["status"] == "reviewed"

    # List versions
    vers_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/versions")
    assert vers_resp.status_code == 200
    vers = vers_resp.json()
    assert [v["version_number"] for v in vers] == [2, 1]

    # Diff v1 vs v2
    diff_resp = seeded_client.get(
        f"/api/agent/meetings/{meeting_id}/minutes/versions/diff",
        params={"v1": 1, "v2": 2},
    )
    assert diff_resp.status_code == 200
    diff_data = diff_resp.json()
    assert "+## 人工审校补充" in diff_data["unified_diff"]
    assert diff_data["title_changed"] is True
    assert diff_data["summary_changed"] is True
    assert "title" in diff_data["field_diffs"]
    assert diff_data["added_lines"] >= 2

    # Rollback to v1 -> creates v3 with v1 content restored
    rb_resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/minutes/versions/1/rollback",
        json={"change_note": "回退到初始 Agent 自动版本", "created_by": "审核员"},
    )
    assert rb_resp.status_code == 200
    v3_doc = rb_resp.json()
    assert v3_doc["current_version"] == 3
    assert v3_doc["markdown_content"] == v1_md
    assert "人工审校补充" not in v3_doc["markdown_content"]

    # Tool 7: Bilingual Translation & Polishing (transcripts + minutes)
    tr_resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/translate",
        json={"target_language": "en", "include_minutes": True, "polish": True},
    )
    assert tr_resp.status_code == 200
    tr_data = tr_resp.json()
    assert tr_data["translated_count"] == 4
    assert all(s["translated_text"] for s in tr_data["segments"])
    assert tr_data["translated_markdown"]
    assert "WMS" in tr_data["translated_markdown"]

    # Tool 9: Follow-Up Email Drafts (zh / en / bilingual)
    for lang in ("zh", "en", "bilingual"):
        em_resp = seeded_client.post(
            f"/api/agent/meetings/{meeting_id}/email-draft",
            json={"language": lang, "extra_note": "请各负责人于今日内确认待办"},
        )
        assert em_resp.status_code == 200
        draft = em_resp.json()
        assert draft["language"] == lang
        assert draft["subject"]
        assert draft["body_markdown"]
        assert "@" in draft["recipients"]

    list_em = seeded_client.get(f"/api/agent/meetings/{meeting_id}/email-drafts")
    assert list_em.status_code == 200
    assert len(list_em.json()) == 3

    # Agent Run Logs inspection
    runs_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/runs")
    assert runs_resp.status_code == 200
    runs = runs_resp.json()
    run_types = {r["task_type"] for r in runs}
    assert {
        "organize_transcript",
        "correct_terminology",
        "generate_minutes",
        "extract_action_items",
        "translate_and_polish",
        "generate_email_draft",
    }.issubset(run_types)
    assert all(isinstance(r["tool_traces"], list) and len(r["tool_traces"]) >= 1 for r in runs)


# ---------------------------------------------------------------------------
# 5. Tool 8: SSE Streaming Voice Meeting Q&A Tests
# ---------------------------------------------------------------------------
def test_stream_voice_qa_sse_events_and_sql_routing(seeded_client: TestClient) -> None:
    # Seeded Meeting #1 has rich transcripts, minutes, action items, and knowledge docs
    meetings = seeded_client.get("/api/meetings").json()
    meeting_id = meetings[0]["id"]

    # Case A: Content + RAG grounded question
    with seeded_client.stream(
        "POST",
        f"/api/agent/meetings/{meeting_id}/qa/stream",
        json={"question": "总结本次会议核心决议和风险点，并结合知识库说明"},
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        raw_text = "".join(resp.iter_text())

    events = _parse_sse_stream(raw_text)
    event_names = [e[0] for e in events]
    assert "trace" in event_names
    assert "citations" in event_names
    assert "token" in event_names
    assert event_names[-1] == "done"

    token_chunks = [e[1]["token"] for e in events if e[0] == "token"]
    assert len(token_chunks) >= 2
    full_answer = "".join(token_chunks)
    assert len(full_answer) > 30

    # Case B: Analytical question that triggers SQL Agent in SSE stream
    with seeded_client.stream(
        "POST",
        f"/api/agent/meetings/{meeting_id}/qa/stream",
        json={"question": "统计各优先级待办事项数量"},
    ) as resp_sql:
        assert resp_sql.status_code == 200
        raw_sql_sse = "".join(resp_sql.iter_text())

    sql_events = _parse_sse_stream(raw_sql_sse)
    sql_event_names = [e[0] for e in sql_events]
    assert "sql_result" in sql_event_names
    assert "token" in sql_event_names
    assert sql_event_names[-1] == "done"

    sql_payload = next(e[1] for e in sql_events if e[0] == "sql_result")
    assert sql_payload["sql"].upper().startswith("SELECT")
    assert "priority" in sql_payload["columns"]
    assert sql_payload["row_count"] >= 1


# ---------------------------------------------------------------------------
# 6. Round-2 Upgrades: Connectivity Probe, Minutes MD/HTML Export, SQL Examples & EN->ZH Translation
# ---------------------------------------------------------------------------
def test_llm_test_connection_offline_and_external(
    seeded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Default unconfigured state -> offline_fallback ready
    resp_off = seeded_client.post("/api/agent/test-connection")
    assert resp_off.status_code == 200
    body_off = resp_off.json()
    assert body_off["ok"] is True
    assert body_off["mode"] == "offline_fallback"
    assert body_off["model"] == "MeetingMind Local NLP Engine"
    assert body_off["latency_ms"] >= 1
    assert "离线" in body_off["message"]

    # 2. Mocked healthy external OpenAI-compatible LLM (only intercept non-testserver calls)
    class _FakeResp:
        status_code = 200
        text = '{"choices":[{"message":{"content":"pong"}}]}'

    orig_post = httpx.Client.post

    def _mock_ok_post(self, url, *a, **kw):
        if "mock-llm.local" in str(url):
            return _FakeResp()
        return orig_post(self, url, *a, **kw)

    monkeypatch.setattr(httpx.Client, "post", _mock_ok_post)
    resp_ok = seeded_client.post(
        "/api/agent/test-connection",
        json={
            "llm_base_url": "https://mock-llm.local/v1",
            "llm_api_key": "sk-mock-valid-key",
            "llm_model": "gpt-4o-mini",
        },
    )
    assert resp_ok.status_code == 200
    body_ok = resp_ok.json()
    assert body_ok["ok"] is True
    assert body_ok["mode"] == "external_llm"
    assert body_ok["model"] == "gpt-4o-mini"
    assert body_ok["base_url"] == "https://mock-llm.local/v1"

    # 3. Unreachable external LLM -> graceful ok=False (never HTTP 500)
    def _mock_fail_post(self, url, *a, **kw):
        if "127.0.0.1:1" in str(url):
            raise httpx.ConnectError("connection refused")
        return orig_post(self, url, *a, **kw)

    monkeypatch.setattr(httpx.Client, "post", _mock_fail_post)
    resp_err = seeded_client.post(
        "/api/agent/test-connection",
        json={
            "llm_base_url": "http://127.0.0.1:1/v1",
            "llm_api_key": "sk-mock-unreachable",
            "llm_model": "gpt-4o-mini",
        },
    )
    assert resp_err.status_code == 200
    body_err = resp_err.json()
    assert body_err["ok"] is False
    assert body_err["mode"] == "external_llm"
    assert "离线引擎" in body_err["message"]


def test_minutes_export_markdown_and_html(seeded_client: TestClient) -> None:
    meetings = seeded_client.get("/api/meetings").json()
    # Pick a seeded meeting that already has minutes
    meeting_id = next(m["id"] for m in meetings if m.get("has_minutes"))

    # Markdown report export
    md_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=md")
    assert md_resp.status_code == 200
    assert "text/markdown" in md_resp.headers.get("content-type", "")
    assert ".md" in md_resp.headers.get("content-disposition", "")
    md_text = md_resp.text
    assert "## 会议元信息" in md_text
    assert "## 执行摘要" in md_text
    assert "## 关键决议事项" in md_text
    assert "## 待办事项清单" in md_text

    # Printable standalone HTML report export
    html_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=html")
    assert html_resp.status_code == 200
    assert "text/html" in html_resp.headers.get("content-type", "")
    assert ".html" in html_resp.headers.get("content-disposition", "")
    html_text = html_resp.text
    assert "<!DOCTYPE html>" in html_text
    assert "@media print" in html_text
    assert "MeetingMind" in html_text
    assert "window.print()" in html_text

    # Unsupported format -> 400
    bad_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=xlsx")
    assert bad_resp.status_code == 400


def test_sql_examples_and_all_curated_queries_execute(seeded_client: TestClient) -> None:
    ex_resp = seeded_client.get("/api/agent/sql-examples")
    assert ex_resp.status_code == 200
    ex_data = ex_resp.json()
    assert ex_data["total"] >= 6
    examples = ex_data["examples"]
    assert len(examples) == ex_data["total"]

    for item in examples:
        assert item["id"]
        assert item["category"]
        assert item["question"]
        assert item["description"]
        # Ensure every curated question also triggers SQL routing in streaming QA
        assert agent_service._should_trigger_sql(item["question"]) is True

        q_resp = seeded_client.post("/api/agent/sql-query", json={"question": item["question"]})
        assert q_resp.status_code == 200, f"Curated SQL example failed: {item['question']} -> {q_resp.text}"
        body = q_resp.json()
        assert body["sql"].upper().startswith("SELECT")
        assert len(body["columns"]) >= 1
        assert body["summary"]


def test_bilingual_offline_translation_en_to_zh_and_zh_to_en(
    db_session: Session,
) -> None:
    svc = LLMService()

    # EN -> ZH: Overseas warehouse & customs ops scenario
    en_ops = (
        "Welcome everyone to the Rotterdam hub review. "
        "We need to ensure customs clearance delay is resolved with VAT invoice validation and ASN automation, "
        "and we decided to monitor carrier SLA and proof of delivery before next Monday."
    )
    zh_ops = svc.translate_text(db_session, en_ops, source_language="en", target_language="zh")
    assert "鹿特丹仓" in zh_ops
    assert "清关延迟" in zh_ops
    assert "增值税发票校验" in zh_ops
    assert "到货预报自动化" in zh_ops
    assert "签收证明" in zh_ops

    # ZH -> EN: Warehouse integration, deployment & interview scenario
    zh_gw = "今天我们重点对齐仓储系统波次拣货方案，采用蓝绿发布与死信队列保障高可用，强烈推荐录用该候选人。"
    en_gw = svc.translate_text(db_session, zh_gw, source_language="zh", target_language="en")
    assert "wms" in en_gw.lower()
    assert "wave picking" in en_gw.lower()
    assert "blue-green deployment" in en_gw.lower()
    assert "dead-letter queue" in en_gw.lower()
    assert "strong hire recommendation" in en_gw.lower()

    # Quick translate helper usable by realtime ASR
    quick = agent_service.quick_translate_text(
        db_session, "我们决定下周一启动多币种对账和内网部署验证", source_language="zh", target_language="en"
    )
    assert "multi-currency reconciliation" in quick.lower()
    assert "intranet deployment" in quick.lower()


def test_standalone_conversational_agent_global_and_meeting_modes(
    seeded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify POST /api/agent/chat and /chat/stream across global workspace and meeting-bound modes."""
    from app.services.llm_service import LLMConfig

    monkeypatch.setattr(
        agent_service,
        "get_llm_config",
        lambda _db=None: LLMConfig(api_key="", base_url="", model="deepseek-flash"),
    )
    meetings = seeded_client.get("/api/meetings").json()
    assert len(meetings) >= 1
    first_id = meetings[0]["id"]

    # 1. Global conversational greeting (does not mutate data)
    greet = seeded_client.post(
        "/api/agent/chat",
        json={"message": "你好，你能做什么？", "meeting_id": None, "history": []},
    )
    assert greet.status_code == 200
    gdata = greet.json()
    assert gdata["mutated"] is False
    assert gdata["executed_tools"] == []
    assert "AI Agent" in gdata["answer"]

    # 2. Global meeting overview + SQL stats
    list_resp = seeded_client.post(
        "/api/agent/chat",
        json={"message": "列出最近的会议清单", "meeting_id": None, "history": []},
    )
    assert list_resp.status_code == 200
    ldata = list_resp.json()
    assert "list_workspace_meetings" in ldata["executed_tools"]
    assert ldata["mutated"] is False

    sql_resp = seeded_client.post(
        "/api/agent/chat",
        json={"message": "统计所有未确认待办事项数量", "meeting_id": None},
    )
    assert sql_resp.status_code == 200
    sdata = sql_resp.json()
    assert "meeting_sql_agent" in sdata["executed_tools"]
    assert sdata["artifacts"].get("sql_result", {}).get("sql", "").upper().startswith("SELECT")

    # 3. Global write request without meeting politely asks to choose a meeting
    no_mid_resp = seeded_client.post(
        "/api/agent/chat",
        json={"message": "帮我起草一封跟进邮件草稿", "meeting_id": None},
    )
    assert no_mid_resp.status_code == 200
    assert no_mid_resp.json()["mutated"] is False
    assert "目标会议" in no_mid_resp.json()["answer"]

    # 4. Read-only guard blocks write tools when allow_actions=False
    ro_resp = seeded_client.post(
        "/api/agent/chat",
        json={"message": "帮我起草跟进邮件草稿", "meeting_id": first_id, "allow_actions": False},
    )
    assert ro_resp.status_code == 200
    assert ro_resp.json()["mutated"] is False
    assert "仅咨询分析" in ro_resp.json()["answer"]

    # 5. Meeting-bound task execution over SSE stream with multi-turn history
    with seeded_client.stream(
        "POST",
        "/api/agent/chat/stream",
        json={
            "message": "帮我起草一封中文跟进邮件草稿",
            "meeting_id": first_id,
            "history": [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好"}],
            "allow_actions": True,
        },
    ) as stream_resp:
        assert stream_resp.status_code == 200
        raw_sse = "".join(stream_resp.iter_text())
    assert "event: step" in raw_sse
    assert "event: result" in raw_sse
    assert "event: done" in raw_sse
    assert "generate_email_draft" in raw_sse

    # 6. Auto-resolve `#ID` in global mode
    auto_resp = seeded_client.post(
        "/api/agent/chat",
        json={"message": f"帮我给会议 #{first_id} 起草一封跟进邮件草稿", "meeting_id": None},
    )
    assert auto_resp.status_code == 200
    adata = auto_resp.json()
    assert adata["resolved_meeting_id"] == first_id
    assert "generate_email_draft" in adata["executed_tools"]
    assert adata["mutated"] is True


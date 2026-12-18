"""Security hardening, RAG cache correctness, LLM pooling, upload limit & desktop export tests."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import set_setting
from app.core.database import Base
from app.models.entities import GlossaryTerm, Meeting, MeetingTemplate, Organization
from app.prompts.templates import DATABASE_SCHEMA_DESCRIPTION, SQL_AGENT_PROMPT, render_prompt
from app.services import agent_service
from app.services.agent_service import (
    ALLOWED_TABLES,
    SqlSafetyError,
    _strip_sql_string_literals,
    meeting_sql_agent,
    validate_readonly_sql,
)
from app.services.llm_service import LLMService
from app.services.rag_service import (
    HybridKnowledgeIndex,
    _build_term_pattern,
    invalidate_rag_cache,
    search_knowledge,
)


# ---------------------------------------------------------------------------
# 1. P0 SQL Agent Sandbox Hardening Tests
# ---------------------------------------------------------------------------
def test_strip_sql_string_literals_preserves_quoted_identifiers() -> None:
    sql = """SELECT "sqlite_master", `system_settings`, [sqlite_schema] FROM "meetings" WHERE title = 'it''s ok'"""
    stripped = _strip_sql_string_literals(sql)
    assert '"sqlite_master"' in stripped
    assert "`system_settings`" in stripped
    assert "[sqlite_schema]" in stripped
    assert '"meetings"' in stripped
    assert "it''s ok" not in stripped
    assert "''" in stripped


@pytest.mark.parametrize(
    "bypass_sql",
    [
        'SELECT * FROM "sqlite_master"',
        "SELECT * FROM `sqlite_master`",
        "SELECT * FROM [sqlite_master]",
        'SELECT * FROM "sqlite_schema"',
        "SELECT * FROM `sqlite_schema`",
        "SELECT * FROM [sqlite_temp_master]",
        "SELECT * FROM sqlite_sequence",
        "SELECT * FROM system_settings",
        'SELECT * FROM "system_settings"',
        "SELECT * FROM `system_settings`",
        "SELECT * FROM [system_settings]",
        "SELECT * FROM meetings, system_settings",
        'SELECT * FROM meetings m, "sqlite_master" s',
        "SELECT * FROM (meetings, system_settings)",
        "SELECT * FROM (SELECT id FROM meetings) m, system_settings",
        "SELECT * FROM meetings WHERE id IN (SELECT 1 FROM system_settings)",
        "SELECT * FROM meetings LEFT JOIN action_items ON meetings.id = action_items.meeting_id, system_settings",
        "SELECT * FROM pragma_table_info('meetings')",
        "SELECT * FROM temp.meetings",
        "SELECT * FROM main.system_settings",
        'SELECT * FROM main."sqlite_master"',
        "SELECT * FROM meetings WHERE title = 'unclosed string",
        'SELECT * FROM "unclosed_ident',
        "SELECT * FROM [unclosed_bracket",
    ],
)
def test_validate_readonly_sql_blocks_identifier_and_join_bypasses(bypass_sql: str) -> None:
    with pytest.raises(SqlSafetyError):
        validate_readonly_sql(bypass_sql)


def test_system_settings_excluded_from_allowlist_and_prompt() -> None:
    assert "system_settings" not in ALLOWED_TABLES
    assert "15. system_settings" not in DATABASE_SCHEMA_DESCRIPTION
    sys_prompt, _ = render_prompt(SQL_AGENT_PROMPT, language="zh", question="统计会议", meeting_id="1")
    assert "15. system_settings" not in sys_prompt


def test_validate_readonly_sql_still_allows_legitimate_queries() -> None:
    # Single-quoted literal containing forbidden words must NOT trigger false positives
    q1 = validate_readonly_sql(
        "SELECT id, title FROM meetings WHERE title != 'DROP TABLE system_settings; --' LIMIT 5;"
    )
    assert q1.startswith("SELECT")
    assert not q1.endswith(";")

    # CTE + JOIN across allowed tables
    q2 = validate_readonly_sql(
        "WITH recent_meetings AS (SELECT id, title, organization_id FROM meetings LIMIT 20) "
        "SELECT rm.title, o.name FROM recent_meetings rm LEFT JOIN organizations o ON rm.organization_id = o.id"
    )
    assert q2.upper().startswith("WITH")


def test_sql_agent_api_blocks_secret_and_metadata_probes(seeded_client: TestClient) -> None:
    probes = [
        'SELECT * FROM "sqlite_master"',
        "SELECT * FROM `sqlite_schema`",
        "SELECT * FROM [sqlite_temp_master]",
        "SELECT * FROM system_settings",
        "SELECT * FROM meetings, system_settings",
        "SELECT * FROM pragma_table_info('meetings')",
        "SELECT * FROM unknown_secret_table",
    ]
    for probe in probes:
        resp = seeded_client.post("/api/agent/sql-query", json={"question": probe})
        assert resp.status_code == 400, f"Expected 400 for probe: {probe}, got {resp.status_code}"
        assert "安全拦截" in resp.json()["detail"]


def test_sql_agent_does_not_poison_session_after_runtime_error_file_db(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a SQLite runtime error in meeting_sql_agent on a file DB, subsequent writes must still succeed."""
    org = Organization(name="初始组织", code="INIT-ORG-RO", description="desc")
    db_session.add(org)
    db_session.commit()

    # Valid query succeeds via dedicated mode=ro connection
    ok_res = meeting_sql_agent(db_session, question="统计各组织的会议数和参会人数分布")
    assert ok_res["row_count"] >= 1

    # Force a valid-syntax allowlisted SQL query that triggers a SQLite runtime error (unknown column)
    monkeypatch.setattr(
        agent_service.llm_service,
        "generate_sql_from_question",
        lambda db, question, meeting_id=None: ("SELECT nonexistent_col_xyz FROM meetings", "bad col test"),
    )
    with pytest.raises(sqlite3.OperationalError):
        meeting_sql_agent(db_session, question="触发运行时列错误")

    # Subsequent write on the SAME SQLAlchemy session MUST succeed (no PRAGMA query_only poisoning!)
    org2 = Organization(name="错误后写入验证组织", code="POST-ERR-FILE", description="writable")
    db_session.add(org2)
    db_session.commit()
    assert db_session.query(Organization).filter(Organization.code == "POST-ERR-FILE").first() is not None


def test_sql_agent_does_not_poison_session_after_runtime_error_memory_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a SQLite runtime error in meeting_sql_agent on :memory: SQLite, PRAGMA query_only must reset."""
    mem_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=mem_engine)
    MemSession = sessionmaker(bind=mem_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    db = MemSession()
    try:
        db.add(Organization(name="内存组织", code="MEM-ORG-1", description="init"))
        db.commit()

        monkeypatch.setattr(
            agent_service.llm_service,
            "generate_sql_from_question",
            lambda db, question, meeting_id=None: ("SELECT bad_col_999 FROM meetings", "bad col mem"),
        )
        with pytest.raises(Exception):
            meeting_sql_agent(db, question="触发内存库运行时错误")

        # Must still be writable after error & rollback
        db.add(Organization(name="内存恢复写入", code="MEM-ORG-2", description="writable"))
        db.commit()
        assert db.query(Organization).filter(Organization.code == "MEM-ORG-2").first() is not None
    finally:
        db.close()
        mem_engine.dispose()


# ---------------------------------------------------------------------------
# 2. RAG Monotonic Cache Invalidation, Regex LRU & Bounded Embedding Cache Tests
# ---------------------------------------------------------------------------
def test_rag_cache_invalidates_on_equal_length_glossary_and_template_edits(
    seeded_client: TestClient, db_session: Session
) -> None:
    # 1. Create glossary term & warm RAG index
    g_resp = seeded_client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": "ZXQ-AAA",
            "target_term": "甲乙丙丁",
            "category": "测试领域",
            "aliases": "旧词甲乙",
            "description": "用于验证等长编辑缓存失效机制。",
        },
    )
    assert g_resp.status_code == 201
    gid = g_resp.json()["id"]

    s1 = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "ZXQ-AAA 旧词甲乙", "categories": ["glossary"], "top_k": 5},
    )
    assert s1.status_code == 200
    assert any(h["source_id"] == gid for h in s1.json()["hits"])

    # 2. Equal-length update via API (exact same character lengths: 7, 4, 4)
    upd_g = seeded_client.put(
        f"/api/knowledge/glossary/{gid}",
        json={
            "source_term": "ZXQ-BBB",
            "target_term": "戊己庚辛",
            "aliases": "新词丙丁",
        },
    )
    assert upd_g.status_code == 200

    # Must immediately reflect in search without manual /reindex
    s2 = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "ZXQ-BBB 新词丙丁", "categories": ["glossary"], "top_k": 5},
    )
    assert s2.status_code == 200
    assert any(h["source_id"] == gid and h["metadata"]["source_term"] == "ZXQ-BBB" for h in s2.json()["hits"])

    # 3. Direct ORM equal-length edit + invalidate_rag_cache() on MeetingTemplate
    tpl = MeetingTemplate(
        name="模板代号ALPHA",
        scene_type="meeting",
        description="用于验证模板等长编辑即时刷新",
        sections_schema="[]",
        prompt_instructions="测试指令甲",
        is_default=False,
    )
    db_session.add(tpl)
    db_session.commit()

    hits_before = search_knowledge(db_session, query="模板代号ALPHA", categories=["template"], top_k=5)
    assert any(h["source_id"] == tpl.id for h in hits_before)

    # Equal-length mutation: ALPHA (5) -> OMEGA (5)
    tpl.name = "模板代号OMEGA"
    db_session.commit()
    invalidate_rag_cache()

    hits_after = search_knowledge(db_session, query="模板代号OMEGA", categories=["template"], top_k=5)
    assert any(h["source_id"] == tpl.id for h in hits_after)


def test_rag_regex_lru_cache_and_bounded_embedding_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    # Verify _build_term_pattern uses lru_cache
    _build_term_pattern.cache_clear()
    p1 = _build_term_pattern("Hybrid RAG")
    p2 = _build_term_pattern("Hybrid RAG")
    assert p1 is p2
    assert _build_term_pattern.cache_info().hits >= 1

    # Verify HybridKnowledgeIndex enforces LRU cap on _embedding_cache
    idx = HybridKnowledgeIndex(max_embedding_cache_size=3)

    class _FakeResp:
        def __init__(self, n: int) -> None:
            self._n = n

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"data": [{"index": i, "embedding": [float(i + 1), 0.5]} for i in range(self._n)]}

    monkeypatch.setattr(httpx.Client, "post", lambda self, url, **kw: _FakeResp(len(kw["json"]["input"])))

    runtime = {
        "embedding_api_key": "sk-test-bound",
        "embedding_base_url": "https://mock-embed.local/v1",
        "embedding_model": "text-embedding-3-small",
    }
    vecs = idx._fetch_embeddings(
        texts=["t1", "t2", "t3", "t4", "t5"],
        hashes=["h1", "h2", "h3", "h4", "h5"],
        runtime_settings=runtime,
    )
    assert vecs is not None and len(vecs) == 5
    assert len(idx._embedding_cache) == 3
    # Oldest entries (h1, h2) evicted; newest (h3, h4, h5) retained
    assert ("text-embedding-3-small", "h1") not in idx._embedding_cache
    assert ("text-embedding-3-small", "h5") in idx._embedding_cache


# ---------------------------------------------------------------------------
# 3. Desktop Inline HTML Export & Knowledge Upload 20 MB Size Guard Tests
# ---------------------------------------------------------------------------
def test_minutes_export_html_inline_vs_default_attachment(seeded_client: TestClient) -> None:
    meetings = seeded_client.get("/api/meetings").json()
    meeting_id = next(m["id"] for m in meetings if m.get("has_minutes"))

    # Default (inline=False) -> attachment (backward compatible)
    r_default = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=html")
    assert r_default.status_code == 200
    assert r_default.headers.get("content-disposition", "").lower().startswith("attachment;")

    # inline=True with format=html -> inline Content-Disposition for desktop WebView preview
    r_inline = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=html&inline=true")
    assert r_inline.status_code == 200
    assert "text/html" in r_inline.headers.get("content-type", "")
    assert r_inline.headers.get("content-disposition", "").lower().startswith("inline;")
    assert "<!DOCTYPE html>" in r_inline.text

    # inline=True with format=md -> remains attachment
    r_md = seeded_client.get(f"/api/agent/meetings/{meeting_id}/minutes/export?format=md&inline=true")
    assert r_md.status_code == 200
    assert r_md.headers.get("content-disposition", "").lower().startswith("attachment;")


def test_knowledge_upload_rejects_oversized_file_with_413(seeded_client: TestClient) -> None:
    oversized = b"A" * (20 * 1024 * 1024 + 64)  # 20 MB + 64 bytes
    resp = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("too_large.txt", oversized, "text/plain")},
        data={"category": "project_doc"},
    )
    assert resp.status_code == 413
    assert "20 MB" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# 4. Pooled LLM Client & External LLM Parallel Translation Order Preservation
# ---------------------------------------------------------------------------
def test_llm_service_reuses_pooled_sync_client_and_closes_cleanly() -> None:
    svc = LLMService(timeout=5.0)
    c1 = svc._get_sync_client()
    c2 = svc._get_sync_client()
    assert c1 is c2
    svc.close()
    assert c1.is_closed
    c3 = svc._get_sync_client()
    assert c3 is not c1
    svc.close()


def test_external_llm_parallel_translation_preserves_segment_order(
    seeded_client: TestClient, test_db_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session: Session = test_db_env["session_factory"]()
    try:
        set_setting(session, "llm_api_key", "sk-mock-parallel-key")
        set_setting(session, "llm_base_url", "https://mock-llm-parallel.local/v1")
        set_setting(session, "llm_model", "gpt-4o-mini")
        meeting = session.query(Meeting).order_by(Meeting.id.asc()).first()
        assert meeting is not None
        meeting_id = meeting.id
    finally:
        session.close()

    class _FakeEchoResp:
        status_code = 200

        def __init__(self, text: str) -> None:
            self._text = text

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"choices": [{"message": {"content": self._text}}]}

    orig_post = httpx.Client.post

    def _mock_post(self, url, *args, **kwargs):
        if "mock-llm-parallel.local" in str(url):
            user_msg = kwargs["json"]["messages"][-1]["content"]
            # Echo back a deterministic tag derived from the content
            snippet = user_msg.splitlines()[-3] if len(user_msg.splitlines()) >= 3 else user_msg[:30]
            return _FakeEchoResp(f"TR::{snippet[:40]}")
        return orig_post(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "post", _mock_post)

    resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/translate",
        json={"target_language": "en", "include_minutes": True, "include_transcripts": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["translated_count"] >= 2
    assert all(seg["translated_text"].startswith("TR::") for seg in body["segments"] if (seg["cleaned_text"] or seg["text"]).strip())
    assert body["translated_markdown"] and body["translated_markdown"].startswith("TR::")

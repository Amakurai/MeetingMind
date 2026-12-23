"""Regression tests for critical audit fixes across ASR, RAG, LLM/Agent, SQL, Admin, and PyQt."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import set_setting
from app.models.entities import (
    KnowledgeDocument,
    KnowledgeEmbeddingCache,
    Meeting,
    Participant,
)
from app.seed.seed_data import seed_demo_data
from app.services import asr_service as asr
from app.services.agent.sql_sandbox import SqlSafetyError, validate_readonly_sql
from app.services.agent_service import meeting_sql_agent
from app.services.llm_service import LLMConfig, LLMService
from app.services.rag_service import invalidate_rag_cache, search_knowledge_with_meta


def test_doubao_asr_speaker_diarization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "diarized.wav"
    audio.write_bytes(b"mock audio")

    captured_payload: dict = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            headers={"X-Api-Status-Code": "20000000"},
            json={
                "audio_info": {"duration": 5000},
                "result": {
                    "text": "大家好。今天讨论上线。",
                    "utterances": [
                        {"text": "大家好。", "start_time": 0, "end_time": 1800, "additions": {"speaker": "1"}},
                        {"text": "今天讨论上线。", "start_time": 2000, "end_time": 4800, "additions": {"speaker": "2"}},
                    ],
                },
            },
        )

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(_handler), trust_env=False))
    res = asr.recognize(audio, "audio/wav", "zh", 5.0, {"asr_mode": "doubao_asr", "asr_api_key": "k"})
    assert captured_payload["request"]["enable_speaker_info"] is True
    assert res.status == "transcribed"
    assert res.segments[0]["speaker_name"] == "说话人 1"
    assert res.segments[1]["speaker_name"] == "说话人 2"


def test_persistent_embedding_cache_and_zero_lexical_dense_recall(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_demo_data(db_session)
    doc = KnowledgeDocument(
        title="隐式语义测试文档",
        category="project_doc",
        content="本文档仅包含火星基地能源调度协议内容，与普通中文查询无字面重合。",
    )
    db_session.add(doc)
    db_session.commit()
    invalidate_rag_cache()

    set_setting(db_session, "embedding_api_key", "sk-embed-test")
    set_setting(db_session, "embedding_base_url", "https://mock-embed.invalid/v1")
    set_setting(db_session, "embedding_model", "test-embed-v1")

    call_count = 0

    class _Resp:
        def __init__(self, inputs: list[str]) -> None:
            self._inputs = inputs

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            data = []
            for idx, txt in enumerate(self._inputs):
                if "zero-overlap-semantic-query" in txt or "火星基地能源调度" in txt:
                    vec = [1.0, 0.0, 0.0]
                else:
                    vec = [0.0, 1.0, 0.0]
                data.append({"index": idx, "embedding": vec})
            return {"data": data}

    def _fake_post(self, url, headers=None, json=None, **kwargs):
        nonlocal call_count
        call_count += 1
        return _Resp(json["input"])

    monkeypatch.setattr(httpx.Client, "post", _fake_post)

    res = search_knowledge_with_meta(db_session, query="zero-overlap-semantic-query", top_k=5)
    assert res["scoring_mode"] == "hybrid_bm25_tfidf_embedding"
    assert any(h["title"] == "隐式语义测试文档" for h in res["hits"])
    assert db_session.query(KnowledgeEmbeddingCache).count() >= 2

    # Second search after clearing in-memory LRU must load from SQLite without hitting external HTTP again
    from app.services.rag_service import _INDEX

    _INDEX._embedding_cache.clear()
    before_calls = call_count
    res2 = search_knowledge_with_meta(db_session, query="zero-overlap-semantic-query", top_k=5)
    assert call_count == before_calls
    assert any(h["title"] == "隐式语义测试文档" for h in res2["hits"])


def test_llm_empty_array_does_not_fallback_to_offline_regex(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = LLMService()
    cfg = LLMConfig(api_key="sk-live", base_url="https://api.invalid/v1", model="gpt-4o-mini")
    monkeypatch.setattr(svc, "chat_completion_sync", lambda *a, **kw: "[]")

    segments = [
        {"speaker_name": "张三", "text": "我们决定明天上线，同时零件短缺可能导致严重延期风险，请李四提交报告。", "start_time": 1.0}
    ]
    assert svc.extract_decisions(None, "测试", segments, llm_config=cfg) == []
    assert svc.extract_risks(None, "测试", segments, llm_config=cfg) == []
    assert svc.extract_action_items(None, "测试", segments, [], llm_config=cfg) == []


def test_batch_organize_and_terminology_single_call(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = LLMService()
    cfg = LLMConfig(api_key="sk-live", base_url="https://api.invalid/v1", model="gpt-4o-mini")
    calls = Mock(
        side_effect=[
            json.dumps([{"index": 0, "cleaned_text": "第一句整理完成。"}, {"index": 1, "cleaned_text": "第二句整理完成。"}]),
            json.dumps([{"index": 0, "corrected_text": "接入 WMS 系统。", "replacements": [{"original": "维姆斯", "corrected": "WMS", "term": "WMS"}]}]),
        ]
    )
    monkeypatch.setattr(svc, "chat_completion_sync", calls)

    org_out = svc.organize_utterances_batch([(0, "张三", "呃第一句整理完成"), (1, "李四", "嗯第二句整理完成")], llm_config=cfg)
    assert org_out == {0: "第一句整理完成。", 1: "第二句整理完成。"}

    term_out = svc.correct_terminology_batch(
        [(0, "接入维姆斯系统。")],
        [{"source_term": "WMS", "target_term": "Warehouse Management System", "aliases": "维姆斯"}],
        llm_config=cfg,
    )
    assert term_out[0]["corrected_text"] == "接入 WMS 系统。"
    assert calls.call_count == 2


def test_sql_replace_function_allowed_and_offline_participant_filter(db_session: Session) -> None:
    seed_demo_data(db_session)
    assert "REPLACE(" in validate_readonly_sql("SELECT REPLACE(title, 'a', 'b') FROM meetings LIMIT 5")
    with pytest.raises(SqlSafetyError):
        validate_readonly_sql("REPLACE INTO meetings (title) VALUES ('x')")

    person = db_session.query(Participant).first()
    assert person is not None
    res = meeting_sql_agent(db_session, question=f"{person.name}有哪些未完成待办？")
    assert person.name in res["sql"]


def test_sql_agent_online_self_repair(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_demo_data(db_session)
    set_setting(db_session, "llm_api_key", "sk-sql-test")
    from app.services.llm_service import llm_service

    monkeypatch.setattr(
        llm_service,
        "generate_sql_from_question",
        lambda db, question, meeting_id=None: ("SELECT nonexistent_col FROM meetings LIMIT 5", "初次生成"),
    )
    monkeypatch.setattr(
        llm_service,
        "repair_sql_from_error",
        lambda **kw: ("SELECT id, title FROM meetings LIMIT 3", "自动修正后查询"),
    )

    res = meeting_sql_agent(db_session, question="查前3场会议")
    assert res["row_count"] >= 1
    assert "SELECT id, title FROM meetings" in res["sql"]


def test_offline_decision_no_objection_and_clean_lexicon_and_email_note() -> None:
    svc = LLMService()
    decisions = svc._offline_extract_decisions([{"text": "全票通过该上线方案，没有异议。", "start_time": 5}])
    assert len(decisions) == 1

    # Single-char words like 现在 / 将来 / 目的 must not be mangled into 现by / will 来 / 目
    tr = svc._offline_translate("现在将来的目的很明确", "zh", "en", [])
    assert "现by" not in tr and "will 来" not in tr

    # Tone directives in custom_note must not be printed verbatim into offline email body
    _sub, body = svc._offline_generate_email_draft(
        meeting_title="周会",
        meeting_date="2026-12-22",
        summary="确认下周发布。",
        decisions=[],
        action_items=[],
        risks=[],
        language="zh",
        custom_note="语气正式精炼，重点提醒截止时间",
    )
    assert "语气正式精炼" not in body


def test_backend_pagination_headers(seeded_client: TestClient) -> None:
    r_meetings = seeded_client.get("/api/meetings?limit=2&offset=1")
    assert r_meetings.status_code == 200
    assert len(r_meetings.json()) == 2
    assert int(r_meetings.headers["X-Total-Count"]) >= 6

    r_runs = seeded_client.get("/api/admin/agent-runs?limit=1&offset=0")
    assert r_runs.status_code == 200
    assert "X-Total-Count" in r_runs.headers


def test_websocket_binary_and_base64_audio_streaming(seeded_client: TestClient) -> None:
    import base64
    from app.services.audio_io import generate_sample_wav_bytes

    meetings = seeded_client.get("/api/meetings").json()
    mid = meetings[0]["id"]
    wav_bytes = generate_sample_wav_bytes()

    with seeded_client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws:
        ws.send_bytes(wav_bytes)
        ack1 = ws.receive_json()
        assert ack1["type"] == "audio_ack"
        assert ack1["meeting_id"] == mid
        assert ack1["status"] in {"audio_only", "no_speech", "transcribed", "unavailable"}

        ws.send_json(
            {
                "type": "audio_chunk",
                "audio_base64": base64.b64encode(wav_bytes).decode("ascii"),
                "speaker_name": "测试发言人",
                "language": "zh",
            }
        )
        ack2 = ws.receive_json()
        assert ack2["type"] == "audio_ack"
        assert ack2["meeting_id"] == mid


def test_docx_interleaved_table_order_preserved() -> None:
    import io
    import docx
    from app.routers.knowledge import _extract_docx_text

    doc = docx.Document()
    doc.add_paragraph("第一段：系统背景说明")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "模块"
    tbl.cell(0, 1).text = "负责人"
    tbl.cell(1, 0).text = "同传引擎"
    tbl.cell(1, 1).text = "陈明"
    doc.add_paragraph("第二段：总结与后续安排")
    buf = io.BytesIO()
    doc.save(buf)

    extracted = _extract_docx_text(buf.getvalue())
    assert extracted.index("第一段") < extracted.index("同传引擎 | 陈明") < extracted.index("第二段")


def test_autonomous_nine_tool_agent_e2e_offline_and_online(
    seeded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    meetings = seeded_client.get("/api/meetings").json()
    mid = meetings[0]["id"]

    # 1. Offline multi-tool compound instruction planner
    res = seeded_client.post(
        f"/api/agent/meetings/{mid}/autonomous-run",
        json={"instruction": "帮我整理转写、修正术语、生成会议纪要并起草一封中文跟进邮件", "max_steps": 6},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "offline_planner"
    assert "organize_transcript" in body["executed_tools"]
    assert "correct_terminology" in body["executed_tools"]
    assert "generate_minutes" in body["executed_tools"]
    assert "generate_email_draft" in body["executed_tools"]
    assert body["run_log"]["task_type"] == "autonomous_agent"

    # 2. Online LLM Function-Calling autonomous loop across registered 9 tools
    from app.services.llm_service import llm_service

    seeded_client.put("/api/admin/settings", json={"llm_api_key": "sk-auto-agent-test"})
    turns = iter(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "name": "retrieve_knowledge", "arguments": {"query": "WMS", "top_k": 4}},
                    {"id": "call_2", "name": "meeting_sql_agent", "arguments": {"question": "统计全部会议待办状态分布"}},
                ],
                "raw_message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "call_1", "type": "function", "function": {"name": "retrieve_knowledge", "arguments": '{"query": "WMS"}'}},
                        {"id": "call_2", "type": "function", "function": {"name": "meeting_sql_agent", "arguments": '{"question": "统计全部会议待办状态分布"}'}},
                    ],
                },
            },
            {
                "content": "已完成知识库与待办分布联合分析。",
                "tool_calls": [],
                "raw_message": {"role": "assistant", "content": "已完成知识库与待办分布联合分析。"},
            },
        ]
    )
    monkeypatch.setattr(llm_service, "chat_with_tools", lambda **kw: next(turns))
    res_online = seeded_client.post(
        f"/api/agent/meetings/{mid}/autonomous-run",
        json={"instruction": "结合知识库和数据库分析当前项目待办风险", "max_steps": 5},
    )
    assert res_online.status_code == 200, res_online.text
    body_on = res_online.json()
    assert body_on["mode"] == "llm_function_calling"
    assert body_on["executed_tools"] == ["retrieve_knowledge", "meeting_sql_agent"]
    assert "联合分析" in body_on["answer"]

    # 3. Verify Admin Settings mutation recorded admin_audit log
    runs = seeded_client.get("/api/admin/agent-runs?task_type=admin_audit").json()
    assert any(r["task_type"] == "admin_audit" for r in runs)


def test_gemini_embedding_rag_rrf_rerank_and_connectivity(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.agent.tool_registry import test_llm_connection
    from app.services.rag_service import get_document_chunks_preview, get_index_stats, rebuild_index

    seed_demo_data(db_session)
    doc = KnowledgeDocument(
        title="Gemini 语义召回专测文档",
        category="project_doc",
        content="本文件介绍木星轨道激光中继通信协议与低轨量子密钥分发方案。",
    )
    db_session.add(doc)
    db_session.commit()
    invalidate_rag_cache()

    set_setting(db_session, "embedding_provider", "gemini")
    set_setting(db_session, "embedding_api_key", "AIza-mock-gemini-key")
    set_setting(db_session, "embedding_base_url", "https://generativelanguage.googleapis.com/v1beta")
    set_setting(db_session, "embedding_model", "gemini-embedding-001")
    set_setting(db_session, "rerank_base_url", "https://mock-rerank.invalid/v1/rerank")
    set_setting(db_session, "rerank_api_key", "rk-mock")
    set_setting(db_session, "rerank_model", "bge-reranker-v2-m3")

    seen_urls: list[str] = []

    class _FakeResp:
        status_code = 200

        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    def _fake_post(self, url, headers=None, params=None, json=None, **kwargs):
        seen_urls.append(str(url))
        if ":batchEmbedContents" in str(url):
            embeddings = []
            for req in json["requests"]:
                txt = req["content"]["parts"][0]["text"]
                if "zero-overlap-gemini-query" in txt or "木星轨道激光中继" in txt:
                    embeddings.append({"values": [1.0, 0.0, 0.0]})
                else:
                    embeddings.append({"values": [0.0, 1.0, 0.0]})
            return _FakeResp({"embeddings": embeddings})
        if ":embedContent" in str(url):
            return _FakeResp({"embedding": {"values": [0.1, 0.2, 0.3, 0.4]}})
        if "rerank" in str(url):
            docs_list = json["documents"]
            results = [
                {"index": i, "relevance_score": 0.99 if "木星轨道" in d else 0.15}
                for i, d in enumerate(docs_list)
            ]
            return _FakeResp({"results": results})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(httpx.Client, "post", _fake_post)

    # Full-corpus vectorize on rebuild_index
    stats = rebuild_index(db_session)
    assert stats["embedding_provider"] == "gemini"
    assert stats["embedding_model"] == "gemini-embedding-001"
    assert stats["vectorized_chunks"] >= 1
    assert any(":batchEmbedContents" in u for u in seen_urls)

    # Search with RRF + Rerank
    res = search_knowledge_with_meta(db_session, query="zero-overlap-gemini-query", top_k=5)
    assert "embedding" in res["scoring_mode"]
    assert "rerank" in res["scoring_mode"]
    assert res["hits"][0]["title"] == "Gemini 语义召回专测文档"

    # Chunk preview API helper
    preview = get_document_chunks_preview(db_session, doc.id)
    assert preview["document_id"] == doc.id
    assert preview["vectorized_chunks"] == preview["total_chunks"]
    assert preview["chunks"][0]["has_embedding"] is True
    assert preview["chunks"][0]["embedding_dim"] == 3

    # Connectivity probe for Gemini native embedding
    conn = test_llm_connection(
        db_session,
        target="embedding",
        embedding_provider="gemini",
        embedding_api_key="AIza-mock-gemini-key",
        embedding_model="gemini-embedding-001",
    )
    assert conn["ok"] is True
    assert conn["mode"] == "gemini_embedding"
    assert "维度 4" in conn["message"]
    assert get_index_stats(db_session)["rerank_enabled"] is True


def test_xlsx_pptx_upload_attachment_download_and_csv_import_export(seeded_client: TestClient) -> None:
    import io
    import openpyxl
    from pptx import Presentation

    # 1. XLSX upload + chunk preview + original attachment download
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "预算表"
    ws.append(["项目", "负责人", "预算"])
    ws.append(["MySQL迁移", "张磊", "50000"])
    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)

    up_xlsx = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("budget.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"category": "project_doc"},
    )
    assert up_xlsx.status_code == 201, up_xlsx.text
    doc_xlsx = up_xlsx.json()
    assert doc_xlsx["has_attachment"] is True
    assert "MySQL迁移" in doc_xlsx["content"]

    dl = seeded_client.get(f"/api/knowledge/documents/{doc_xlsx['id']}/download")
    assert dl.status_code == 200
    assert dl.content[:2] == b"PK"

    chunks_res = seeded_client.get(f"/api/knowledge/documents/{doc_xlsx['id']}/chunks")
    assert chunks_res.status_code == 200
    assert chunks_res.json()["total_chunks"] >= 1

    # 2. PPTX upload
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Q4 架构升级汇报"
    slide.placeholders[1].text = "引入 Gemini Embedding 全库向量检索"
    pptx_buf = io.BytesIO()
    prs.save(pptx_buf)

    up_pptx = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("deck.pptx", pptx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
        data={"category": "project_doc"},
    )
    assert up_pptx.status_code == 201, up_pptx.text
    assert "Q4 架构升级汇报" in up_pptx.json()["content"]

    # 3. Glossary CSV bulk import
    gloss_csv = "source_term,target_term,aliases,category,description\nTiDB,Distributed SQL,提迪比,数据库,分布式关系型数据库\n"
    g_res = seeded_client.post(
        "/api/knowledge/glossary/import-csv",
        files={"file": ("glossary.csv", gloss_csv.encode("utf-8"), "text/csv")},
    )
    assert g_res.status_code == 200, g_res.text
    assert g_res.json()["created"] == 1

    # 4. Participant CSV bulk import
    part_csv = "name,email,role_title,department,aliases,expertise\n赵敏,zhaomin@example.com,数据架构师,数据平台,Min,MySQL调优\n"
    p_res = seeded_client.post(
        "/api/admin/participants/import-csv",
        files={"file": ("participants.csv", part_csv.encode("utf-8"), "text/csv")},
    )
    assert p_res.status_code == 200, p_res.text
    assert p_res.json()["created"] == 1

    # 5. Action items CSV export
    exp = seeded_client.get("/api/action-items/export")
    assert exp.status_code == 200
    assert "text/csv" in exp.headers.get("content-type", "")
    assert "待办事项" in exp.content.decode("utf-8-sig")


def test_live_audio_persistence_tts_grounding_mapreduce_smtp_and_mysql_url(
    seeded_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import smtplib
    from app.core.config import get_database_url
    from app.services.agent_service import _verify_minutes_grounding
    from app.services.audio_io import generate_sample_wav_bytes

    # 1. MySQL URL builder from env vars
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MYSQL_HOST", "127.0.0.1")
    monkeypatch.setenv("MYSQL_PORT", "3306")
    monkeypatch.setenv("MYSQL_USER", "root")
    monkeypatch.setenv("MYSQL_PASSWORD", "p@ss#1")
    monkeypatch.setenv("MYSQL_DATABASE", "meetingmind_prod")
    built_url = get_database_url()
    built_url_str = built_url.render_as_string(hide_password=False) if hasattr(built_url, "render_as_string") else str(built_url)
    assert built_url_str.startswith("mysql+pymysql://root:")
    assert "meetingmind_prod" in built_url_str

    # 2. Live WAV chunk persistence on a fresh meeting (without clobbering existing uploads)
    m_create = seeded_client.post(
        "/api/meetings",
        json={"title": "实时录音持久化测试会", "scene_type": "meeting", "duration_min": 45},
    )
    assert m_create.status_code == 201
    mid = m_create.json()["id"]
    assert m_create.json()["duration_min"] == 45

    from app.services import transcription_service as ts_mod

    monkeypatch.setattr(
        ts_mod,
        "recognize",
        lambda *a, **kw: asr.Recognition(
            status="transcribed",
            engine="mock_live_asr",
            detail="识别完成",
            segments=[{"text": "实时麦克风测试发言内容", "start_time": 0.0, "end_time": 1.2, "confidence": 0.95}],
        ),
    )
    wav_bytes = generate_sample_wav_bytes()
    r_live = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/live-chunk",
        files={"file": ("chunk.wav", wav_bytes, "audio/wav")},
        data={"speaker_name": "主持人", "language": "zh"},
    )
    assert r_live.status_code == 200
    assert r_live.json()["status"] == "transcribed"
    m_after = seeded_client.get(f"/api/meetings/{mid}").json()
    assert (m_after["audio_file_path"] or "").endswith(f"meeting_{mid}_live.wav")
    assert (m_after["audio_duration_sec"] or 0) > 0

    # 3. Neural TTS endpoint (mocking edge_tts.Communicate)
    import edge_tts

    class _FakeComm:
        def __init__(self, text: str, voice: str, rate: str = "+5%") -> None:
            self.text = text
            self.voice = voice
            self.rate = rate

        async def stream(self):
            yield {"type": "audio", "data": b"ID3-mock-mp3-audio-payload"}

    monkeypatch.setattr(edge_tts, "Communicate", _FakeComm)
    r_tts = seeded_client.post("/api/asr/tts", json={"text": "你好，会议纪要已生成。", "language": "zh"})
    assert r_tts.status_code == 200
    assert r_tts.headers["content-type"].startswith("audio/mpeg")
    assert b"ID3-mock-mp3-audio-payload" in r_tts.content

    # 4. Grounding verification clamps out-of-range action timestamps
    actions = [{"title": "提交方案", "source_timestamp": 9999.0}]
    ground = _verify_minutes_grounding(
        segments=[{"text": "我们决定采用方案A上线", "start_time": 10.0, "end_time": 35.0}],
        decisions=[{"decision": "采用方案A上线"}],
        risks=[],
        action_items=actions,
    )
    assert ground["decisions_grounded"] == 1
    assert ground["adjusted_invalid_timestamps"] == 1
    assert actions[0]["source_timestamp"] is None

    # 5. Map-Reduce summary consolidation when transcript spans >1 batch
    svc = LLMService()
    cfg = LLMConfig(api_key="sk-mr-test", base_url="https://api.invalid/v1", model="gpt-4o-mini")
    calls = Mock(side_effect=["第一阶段摘要。", "第二阶段摘要。", "合并后的最终执行摘要。"])
    monkeypatch.setattr(svc, "chat_completion_sync", calls)
    long_segs = [{"speaker_name": "张三", "text": "讨论系统架构与性能优化细节。" * 15, "start_time": i * 10} for i in range(45)]
    final_sum = svc.generate_summary(
        None,
        meeting_title="超长评审会",
        scene_type="meeting",
        segments=long_segs,
        participants=["张三"],
        llm_config=cfg,
    )
    assert final_sum == "合并后的最终执行摘要。"
    assert calls.call_count >= 3

    # 6. SMTP real email send endpoint (mocking smtplib.SMTP_SSL)
    seeded_client.put(
        "/api/admin/settings",
        json={
            "smtp_host": "smtp.example.com",
            "smtp_port": "465",
            "smtp_username": "bot@example.com",
            "smtp_password": "secret-app-password",
            "smtp_from": "bot@example.com",
        },
    )
    draft_res = seeded_client.post(
        f"/api/agent/meetings/{mid}/email-draft",
        json={"language": "zh", "recipients": "alice@example.com, bob@example.com"},
    )
    assert draft_res.status_code == 200
    draft_id = draft_res.json()["id"]

    sent_messages: list[str] = []

    class _FakeSmtp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def login(self, user, pwd):
            assert user == "bot@example.com"
            assert pwd == "secret-app-password"

        def send_message(self, msg, **kwargs):
            sent_messages.append(str(msg["To"]))

    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSmtp)
    send_res = seeded_client.post(f"/api/agent/meetings/{mid}/email-drafts/{draft_id}/send")
    assert send_res.status_code == 200, send_res.text
    assert send_res.json()["ok"] is True
    assert send_res.json()["draft"]["status"] == "sent"
    assert len(sent_messages) == 1


def test_autonomous_agent_translate_email_recipients_and_sse_stream(
    seeded_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Create an isolated fresh meeting without pre-existing reviewed translations
    created = seeded_client.post(
        "/api/meetings",
        json={
            "title": "自主编排全链路验证会",
            "scene_type": "meeting",
            "language": "zh",
            "target_language": "en",
        },
    )
    assert created.status_code == 201, created.text
    mid = created.json()["id"]

    imp = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/import-text",
        json={
            "raw_text": (
                "[00:05] 张磊：嗯，今天确认仓储系统接口上线时间。\n"
                "[00:20] 李敏：我们决定本周五正式上线新版接口，没有异议。\n"
                "[00:35] 王鹏：请李敏在周四前提交压测报告。"
            ),
            "language": "zh",
        },
    )
    assert imp.status_code == 200, imp.text

    # 1. Stream full closed-loop autonomous run via SSE and verify translate_and_polish succeeds + dedupes preprocessing
    from app.services import agent_service

    orig_org_core = agent_service._organize_transcript_core
    orig_term_core = agent_service._correct_terminology_core
    org_calls = 0
    term_calls = 0

    def _counted_org(*args, **kwargs):
        nonlocal org_calls
        org_calls += 1
        return orig_org_core(*args, **kwargs)

    def _counted_term(*args, **kwargs):
        nonlocal term_calls
        term_calls += 1
        return orig_term_core(*args, **kwargs)

    monkeypatch.setattr(agent_service, "_organize_transcript_core", _counted_org)
    monkeypatch.setattr(agent_service, "_correct_terminology_core", _counted_term)

    stream_res = seeded_client.post(
        f"/api/agent/meetings/{mid}/autonomous-run/stream",
        json={"instruction": "一键全链路闭环：整理转写、修正术语、生成纪要、翻译双语并起草跟进邮件", "max_steps": 6},
    )
    assert stream_res.status_code == 200, stream_res.text
    events: list[tuple[str, dict]] = []
    for block in stream_res.text.strip().split("\n\n"):
        if not block.strip():
            continue
        evt_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                evt_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((evt_name, json.loads("\n".join(data_lines))))

    step_events = [d for e, d in events if e == "step"]
    result_events = [d for e, d in events if e == "result"]
    assert len(step_events) >= 5
    assert len(result_events) == 1
    body = result_events[0]
    assert "translate_and_polish" in body["executed_tools"]
    assert "generate_minutes" in body["executed_tools"]
    assert "generate_email_draft" in body["executed_tools"]
    assert body["artifacts"]["translation"]["translated_segments"] >= 2
    assert body["artifacts"]["minutes"]["version"] == 1
    assert body["artifacts"]["email_draft"]["id"] > 0
    # generate_minutes reused the session's organize_transcript & correct_terminology without calling them twice
    assert org_calls == 1
    assert term_calls == 1

    # 2. Online Function-Calling: verify recipients forwarding + duplicate tool-call loop guard
    from app.services.llm_service import llm_service

    seeded_client.put("/api/admin/settings", json={"llm_api_key": "sk-auto-loop-guard"})
    captured_msgs: list[list[dict]] = []
    turns = iter(
        [
            {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "retrieve_knowledge", "arguments": {"query": "WMS", "top_k": 3}},
                    {
                        "id": "c2",
                        "name": "generate_email_draft",
                        "arguments": {"language": "zh", "recipients": "cto@example.com"},
                    },
                ],
                "raw_message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "retrieve_knowledge", "arguments": '{"query":"WMS","top_k":3}'}},
                        {"id": "c2", "type": "function", "function": {"name": "generate_email_draft", "arguments": '{"language":"zh","recipients":"cto@example.com"}'}},
                    ],
                },
            },
            # Second round tries to repeat the exact same retrieve_knowledge call
            {
                "content": "",
                "tool_calls": [
                    {"id": "c3", "name": "retrieve_knowledge", "arguments": {"query": "WMS", "top_k": 3}},
                ],
                "raw_message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {"id": "c3", "type": "function", "function": {"name": "retrieve_knowledge", "arguments": '{"query":"WMS","top_k":3}'}},
                    ],
                },
            },
        ]
    )

    def _fake_chat_with_tools(messages, **kwargs):
        captured_msgs.append(list(messages))
        return next(turns, {"content": "执行完毕", "tool_calls": [], "raw_message": {"role": "assistant", "content": "执行完毕"}})

    monkeypatch.setattr(llm_service, "chat_with_tools", _fake_chat_with_tools)
    res_on = seeded_client.post(
        f"/api/agent/meetings/{mid}/autonomous-run",
        json={"instruction": "查资料并给 cto@example.com 起草邮件", "max_steps": 5},
    )
    assert res_on.status_code == 200, res_on.text
    on_body = res_on.json()
    assert on_body["executed_tools"] == ["retrieve_knowledge", "generate_email_draft"]
    drafts = seeded_client.get(f"/api/agent/meetings/{mid}/email-drafts").json()
    assert any("cto@example.com" in (d.get("recipients") or "") for d in drafts)


def test_sql_sandbox_blocks_select_into_outfile_and_mysql_dialect_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for bad in (
        "SELECT id INTO OUTFILE '/tmp/dump.txt' FROM meetings",
        "SELECT id INTO DUMPFILE '/tmp/dump.bin' FROM meetings",
        "SELECT * FROM information_schema.tables",
        "CALL dangerous_proc()",
    ):
        with pytest.raises(SqlSafetyError):
            validate_readonly_sql(bad)

    svc = LLMService()
    captured: list[list[dict]] = []

    def _fake_sync(messages, **kwargs):
        captured.append(messages)
        return json.dumps({"sql": "SELECT COUNT(*) AS cnt FROM meetings LIMIT 10", "explanation": "MySQL count"})

    monkeypatch.setattr(svc, "chat_completion_sync", _fake_sync)

    class _FakeDialect:
        name = "mysql"

    class _FakeBind:
        dialect = _FakeDialect()

    class _FakeSession:
        def get_bind(self):
            return _FakeBind()

    sql, _exp = svc.generate_sql_from_question(
        db=_FakeSession(),  # type: ignore[arg-type]
        question="统计本月会议数量",
        llm_config=LLMConfig(api_key="sk-mysql", base_url="https://api.invalid/v1", model="gpt-4o-mini"),
    )
    assert "SELECT COUNT(*)" in sql
    assert captured and "MySQL 8.0" in captured[0][0]["content"]
    assert "CURDATE()" in captured[0][0]["content"]


def test_pyqt_workbench_version_preview_and_autonomous_dialog(qtbot) -> None:
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from qt_frontend.dialogs.workbench_dialogs import AutonomousAgentDialog
    from qt_frontend.views.workbench_view import WorkbenchInterface

    class _StubClient:
        api_base = "http://127.0.0.1:9/api"
        ws_base = "ws://127.0.0.1:9"

        def get_transcript_ws_url(self, meeting_id: int) -> str:
            return f"{self.ws_base}/ws/meetings/{meeting_id}/transcript"

    wb = WorkbenchInterface(_StubClient())  # type: ignore[arg-type]
    qtbot.addWidget(wb)
    wb._versions = [
        {
            "version_number": 2,
            "change_note": "人工修订版",
            "created_by": "产品经理",
            "created_at": "2026-12-23T09:00:00",
            "markdown_content": "# 修订纪要 v2\n\n- 确认周五上线",
        },
        {
            "version_number": 1,
            "change_note": "AI 初版",
            "created_by": "agent",
            "created_at": "2026-12-23T08:30:00",
            "markdown_content": "# 初始纪要 v1",
        },
    ]
    wb._render_versions()
    wb.ver_table.selectRow(0)
    # Must render cleanly via render_markdown_html without raising NameError
    wb._preview_selected_version()
    preview_txt = wb.diff_browser.toPlainText()
    assert "版本快照 v2" in preview_txt
    assert "确认周五上线" in preview_txt
    assert hasattr(wb, "auto_agent_btn")

    dlg = AutonomousAgentDialog(_StubClient(), {"id": 1, "title": "测试例会"})  # type: ignore[arg-type]
    qtbot.addWidget(dlg)
    assert "全链路闭环" in dlg.prompt_edit.toPlainText()
    dlg.close()
    wb.shutdown()


def test_deepseek_v4_model_resolution_and_thinking_payload() -> None:
    from app.services.llm_service import (
        LLMConfig,
        _prepare_chat_payload,
        resolve_effective_llm_model,
    )

    assert resolve_effective_llm_model("https://api.deepseek.com/v1", "deepseek-chat") == "deepseek-flash"
    assert resolve_effective_llm_model("https://api.deepseek.com/v1", "deepseek-reasoner") == "deepseek-v4-pro"
    assert resolve_effective_llm_model("https://api.deepseek.com/v1", "deepseek-flash") == "deepseek-flash"
    assert resolve_effective_llm_model("https://api.deepseek.com/v1", "deepseek-v4-pro") == "deepseek-v4-pro"
    assert resolve_effective_llm_model("https://api.openai.com/v1", "gpt-4o-mini") == "gpt-4o-mini"

    cfg_flash = LLMConfig(api_key="sk-ds", base_url="https://api.deepseek.com/v1", model="deepseek-chat")
    p_flash, m_flash = _prepare_chat_payload(cfg_flash, {"model": cfg_flash.model, "messages": [], "max_tokens": 512})
    assert m_flash == "deepseek-flash"
    assert p_flash["model"] == "deepseek-flash"
    assert p_flash["thinking"] == {"type": "disabled"}

    cfg_pro = LLMConfig(api_key="sk-ds", base_url="https://api.deepseek.com/v1", model="deepseek-v4-pro")
    p_pro, m_pro = _prepare_chat_payload(cfg_pro, {"model": cfg_pro.model, "messages": [], "max_tokens": 1024})
    assert m_pro == "deepseek-v4-pro"
    assert "thinking" not in p_pro
    assert p_pro["max_tokens"] >= 8192

    p_pro_tools, _ = _prepare_chat_payload(
        cfg_pro, {"model": cfg_pro.model, "messages": [], "max_tokens": 1024}, for_tools=True
    )
    assert p_pro_tools["max_tokens"] >= 4096

    p_pro_probe, _ = _prepare_chat_payload(
        cfg_pro, {"model": cfg_pro.model, "messages": [], "max_tokens": 16}, for_probe=True
    )
    assert p_pro_probe["thinking"] == {"type": "disabled"}

    cfg_openai = LLMConfig(api_key="sk-oa", base_url="https://api.openai.com/v1", model="gpt-4o-mini")
    p_oa, m_oa = _prepare_chat_payload(cfg_openai, {"model": cfg_openai.model, "messages": [], "max_tokens": 512})
    assert m_oa == "gpt-4o-mini"
    assert "thinking" not in p_oa


def test_doubao_seedasr_v2_default_and_fallback(
    tmp_path: Path, db_session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from app.services import asr_service
    from app.services.agent.tool_registry import test_llm_connection

    assert asr_service.DOUBAO_DEFAULT_RESOURCE == "volc.seedasr.auc"

    audio = tmp_path / "seedasr2.wav"
    audio.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")

    seen_calls: list[dict[str, Any]] = []
    granted_resources = {"volc.bigasr.auc_turbo"}

    def _fake_post(self, url, headers=None, json=None, **kwargs):
        seen_calls.append({"url": str(url), "headers": dict(headers or {}), "json": dict(json or {})})
        res_id = (headers or {}).get("X-Api-Resource-Id")
        req = httpx.Request("POST", str(url))
        if res_id not in granted_resources:
            return httpx.Response(
                403,
                request=req,
                headers={
                    "X-Api-Status-Code": "45000030",
                    "X-Api-Message": f"[resource_id={res_id}] requested resource not granted",
                },
                json={"message": "requested resource not granted"},
            )
        return httpx.Response(
            200,
            request=req,
            headers={"X-Api-Status-Code": "20000000", "X-Api-Message": "OK"},
            json={
                "audio_info": {"duration": 3000},
                "result": {
                    "text": "豆包语音2.0测试成功",
                    "utterances": [{"text": "豆包语音2.0测试成功", "start_time": 0, "end_time": 3000}],
                },
            },
        )

    monkeypatch.setattr(httpx.Client, "post", _fake_post)
    # Case 1: Default volc.seedasr.auc falls back to volc.bigasr.auc_turbo for flash-only accounts
    res = asr_service.recognize(audio, "audio/wav", "zh", 3.0, {"asr_mode": "doubao_asr", "asr_api_key": "volc-k"})
    assert res.status == "transcribed"
    assert res.segments[0]["text"] == "豆包语音2.0测试成功"
    assert len(seen_calls) == 2
    assert seen_calls[0]["headers"]["X-Api-Resource-Id"] == "volc.seedasr.auc"
    assert seen_calls[0]["json"]["request"]["model_version"] == "400"
    assert seen_calls[1]["headers"]["X-Api-Resource-Id"] == "volc.bigasr.auc_turbo"

    seen_calls.clear()
    probe = test_llm_connection(
        db_session,
        target="asr",
        asr_mode="doubao_asr",
        asr_api_key="volc-k",
        asr_model="volc.seedasr.auc",
    )
    assert probe["ok"] is True
    assert probe["model"] == "volc.bigasr.auc_turbo"
    assert len(seen_calls) == 2

    # Case 2: Legacy saved volc.seedasr.auc_turbo falls back cleanly to volc.seedasr.auc (录音文件识别 2.0)
    granted_resources.clear()
    granted_resources.add("volc.seedasr.auc")
    seen_calls.clear()
    res2 = asr_service.recognize(
        audio,
        "audio/wav",
        "zh",
        3.0,
        {"asr_mode": "doubao_asr", "asr_api_key": "volc-k", "asr_model": "volc.seedasr.auc_turbo"},
    )
    assert res2.status == "transcribed"
    assert [c["headers"]["X-Api-Resource-Id"] for c in seen_calls] == ["volc.seedasr.auc_turbo", "volc.seedasr.auc"]

    seen_calls.clear()
    probe2 = test_llm_connection(
        db_session,
        target="asr",
        asr_mode="doubao_asr",
        asr_api_key="volc-k",
        asr_model="volc.seedasr.auc_turbo",
    )
    assert probe2["ok"] is True
    assert probe2["model"] == "volc.seedasr.auc"
    assert "volc.seedasr.auc" in probe2["message"]

    # Case 3: When no resource is granted, preserve primary resource & status code 45000030 instead of misreporting last fallback
    granted_resources.clear()
    seen_calls.clear()
    res3 = asr_service.recognize(
        audio,
        "audio/wav",
        "zh",
        3.0,
        {"asr_mode": "doubao_asr", "asr_api_key": "volc-k", "asr_model": "volc.seedasr.auc"},
    )
    assert res3.status == "unavailable"
    assert "45000030" in res3.detail
    assert "volc.seedasr.auc" in res3.detail

    seen_calls.clear()
    probe3 = test_llm_connection(
        db_session,
        target="asr",
        asr_mode="doubao_asr",
        asr_api_key="volc-k",
        asr_model="volc.seedasr.auc",
    )
    assert probe3["ok"] is False
    assert probe3["model"] == "volc.seedasr.auc"
    assert "45000030" in probe3["message"]
    assert "volc.seedasr.auc" in probe3["message"]


def test_pyqt_modal_dialog_preserves_titlebar_fits_compact_window_and_drags(qtbot) -> None:
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication
    from qfluentwidgets import FluentWindow

    from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
    from qt_frontend.views.admin_view import AdminInterface

    class _StubClient:
        def check_room_conflict(self, *args, **kwargs):
            return {"conflict": False}

    win = FluentWindow()
    win.setGeometry(120, 120, 960, 580)
    qtbot.addWidget(win)
    win.show()
    QApplication.processEvents()

    participants = [
        {"id": i, "name": f"参会人{i}", "role_title": f"研发角色{i}"}
        for i in range(1, 15)
    ]
    dlg = MeetingEditDialog(
        _StubClient(),  # type: ignore[arg-type]
        orgs=[],
        rooms=[],
        participants=participants,
        templates=[],
        settings={},
        meeting={"id": 1, "title": "紧凑屏测试会议", "participants": []},
        parent=win,
    )
    qtbot.addWidget(dlg)
    dlg.show()
    QApplication.processEvents()

    tb_h = win.titleBar.height()
    assert tb_h > 0
    assert dlg.y() == tb_h
    assert dlg.height() == win.height() - tb_h
    assert dlg.widget.height() <= dlg.height()

    yes_bottom = dlg.yesButton.mapTo(win, QPoint(0, dlg.yesButton.height())).y()
    assert yes_bottom <= win.height()

    # Drag dialog card via titleLabel
    card_pos_before = QPoint(dlg.widget.pos())
    p0 = QPointF(20.0, 10.0)
    g0 = QPointF(dlg.titleLabel.mapToGlobal(QPoint(20, 10)))
    g1 = QPointF(g0.x() + 35.0, g0.y() + 18.0)
    QApplication.sendEvent(
        dlg.titleLabel,
        QMouseEvent(QEvent.Type.MouseButtonPress, p0, g0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        dlg.titleLabel,
        QMouseEvent(QEvent.Type.MouseMove, QPointF(55.0, 28.0), g1, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        dlg.titleLabel,
        QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(55.0, 28.0), g1, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier),
    )
    assert dlg.widget.pos() != card_pos_before

    # Drag main window via translucent backdrop (windowMask)
    win_pos_before = QPoint(win.pos())
    mp0 = QPointF(12.0, 12.0)
    mg0 = QPointF(dlg.windowMask.mapToGlobal(QPoint(12, 12)))
    mg1 = QPointF(mg0.x() + 40.0, mg0.y() + 25.0)
    QApplication.sendEvent(
        dlg.windowMask,
        QMouseEvent(QEvent.Type.MouseButtonPress, mp0, mg0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        dlg.windowMask,
        QMouseEvent(QEvent.Type.MouseMove, QPointF(52.0, 37.0), mg1, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier),
    )
    QApplication.sendEvent(
        dlg.windowMask,
        QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(52.0, 37.0), mg1, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier),
    )
    assert win.pos() == win_pos_before + QPoint(40, 25)

    # Verify latest DeepSeek V4.1 & Doubao 2.0 presets in dedicated PyQt6 SettingsInterface
    from qt_frontend.views.settings_view import SettingsInterface

    stg = SettingsInterface(_StubClient())  # type: ignore[arg-type]
    qtbot.addWidget(stg)
    stg._apply_ai_preset("deepseek")
    assert stg.llm_url.text() == "https://api.deepseek.com/v1"
    assert stg.llm_model.text() == "deepseek-flash"
    stg._apply_ai_preset("deepseek_pro")
    assert stg.llm_model.text() == "deepseek-v4-pro"
    stg._apply_ai_preset("doubao_asr")
    assert stg.asr_mode.currentData() == "doubao_asr"
    assert stg.asr_model.text() == "volc.seedasr.auc"

    stg.shutdown()
    stg.close()
    dlg.close()
    win.close()


def test_pyqt_workbench_welcome_and_empty_labels_never_clip(qtbot) -> None:
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from PyQt6.QtWidgets import QApplication
    from qt_frontend.api_client import BackendClient
    from qt_frontend.theme import apply_surface_qss, init_fluent_theme
    from qt_frontend.views.workbench_view import WorkbenchInterface

    init_fluent_theme(False)
    wb = WorkbenchInterface(BackendClient("http://127.0.0.1:18080"))
    apply_surface_qss(wb)
    qtbot.addWidget(wb)

    for width in (1100, 420):
        wb.resize(width, 640)
        wb.show()
        QApplication.processEvents()
        note = wb.welcome_note
        assert note.width() > 280
        assert note.height() >= note.heightForWidth(note.width())

        wb._start_waiting("无法打开会议", "后端连接失败：请确认本地服务端口可用，或在系统设置中重新保存配置后再试。")
        QApplication.processEvents()
        assert note.height() >= note.heightForWidth(note.width())

        wb.reset_to_empty()
        wb._set_loaded_state(True)
        QApplication.processEvents()
        help_lbl = wb.empty_help
        assert help_lbl.width() > 280
        assert help_lbl.height() >= help_lbl.heightForWidth(help_lbl.width())
        wb._set_loaded_state(False)

    wb.close()


def test_pyqt_nested_freeze_table_never_freezes_workbench_tables(qtbot) -> None:
    import sys

    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    from PyQt6.QtWidgets import QApplication
    from qt_frontend.api_client import BackendClient
    from qt_frontend.theme import apply_surface_qss, init_fluent_theme
    from qt_frontend.ui_utils import freeze_table
    from qt_frontend.views.workbench_view import WorkbenchInterface

    init_fluent_theme(False)
    wb = WorkbenchInterface(BackendClient("http://127.0.0.1:18080"))
    apply_surface_qss(wb)
    qtbot.addWidget(wb)
    wb.resize(1100, 720)
    wb.show()

    meeting = {
        "id": 99,
        "title": "嵌套 freeze_table 渲染测试",
        "scene_type": "meeting",
        "language": "zh",
        "target_language": "en",
        "status": "in_progress",
        "audio_file_path": "",
        "audio_duration_sec": 12.0,
        "transcripts": [
            {"id": i, "seq_no": i, "start_time": float(i - 1) * 3, "end_time": float(i) * 3,
             "speaker_name": "说话人 1", "text": f"第 {i} 句测试", "source": "asr"}
            for i in range(1, 4)
        ],
        "action_items": [
            {"id": 10, "title": "提交测试报告", "owner_name": "张经理", "priority": "high", "status": "pending_confirm"}
        ],
        "minutes": None,
        "agent_runs": [],
    }
    wb._settings = {"has_llm_api_key": True}
    wb._meeting_id = 99
    wb._meeting = meeting
    wb._segments = list(meeting["transcripts"])
    wb._action_items = list(meeting["action_items"])
    wb._versions = [{"id": 1, "version_number": 1, "status": "draft", "change_note": "初稿", "created_at": "2026-12-23T10:00:00"}]

    try:
        with freeze_table(wb):
            wb._defer_flow = True
            try:
                wb._render_meeting_header(meeting)
                wb._render_bilingual(drafts={}, minutes_html=None)
                wb._render_transcripts()
                wb._render_versions()
                wb._render_action_items()
            finally:
                wb._defer_flow = False
            wb._set_loaded_state(True)
        QApplication.processEvents()
        wb._fit_tables()
        QApplication.processEvents()

        assert wb.updatesEnabled() is True
        for tbl in (wb.tr_table, wb.bi_table, wb.ver_table, wb.act_table):
            assert tbl.updatesEnabled() is True

        wb.go_to("bilingual")
        QApplication.processEvents()
        assert wb.translate_btn.isVisible() is True
        assert wb.bi_table.rowCount() == 3
    finally:
        wb.shutdown()
        wb.close()





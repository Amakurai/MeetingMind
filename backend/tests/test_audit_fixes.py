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



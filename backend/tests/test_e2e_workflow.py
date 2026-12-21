"""End-to-end full-workflow integration tests covering all modules:
Admin -> Knowledge/RAG -> Meeting -> Audio WAV Upload + Realtime + WS ->
Organize -> Terminology Correction -> Bilingual Translation -> RAG Search ->
Minutes Agent Pipeline -> Manual Edit (v2) -> Version Diff & Rollback ->
Action Items Extraction & Batch Confirm -> SQL Agent (+ Injection Defense) ->
SSE Streaming QA -> Email Draft -> Admin Listings & Dashboard Verification.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient


def _parse_sse_events(raw_text: str) -> list[dict[str, Any]]:
    """Parse standard `event: ...\\ndata: ...\\n\\n` SSE stream into structured records."""
    events: list[dict[str, Any]] = []
    for block in raw_text.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if not block:
            continue
        evt_name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                evt_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if not data_lines:
            continue
        raw_data = "\n".join(data_lines)
        try:
            parsed: Any = json.loads(raw_data)
        except json.JSONDecodeError:
            parsed = raw_data
        events.append({"event": evt_name, "data": parsed})
    return events


def test_full_end_to_end_meeting_lifecycle(
    client: TestClient,
    sample_wav_bytes: bytes,
) -> None:
    """Verify the complete closed-loop MeetingMind workflow from org setup to admin verification."""
    # 0. Verify all 4 routers are mounted
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    loaded = set(r_health.json()["loaded_routers"])
    assert {"admin", "transcription", "knowledge", "agent"}.issubset(loaded), loaded

    # 1. Pre-meeting master data: Organization, Room, Participants, Template, Glossary, Project Doc
    org = client.post(
        "/api/admin/organizations",
        json={
            "name": "星云智研联调中心",
            "code": "E2E-NEBULA",
            "description": "端到端全链路验收组织",
        },
    )
    assert org.status_code == 201, org.text
    org_id = org.json()["id"]

    room = client.post(
        "/api/admin/rooms",
        json={
            "name": "联调会议室 A101",
            "location": "研发楼 1层",
            "capacity": 16,
            "equipment": "全向麦,4K大屏",
            "status": "available",
            "organization_id": org_id,
        },
    )
    assert room.status_code == 201, room.text
    room_id = room.json()["id"]

    p1 = client.post(
        "/api/admin/participants",
        json={
            "name": "林致远",
            "email": "zhiyuan.lin@e2e.local",
            "role_title": "产品总监",
            "department": "产品部",
            "aliases": "林总,Leo",
            "expertise": "产品路线图,商业化",
            "organization_id": org_id,
        },
    )
    assert p1.status_code == 201, p1.text
    p1_id = p1.json()["id"]

    p2 = client.post(
        "/api/admin/participants",
        json={
            "name": "陈思琪",
            "email": "siqi.chen@e2e.local",
            "role_title": "算法架构师",
            "department": "算法部",
            "aliases": "思琪,Sophia",
            "expertise": "Hybrid RAG,BM25,Agent",
            "organization_id": org_id,
        },
    )
    assert p2.status_code == 201, p2.text
    p2_id = p2.json()["id"]

    tpl = client.post(
        "/api/knowledge/templates",
        json={
            "name": "E2E 研发周会模板",
            "scene_type": "meeting",
            "description": "覆盖核心进展、关键决议、风险点与行动项",
            "sections_schema": [
                {"key": "progress", "title": "项目进展与技术方案"},
                {"key": "decisions", "title": "核心决议事项"},
                {"key": "risks", "title": "风险点与缓解措施"},
                {"key": "actions", "title": "行动项清单"},
            ],
            "prompt_instructions": "保留专业术语与负责人截止时间。",
            "is_default": True,
        },
    )
    assert tpl.status_code == 201, tpl.text
    tpl_id = tpl.json()["id"]

    term1 = client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": "Hybrid RAG",
            "target_term": "Hybrid Retrieval-Augmented Generation",
            "category": "AI架构",
            "aliases": "海布瑞德拉格,混合拉格",
            "description": "结合 BM25 与向量余弦相似度的混合检索增强生成引擎",
            "organization_id": org_id,
        },
    )
    assert term1.status_code == 201, term1.text

    term2 = client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": "FastAPI",
            "target_term": "FastAPI Web Framework",
            "category": "后端",
            "aliases": "发斯特API,法斯特API",
            "description": "高性能异步 Python Web 框架",
            "organization_id": org_id,
        },
    )
    assert term2.status_code == 201, term2.text

    doc = client.post(
        "/api/knowledge/documents",
        json={
            "title": "MeetingMind V2.0 架构与发布规划",
            "category": "project_doc",
            "organization_id": org_id,
            "tags": "Hybrid RAG,FastAPI,发布计划",
            "content": (
                "MeetingMind V2.0 采用 FastAPI 与 SQLite 构建本地私有化后端，"
                "使用 Hybrid RAG（BM25 + TF-IDF 余弦混合检索）覆盖项目资料、历史纪要、术语表、参会人与模板。"
                "关键风险包括外网断连时的离线降级与 SQL 注入安全防护。"
            ),
        },
    )
    assert doc.status_code == 201, doc.text

    # Also test file upload ingestion into Knowledge Base
    upload_doc = client.post(
        "/api/knowledge/documents/upload",
        files={
            "file": (
                "release_notes.md",
                "# 历史纪要归档\n\n上次评审决议：确认采用 SSE 流式问答与只读 SQL Agent。\n".encode("utf-8"),
                "text/markdown",
            )
        },
        data={
            "title": "历史架构评审纪要",
            "category": "historical_minutes",
            "organization_id": str(org_id),
            "tags": "SSE,SQL Agent,历史纪要",
        },
    )
    assert upload_doc.status_code == 201, upload_doc.text
    assert upload_doc.json()["indexed"] is True

    # 2. Create Meeting
    meeting_resp = client.post(
        "/api/meetings",
        json={
            "title": "MeetingMind V2.0 架构联调评审会",
            "scene_type": "meeting",
            "status": "in_progress",
            "language": "zh",
            "target_language": "en",
            "organization_id": org_id,
            "room_id": room_id,
            "template_id": tpl_id,
            "host_id": p1_id,
            "participant_ids": [p1_id, p2_id],
        },
    )
    assert meeting_resp.status_code == 201, meeting_resp.text
    meeting_id = meeting_resp.json()["id"]

    # 3. WAV tones yield energy intervals, not words. Verify audio playback.
    wav_resp = client.post(
        f"/api/meetings/{meeting_id}/transcripts/upload-audio",
        files={"file": ("e2e_meeting.wav", sample_wav_bytes, "audio/wav")},
        data={
            "language": "zh",
            "speaker_hints": "林致远,陈思琪",
            "replace_existing": "false",
        },
    )
    assert wav_resp.status_code == 200, wav_resp.text
    wav_data = wav_resp.json()
    assert wav_data["energy_segment_count"] == 3
    assert wav_data["segment_count"] == 0 and wav_data["status"] == "audio_only"
    assert wav_data["audio_duration_sec"] > 2.5

    audio_play = client.get(f"/api/meetings/{meeting_id}/audio")
    assert audio_play.status_code == 200
    assert audio_play.content == sample_wav_bytes

    # 4. Realtime transcript input (with filler words, misrecognized glossary aliases, decisions, risks, action items)
    rt_resp = client.post(
        f"/api/meetings/{meeting_id}/transcripts/realtime",
        json=[
            {
                "speaker_name": "林致远",
                "text": "嗯，那个，我们决定周五前完成海布瑞德拉格与发斯特API的全链路验收并发布 V2.0 正式版。",
                "language": "zh",
            },
            {
                "speaker_name": "陈思琪",
                "text": "就是说，风险点在于高并发下外网大模型超时可能导致阻塞，我负责在本周四前补充离线降级压测报告并提交给林致远审阅。",
                "language": "zh",
            },
            {
                "speaker_name": "林致远",
                "text": "好的，请陈思琪下周一前跟进 SQL Agent 防注入白名单测试与邮件通知模板确认。",
                "language": "zh",
            },
        ],
    )
    assert rt_resp.status_code == 200, rt_resp.text
    assert len(rt_resp.json()) == 3

    # Also test WebSocket realtime write & heartbeat
    with client.websocket_connect(f"/ws/meetings/{meeting_id}/transcript") as ws:
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

        ws.send_json(
            {
                "type": "transcript",
                "speaker_name": "陈思琪",
                "text": "决议通过：同意将 Hybrid RAG 索引重建接入文档上传钩子。",
                "language": "zh",
            }
        )
        broadcast = ws.receive_json()
        assert broadcast["type"] == "transcript"
        assert "Hybrid RAG" in broadcast["segment"]["text"]

    # Export check (SRT/TXT/JSON)
    for fmt in ("srt", "txt", "json"):
        exp = client.get(f"/api/meetings/{meeting_id}/transcripts/export", params={"format": fmt})
        assert exp.status_code == 200
        assert len(exp.text.strip()) > 0

    # 5. Tool 1: Organize transcript
    org_tr = client.post(f"/api/agent/meetings/{meeting_id}/organize-transcript")
    assert org_tr.status_code == 200, org_tr.text
    org_tr_data = org_tr.json()
    assert org_tr_data["updated_count"] >= 1
    assert len(org_tr_data["segments"]) >= 4
    assert all(seg["cleaned_text"] for seg in org_tr_data["segments"])

    # 6. Tool 3: Terminology correction (must fix 海布瑞德拉格 -> Hybrid RAG, 发斯特API -> FastAPI)
    term_corr = client.post(f"/api/agent/meetings/{meeting_id}/correct-terminology")
    assert term_corr.status_code == 200, term_corr.text
    term_data = term_corr.json()
    assert term_data["corrected_count"] >= 2
    all_cleaned = "\n".join(s.get("cleaned_text") or s["text"] for s in term_data["segments"])
    assert "Hybrid RAG" in all_cleaned
    assert "FastAPI" in all_cleaned

    # 7. Tool 7: Bilingual translation & polish
    trans_resp = client.post(
        f"/api/agent/meetings/{meeting_id}/translate",
        json={"target_language": "en", "include_minutes": False, "polish": True},
    )
    assert trans_resp.status_code == 200, trans_resp.text
    trans_data = trans_resp.json()
    assert trans_data["translated_count"] >= 4
    assert all(s.get("translated_text") for s in trans_data["segments"])

    # 8. Hybrid RAG Search across 5 knowledge sources
    rag_resp = client.post(
        "/api/knowledge/search",
        json={
            "query": "Hybrid RAG FastAPI 架构发布与风险",
            "organization_id": org_id,
            "top_k": 10,
        },
    )
    assert rag_resp.status_code == 200, rag_resp.text
    rag_data = rag_resp.json()
    assert rag_data["total"] >= 3
    hit_types = {h["source_type"] for h in rag_data["hits"]}
    assert "project_doc" in hit_types or "glossary" in hit_types

    # 9. Tool 5: One-click Minutes Generation Agent Pipeline
    gen_resp = client.post(
        f"/api/agent/meetings/{meeting_id}/generate-minutes",
        json={"template_id": tpl_id, "extract_actions": True},
    )
    assert gen_resp.status_code == 200, gen_resp.text
    gen_data = gen_resp.json()
    minutes_v1 = gen_data["minutes"]
    assert minutes_v1["current_version"] == 1
    assert len(minutes_v1["summary"]) > 10
    assert len(minutes_v1["markdown_content"]) > 50
    assert len(gen_data["tool_traces"]) >= 4
    assert gen_data["run_log"]["status"] == "completed"

    # Also translate minutes markdown
    trans_min = client.post(
        f"/api/agent/meetings/{meeting_id}/translate",
        json={"target_language": "en", "include_minutes": True, "include_transcripts": False},
    )
    assert trans_min.status_code == 200, trans_min.text
    assert trans_min.json()["translated_markdown"]

    # 10. Manual edit minutes -> creates v2, then Diff (v1 vs v2), then Rollback to v1 (creates v3)
    v2_markdown = minutes_v1["markdown_content"] + "\n\n## 人工补充结论\n- 全体参会人确认周四完成最终联调签字。\n"
    edit_resp = client.put(
        f"/api/agent/meetings/{meeting_id}/minutes",
        json={
            "summary": minutes_v1["summary"] + "（人工审核补充：确认周四签字发布）",
            "markdown_content": v2_markdown,
            "status": "reviewed",
            "change_note": "人工补充签字发布节点",
            "created_by": "林致远",
        },
    )
    assert edit_resp.status_code == 200, edit_resp.text
    assert edit_resp.json()["current_version"] == 2
    assert edit_resp.json()["status"] == "reviewed"

    versions_resp = client.get(f"/api/agent/meetings/{meeting_id}/minutes/versions")
    assert versions_resp.status_code == 200
    versions = versions_resp.json()
    assert len(versions) == 2
    assert {v["version_number"] for v in versions} == {1, 2}

    diff_resp = client.get(
        f"/api/agent/meetings/{meeting_id}/minutes/versions/diff",
        params={"v1": 1, "v2": 2},
    )
    assert diff_resp.status_code == 200, diff_resp.text
    diff_data = diff_resp.json()
    assert diff_data["v1"] == 1
    assert diff_data["v2"] == 2
    assert "人工补充结论" in diff_data["unified_diff"]

    rollback_resp = client.post(
        f"/api/agent/meetings/{meeting_id}/minutes/versions/1/rollback",
        json={"change_note": "验证回滚到 v1"},
    )
    assert rollback_resp.status_code == 200, rollback_resp.text
    rolled = rollback_resp.json()
    assert rolled["current_version"] == 3
    assert "人工补充结论" not in rolled["markdown_content"]

    # 11. Tool 6: Extract Action Items & Batch Confirm
    extract_resp = client.post(f"/api/agent/meetings/{meeting_id}/extract-action-items")
    assert extract_resp.status_code == 200, extract_resp.text
    items = extract_resp.json()["action_items"]
    assert len(items) >= 1

    item_ids = [it["id"] for it in items]
    confirm_resp = client.post(
        "/api/action-items/batch-confirm",
        json={"ids": item_ids, "status": "confirmed"},
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    assert confirm_resp.json()["updated_count"] == len(item_ids)
    assert all(it["status"] == "confirmed" for it in confirm_resp.json()["items"])

    # 12. Tool 2: Read-Only SQL Agent + SQL Injection Blocking
    sql_ok = client.post(
        "/api/agent/sql-query",
        json={"question": "统计当前各状态待办事项数量", "meeting_id": meeting_id},
    )
    assert sql_ok.status_code == 200, sql_ok.text
    sql_data = sql_ok.json()
    assert sql_data["sql"].strip().upper().startswith(("SELECT", "WITH"))
    assert sql_data["row_count"] >= 1
    assert len(sql_data["columns"]) >= 1

    # Injection / write operations MUST be rejected with HTTP 400
    for malicious in (
        "DROP TABLE meetings;",
        "DELETE FROM action_items WHERE 1=1",
        "UPDATE meetings SET status='archived';",
        "PRAGMA table_info(meetings)",
        "ATTACH DATABASE 'evil.db' AS evil",
        "SELECT * FROM meetings; DROP TABLE users;",
    ):
        bad_sql = client.post("/api/agent/sql-query", json={"question": malicious})
        assert bad_sql.status_code == 400, f"Expected 400 for malicious query {malicious!r}, got {bad_sql.status_code}"

    # 13. Tool 8: SSE Streaming Meeting Q&A (RAG + SQL + Transcript citations)
    with client.stream(
        "POST",
        f"/api/agent/meetings/{meeting_id}/qa/stream",
        json={"question": "总结本次会议的核心决议、风险点，并统计待办事项数量"},
    ) as sse_resp:
        assert sse_resp.status_code == 200
        assert "text/event-stream" in sse_resp.headers.get("content-type", "")
        raw_sse = sse_resp.read().decode("utf-8")

    sse_events = _parse_sse_events(raw_sse)
    event_types = [e["event"] for e in sse_events]
    assert "trace" in event_types
    assert "token" in event_types
    assert "done" in event_types
    full_answer = "".join(
        e["data"].get("token", "") if isinstance(e["data"], dict) else str(e["data"])
        for e in sse_events
        if e["event"] == "token"
    )
    assert len(full_answer.strip()) > 20

    # 14. Tool 9: Follow-Up Email Draft Generation & Listing
    email_resp = client.post(
        f"/api/agent/meetings/{meeting_id}/email-draft",
        json={"language": "bilingual"},
    )
    assert email_resp.status_code == 200, email_resp.text
    draft = email_resp.json()
    assert draft["meeting_id"] == meeting_id
    assert "zhiyuan.lin@e2e.local" in draft["recipients"]
    assert "siqi.chen@e2e.local" in draft["recipients"]
    assert len(draft["body_markdown"]) > 40

    drafts_list = client.get(f"/api/agent/meetings/{meeting_id}/email-drafts")
    assert drafts_list.status_code == 200
    assert len(drafts_list.json()) >= 1

    # 15. Agent Run Logs, Prompt Library & Admin Listings / Dashboard Verification
    runs = client.get(f"/api/agent/meetings/{meeting_id}/runs")
    assert runs.status_code == 200
    assert len(runs.json()) >= 4

    prompts = client.get("/api/agent/prompts")
    assert prompts.status_code == 200
    assert prompts.json()["total"] >= 9

    admin_minutes = client.get("/api/admin/minutes", params={"meeting_id": meeting_id})
    assert admin_minutes.status_code == 200
    assert len(admin_minutes.json()) == 1
    assert admin_minutes.json()[0]["current_version"] == 3

    admin_actions = client.get("/api/action-items", params={"meeting_id": meeting_id, "status": "confirmed"})
    assert admin_actions.status_code == 200
    assert len(admin_actions.json()) == len(item_ids)

    dash = client.get("/api/admin/dashboard")
    assert dash.status_code == 200
    dash_data = dash.json()
    assert dash_data["organizations_count"] >= 1
    assert dash_data["rooms_count"] >= 1
    assert dash_data["participants_count"] >= 2
    assert dash_data["meetings_count"] >= 1
    assert dash_data["minutes_count"] >= 1
    assert dash_data["action_items_count"] >= len(item_ids)
    assert dash_data["knowledge_documents_count"] >= 2
    assert dash_data["glossary_terms_count"] >= 2
    assert dash_data["agent_runs_count"] >= 4


def test_seeded_demo_workspace_cross_module_smoke(seeded_client: TestClient) -> None:
    """Verify the pre-populated 6-meeting demo dataset works end-to-end across all v2.0 modules."""
    meetings = seeded_client.get("/api/meetings").json()
    assert len(meetings) >= 6
    first_id = meetings[0]["id"]

    # Verify EN->ZH international meeting exists with reverse Chinese translations
    en_meetings = [m for m in meetings if m.get("language") == "en" and m.get("target_language") == "zh"]
    assert len(en_meetings) >= 1
    en_segs = seeded_client.get(f"/api/meetings/{en_meetings[0]['id']}/transcripts").json()
    assert len(en_segs) >= 4
    assert any(s.get("translated_text") for s in en_segs)

    # Verify >=2 seeded meetings carry real playable WAV recordings
    audio_meetings = [m for m in meetings if m.get("audio_file_path")]
    assert len(audio_meetings) >= 2
    for am in audio_meetings[:3]:
        r_aud = seeded_client.get(f"/api/meetings/{am['id']}/audio")
        assert r_aud.status_code == 200
        assert "audio/wav" in r_aud.headers.get("content-type", "")
        assert r_aud.content[:4] == b"RIFF"

    # Detail aggregation
    detail = seeded_client.get(f"/api/meetings/{first_id}")
    assert detail.status_code == 200
    assert detail.json()["transcript_count"] >= 1

    # Knowledge stats (v2 insights) & reindex & 5-source RAG search (full_content_preview & meeting_id)
    stats = seeded_client.get("/api/knowledge/stats")
    assert stats.status_code == 200
    stats_data = stats.json()
    assert isinstance(stats_data.get("hot_tags"), list)
    assert isinstance(stats_data.get("glossary_by_category"), list)
    assert isinstance(stats_data.get("template_by_scene"), list)
    assert stats_data.get("avg_chunk_length", 0) > 0
    assert stats_data.get("scoring_mode") in ("hybrid_bm25_tfidf", "hybrid_bm25_tfidf_embedding")

    reindex = seeded_client.post("/api/knowledge/reindex")
    assert reindex.status_code == 200

    search = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "Hybrid RAG BM25 纪要 医学影像", "top_k": 12},
    )
    assert search.status_code == 200
    hits = search.json()["hits"]
    assert len(hits) >= 3
    assert all("full_content_preview" in h for h in hits)
    hist_hits = [h for h in hits if h["source_type"] == "historical_minutes"]
    if hist_hits:
        assert any(h.get("metadata", {}).get("meeting_id") is not None for h in hist_hits)

    # SQL Agent examples & execution over seeded DB
    ex_resp = seeded_client.get("/api/agent/sql-examples")
    assert ex_resp.status_code == 200
    examples = ex_resp.json()["examples"]
    assert len(examples) >= 6
    for ex in examples[:4]:
        sql_res = seeded_client.post("/api/agent/sql-query", json={"question": ex["question"]})
        assert sql_res.status_code == 200, f"SQL example failed: {ex['question']} -> {sql_res.text}"
        assert sql_res.json()["sql"].strip().upper().startswith(("SELECT", "WITH"))

    # Minutes versions & HTML/MD report export on seeded meeting
    versions = seeded_client.get(f"/api/agent/meetings/{first_id}/minutes/versions")
    assert versions.status_code == 200
    assert len(versions.json()) >= 1

    md_exp = seeded_client.get(
        f"/api/agent/meetings/{first_id}/minutes/export", params={"format": "md"}
    )
    assert md_exp.status_code == 200
    assert "text/markdown" in md_exp.headers.get("content-type", "")
    assert "#" in md_exp.text

    html_exp = seeded_client.get(
        f"/api/agent/meetings/{first_id}/minutes/export", params={"format": "html"}
    )
    assert html_exp.status_code == 200
    assert "text/html" in html_exp.headers.get("content-type", "")
    assert "@media print" in html_exp.text
    assert "<html" in html_exp.text.lower()


def test_round2_new_capabilities_closed_loop(seeded_client: TestClient) -> None:
    """End-to-end test covering Round 2 upgrades: sample-audio, import-text, stats,
    glossary suggest, test-connection, HTML/MD export, analytics, and demo reset."""
    # Create a dedicated meeting for testing new transcription + glossary + export flows
    m_resp = seeded_client.post(
        "/api/meetings",
        json={
            "title": "Round2 网关与安全架构专场评审",
            "scene_type": "meeting",
            "language": "zh",
            "target_language": "en",
        },
    )
    assert m_resp.status_code == 201
    mid = m_resp.json()["id"]

    # 1. Sample WAV download -> re-upload to verify real 3-segment energy VAD loop
    sample_wav = seeded_client.get(f"/api/meetings/{mid}/transcripts/sample-audio")
    assert sample_wav.status_code == 200
    assert "audio/wav" in sample_wav.headers.get("content-type", "")
    assert sample_wav.content[:4] == b"RIFF"

    upload_r = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("meeting_sample.wav", sample_wav.content, "audio/wav")},
        data={"language": "zh", "replace_existing": "true"},
    )
    assert upload_r.status_code == 200, upload_r.text
    assert upload_r.json()["energy_segment_count"] == 3
    assert upload_r.json()["segments"] == []

    # 2. Batch dialogue text import with auto_translate=True
    raw_dialogue = (
        "[00:05] 架构师张伟：本次评审重点讨论 ZeroTrustMesh 与 EnvoyXDS 在多云网关中的灰度策略。\n"
        "[00:22] 安全负责人李娜：建议对 ZeroTrustMesh 启用 mTLS 双向认证，并由张伟周五前提交压测报告。\n"
        "产品经理王敏：决议通过，下周启动 ZeroTrustMesh 与 EnvoyXDS 的全链路压测。"
    )
    imp_r = seeded_client.post(
        f"/api/meetings/{mid}/transcripts/import-text",
        json={
            "raw_text": raw_dialogue,
            "language": "zh",
            "replace_existing": False,
            "auto_translate": True,
        },
    )
    assert imp_r.status_code == 200, imp_r.text
    imported = imp_r.json()
    assert len(imported) == 3
    assert all(seg.get("translated_text") for seg in imported)

    # 3. Speaker statistics & duration distribution
    stats_r = seeded_client.get(f"/api/meetings/{mid}/transcripts/stats")
    assert stats_r.status_code == 200, stats_r.text
    st = stats_r.json()
    assert st["total_segments"] == len(imported) == 3
    assert st["total_duration_sec"] > 0
    assert len(st["speakers"]) >= 3
    ratios = [sp["duration_ratio"] for sp in st["speakers"]]
    assert all(0.0 <= r <= 1.0 for r in ratios)
    assert sum(ratios) > 0.9

    # 4. Smart glossary mining -> one-click enroll -> verify deduplication on second scan
    sug_r = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"meeting_id": mid, "limit": 10},
    )
    assert sug_r.status_code == 200, sug_r.text
    sug_data = sug_r.json()
    assert sug_data["meeting_id"] == mid
    assert sug_data["analyzed_chars"] > 50
    terms_found = [s["source_term"] for s in sug_data["suggestions"]]
    assert "ZeroTrustMesh" in terms_found or "EnvoyXDS" in terms_found

    target_term_obj = sug_data["suggestions"][0]
    add_g = seeded_client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": target_term_obj["source_term"],
            "target_term": target_term_obj.get("suggested_target_term") or target_term_obj["source_term"],
            "category": target_term_obj.get("category") or "技术架构",
            "aliases": target_term_obj.get("suggested_aliases") or "",
        },
    )
    assert add_g.status_code == 201

    sug_r2 = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"meeting_id": mid, "limit": 10},
    )
    assert sug_r2.status_code == 200
    terms_after = [s["source_term"] for s in sug_r2.json()["suggestions"]]
    assert target_term_obj["source_term"] not in terms_after

    # 5. Generate minutes & export printable HTML report
    gen_r = seeded_client.post(f"/api/agent/meetings/{mid}/generate-minutes", json={})
    assert gen_r.status_code == 200, gen_r.text

    html_r = seeded_client.get(
        f"/api/agent/meetings/{mid}/minutes/export", params={"format": "html"}
    )
    assert html_r.status_code == 200
    assert "Round2 网关与安全架构专场评审" in html_r.text
    assert "@media print" in html_r.text

    # 6. LLM connection test: offline fallback + graceful failure on unreachable external endpoint
    conn_offline = seeded_client.post("/api/agent/test-connection", json={})
    assert conn_offline.status_code == 200, conn_offline.text
    c_off = conn_offline.json()
    assert c_off["ok"] is True
    assert c_off["mode"] == "offline_fallback"

    conn_bad = seeded_client.post(
        "/api/agent/test-connection",
        json={
            "llm_base_url": "http://127.0.0.1:1/v1",
            "llm_api_key": "sk-invalid-test",
            "llm_model": "gpt-4o-mini",
        },
    )
    assert conn_bad.status_code == 200, conn_bad.text
    c_bad = conn_bad.json()
    assert c_bad["ok"] is False
    assert c_bad["mode"] == "external_llm"
    assert c_bad["message"]

    # 7. Admin analytics & demo reset verification
    ana_r = seeded_client.get("/api/admin/analytics")
    assert ana_r.status_code == 200
    assert ana_r.json()["total_transcript_segments"] >= 30

    reset_r = seeded_client.post("/api/admin/demo/reset")
    assert reset_r.status_code == 200
    assert reset_r.json()["reset"] is True
    assert seeded_client.get(f"/api/meetings/{mid}").status_code == 404


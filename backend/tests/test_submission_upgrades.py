"""Comprehensive integration tests for live audio, tool calling, PDF/DOCX ingest, and exports."""

from __future__ import annotations

import io
import json
import math
import struct
import wave
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.core.config import BACKEND_DIR
from app.models.entities import Meeting
from app.services import agent_service, asr_service, llm_service as llm_mod, transcription_service
from app.services.asr_service import Recognition
from app.services.llm_service import LLMConfig, llm_service
from tests.conftest import generate_wav_bytes


def _generate_silent_wav_bytes(duration_sec: float = 1.5, sample_rate: int = 16000) -> bytes:
    """Create a valid 16kHz 16-bit mono PCM WAV containing pure digital silence."""
    total_frames = int(duration_sec * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * total_frames)
    return buf.getvalue()


def _parse_sse_events(body: str) -> list[tuple[str, Any]]:
    """Parse SSE event/data pairs from a text/event-stream response body."""
    events: list[tuple[str, Any]] = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if not block:
            continue
        evt_name = "message"
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event:"):
                evt_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        raw = "\n".join(data_lines)
        try:
            parsed: Any = json.loads(raw)
        except Exception:
            parsed = raw
        events.append((evt_name, parsed))
    return events


# ---------------------------------------------------------------------------
# 1. Pre-generated Demo Speech WAV Quality Checks
# ---------------------------------------------------------------------------
def test_demo_speech_wavs_are_valid_spoken_pcm() -> None:
    uploads_dir = BACKEND_DIR / "uploads"
    expected_files = [
        "demo_meeting_weekly.wav",
        "demo_meeting_classroom.wav",
        "demo_meeting_eu_ops_en.wav",
    ]
    for name in expected_files:
        wav_path = uploads_dir / name
        assert wav_path.is_file(), f"Missing demo speech WAV: {wav_path}"
        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 16000
            nframes = wf.getnframes()
            duration = nframes / wf.getframerate()
            assert duration > 5.0, f"{name} duration too short: {duration:.2f}s"
            raw = wf.readframes(min(nframes, 16000 * 10))
            samples = struct.unpack(f"<{len(raw) // 2}h", raw)
            rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))
            assert rms > 100.0, f"{name} appears silent (RMS={rms:.1f})"


# ---------------------------------------------------------------------------
# 2. Live Audio Chunk & Standalone Voice Snippet ASR Endpoints
# ---------------------------------------------------------------------------
def test_live_audio_chunk_and_voice_snippet_endpoints(
    client: TestClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_resp = client.post(
        "/api/meetings",
        json={"title": "准实时语音同传测试会议", "scene_type": "meeting", "language": "zh", "target_language": "en"},
    )
    assert create_resp.status_code == 201
    meeting_id = create_resp.json()["id"]

    # Preset an existing main recording path to verify live-chunk does NOT overwrite it.
    meeting = db_session.get(Meeting, meeting_id)
    assert meeting is not None
    meeting.audio_file_path = "existing_master_recording.wav"
    db_session.commit()

    def _fake_recognize(*args: Any, **kwargs: Any) -> Recognition:
        return Recognition(
            engine="faster_whisper",
            status="transcribed",
            detail="识别成功",
            segments=[
                {
                    "text": "测试准实时语音同传分片识别",
                    "start_time": 0.0,
                    "end_time": 1.6,
                    "language": "zh",
                    "confidence": 0.94,
                }
            ],
            duration=1.6,
        )

    monkeypatch.setattr(asr_service, "recognize", _fake_recognize)
    monkeypatch.setattr(transcription_service, "recognize", _fake_recognize)

    voiced_wav = generate_wav_bytes(duration_sec=2.0)
    resp = client.post(
        f"/api/meetings/{meeting_id}/transcripts/live-chunk",
        files={"file": ("chunk1.wav", voiced_wav, "audio/wav")},
        data={"speaker_name": "张磊", "language": "zh", "auto_translate": "true"},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["status"] == "transcribed"
    assert len(payload["segments"]) == 1
    assert payload["segments"][0]["source"] == "live_mic"
    assert payload["segments"][0]["speaker_name"] == "张磊"
    assert "测试准实时语音同传分片识别" in payload["segments"][0]["text"]

    # Main meeting recording path must remain untouched.
    db_session.expire_all()
    refreshed = db_session.get(Meeting, meeting_id)
    assert refreshed is not None
    assert refreshed.audio_file_path == "existing_master_recording.wav"

    # Pure silence chunk should be skipped cleanly without adding segments.
    silent_wav = _generate_silent_wav_bytes(duration_sec=1.5)
    silent_resp = client.post(
        f"/api/meetings/{meeting_id}/transcripts/live-chunk",
        files={"file": ("silence.wav", silent_wav, "audio/wav")},
        data={"speaker_name": "张磊", "language": "zh"},
    )
    assert silent_resp.status_code == 200, silent_resp.text
    silent_data = silent_resp.json()
    assert silent_data["status"] == "no_speech"
    assert silent_data["segments"] == []

    # Standalone Voice Q&A snippet transcription endpoint.
    snippet_resp = client.post(
        "/api/asr/transcribe-snippet",
        files={"file": ("question.wav", voiced_wav, "audio/wav")},
        data={"language": "zh"},
    )
    assert snippet_resp.status_code == 200, snippet_resp.text
    snippet_data = snippet_resp.json()
    assert snippet_data["status"] == "transcribed"
    assert "测试准实时语音同传分片识别" in snippet_data["text"]


# ---------------------------------------------------------------------------
# 3. Batch Speaker Replacement & Merge-Next Segment Endpoints
# ---------------------------------------------------------------------------
def test_batch_speaker_replace_and_merge_next(client: TestClient) -> None:
    m_resp = client.post("/api/meetings", json={"title": "转写批量校对测试", "scene_type": "meeting"})
    assert m_resp.status_code == 201
    meeting_id = m_resp.json()["id"]

    r1 = client.post(
        f"/api/meetings/{meeting_id}/transcripts/realtime",
        json={"speaker_name": "说话人A", "text": "大家好，我们先同步第一部分进度", "start_time": 0.0, "end_time": 4.0},
    )
    r2 = client.post(
        f"/api/meetings/{meeting_id}/transcripts/realtime",
        json={"speaker_name": "说话人A", "text": "后端接口已经联调完成", "start_time": 4.5, "end_time": 9.0},
    )
    assert r1.status_code in (200, 201) and r2.status_code in (200, 201)
    seg1_id = r1.json()[0]["id"]

    batch_resp = client.post(
        f"/api/meetings/{meeting_id}/transcripts/batch-speaker",
        json={"from_speaker": "说话人A", "to_speaker": "张磊"},
    )
    assert batch_resp.status_code == 200, batch_resp.text
    batch_data = batch_resp.json()
    assert batch_data["updated_count"] == 2
    assert all(seg["speaker_name"] == "张磊" for seg in batch_data["segments"])

    merge_resp = client.post(f"/api/meetings/{meeting_id}/transcripts/{seg1_id}/merge-next")
    assert merge_resp.status_code == 200, merge_resp.text
    merged_list = merge_resp.json()
    assert len(merged_list) == 1
    assert "先同步第一部分进度" in merged_list[0]["text"]
    assert "后端接口已经联调完成" in merged_list[0]["text"]
    assert merged_list[0]["end_time"] >= 9.0


# ---------------------------------------------------------------------------
# 4. External LLM Prompts Wiring + Function-Calling QA Loop
# ---------------------------------------------------------------------------
def test_llm_prompts_and_function_calling_voice_qa(
    seeded_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meetings = seeded_client.get("/api/meetings").json()
    meeting_id = meetings[0]["id"]

    fake_cfg = LLMConfig(api_key="sk-test-fake-key", base_url="https://mock.llm.local/v1", model="mock-gpt")
    monkeypatch.setattr(llm_mod, "get_llm_config", lambda db=None: fake_cfg)
    monkeypatch.setattr(agent_service, "get_llm_config", lambda db=None: fake_cfg)

    seen_prompts: list[str] = []

    def _fake_chat_sync(messages: list[dict[str, str]], *args: Any, **kwargs: Any) -> str:
        joined = "\n".join(m.get("content", "") for m in messages)
        seen_prompts.append(joined)
        if "术语" in joined and "corrected_text" in joined:
            return json.dumps(
                {
                    "corrected_text": "我们采用 Hybrid RAG 混合检索方案。",
                    "corrections": [{"before": "混合检索", "after": "Hybrid RAG", "term": "Hybrid RAG"}],
                },
                ensure_ascii=False,
            )
        return "整理后的清晰书面语发言内容。"

    monkeypatch.setattr(llm_service, "chat_completion_sync", _fake_chat_sync)

    org_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/organize-transcript")
    assert org_resp.status_code == 200, org_resp.text
    assert any("整理" in p or "口语" in p for p in seen_prompts)

    term_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/correct-terminology")
    assert term_resp.status_code == 200, term_resp.text
    assert any("术语" in p for p in seen_prompts)

    # Test real LLM Function-Calling round-trip inside stream_voice_qa.
    call_counter = {"n": 0}

    def _fake_chat_with_tools(messages: list[dict[str, Any]], tools: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        call_counter["n"] += 1
        if call_counter["n"] == 1:
            return {
                "tool_calls": [
                    {
                        "id": "call_fc_1",
                        "name": "retrieve_knowledge",
                        "arguments": {"query": "Hybrid RAG", "top_k": 3},
                    }
                ],
                "content": "",
                "raw_message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_fc_1",
                            "type": "function",
                            "function": {
                                "name": "retrieve_knowledge",
                                "arguments": json.dumps({"query": "Hybrid RAG", "top_k": 3}),
                            },
                        }
                    ],
                },
            }
        return {"tool_calls": [], "content": "工具检索已完成，下面汇总回答。", "raw_message": {"role": "assistant", "content": "done"}}

    async def _fake_stream_chat(*args: Any, **kwargs: Any):
        for piece in ("根据工具调用检索到的知识库，", "Hybrid RAG 采用 BM25 与向量混合排序。"):
            yield piece

    monkeypatch.setattr(llm_service, "chat_with_tools", _fake_chat_with_tools)
    monkeypatch.setattr(llm_service, "stream_chat", _fake_stream_chat)

    qa_resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/qa/stream",
        json={"question": "请结合知识库解释一下 Hybrid RAG 的实现方案"},
    )
    assert qa_resp.status_code == 200, qa_resp.text
    events = _parse_sse_events(qa_resp.text)
    trace_events = [data for evt, data in events if evt == "trace" and isinstance(data, dict)]
    trace_tools = [t.get("tool") for t in trace_events]
    tokens = "".join(
        data.get("token", "") for evt, data in events if evt == "token" and isinstance(data, dict)
    )
    assert any(
        "[LLM Function-Calling]" in str(t.get("summary") or "")
        or (isinstance(t.get("detail"), dict) and t["detail"].get("mode") == "function_calling")
        for t in trace_events
    )
    assert "retrieve_knowledge" in trace_tools
    assert "Hybrid RAG" in tokens


# ---------------------------------------------------------------------------
# 5. SSE Minutes Pipeline Streaming & Idempotent Archival Deduplication
# ---------------------------------------------------------------------------
def test_sse_minutes_pipeline_and_archive_dedup(seeded_client: TestClient, db_session) -> None:
    meetings = seeded_client.get("/api/meetings").json()
    demo_audio_meetings = [m for m in meetings if str(m.get("audio_file_path") or "").endswith(".wav")]
    assert len(demo_audio_meetings) >= 3
    assert all(float(m.get("audio_duration_sec") or 0) > 20.0 for m in demo_audio_meetings)
    meeting_id = meetings[0]["id"]

    stream_resp = seeded_client.post(f"/api/agent/meetings/{meeting_id}/generate-minutes/stream", json={})
    assert stream_resp.status_code == 200, stream_resp.text
    assert "text/event-stream" in stream_resp.headers.get("content-type", "")

    events = _parse_sse_events(stream_resp.text)
    step_events = [data for evt, data in events if evt == "step" and isinstance(data, dict)]
    result_events = [data for evt, data in events if evt == "result" and isinstance(data, dict)]
    done_events = [data for evt, data in events if evt == "done"]

    step_indices = {e.get("step_index") for e in step_events}
    assert {0, 1, 2, 3, 4}.issubset(step_indices), f"Expected all 5 steps in SSE, got {step_indices}"
    assert len(result_events) == 1
    assert result_events[0]["minutes"]["meeting_id"] == meeting_id
    assert len(done_events) == 1

    # Idempotent archival into knowledge_documents without RAG double-indexing.
    arch1 = seeded_client.post(f"/api/agent/meetings/{meeting_id}/minutes/archive-to-knowledge")
    assert arch1.status_code == 200, arch1.text
    doc1 = arch1.json()
    assert doc1["category"] == "historical_minutes"
    assert doc1["meeting_id"] == meeting_id

    arch2 = seeded_client.post(f"/api/agent/meetings/{meeting_id}/minutes/archive-to-knowledge")
    assert arch2.status_code == 200, arch2.text
    doc2 = arch2.json()
    assert doc2["id"] == doc1["id"]

    # Ensure RAG index has only one historical_minutes document entry for this meeting_id.
    rag_resp = seeded_client.post(
        "/api/knowledge/search",
        json={"query": doc1["title"], "categories": ["historical_minutes"], "top_k": 20},
    )
    assert rag_resp.status_code == 200, rag_resp.text
    rag_res = rag_resp.json()
    hits_for_meeting = [
        h for h in rag_res["results"] if (h.get("metadata") or {}).get("meeting_id") == meeting_id
    ]
    source_ids = {h["source_id"] for h in hits_for_meeting}
    assert len(source_ids) == 1, f"Duplicate RAG index entries for archived meeting {meeting_id}: {source_ids}"


# ---------------------------------------------------------------------------
# 6. Email Draft Full Lifecycle (Generate, Edit PUT, Export .eml, Delete)
# ---------------------------------------------------------------------------
def test_email_draft_edit_export_eml_and_delete(seeded_client: TestClient) -> None:
    meeting_id = seeded_client.get("/api/meetings").json()[0]["id"]

    gen_resp = seeded_client.post(
        f"/api/agent/meetings/{meeting_id}/email-draft",
        json={"language": "zh", "custom_note": "请重点核对周五前的关键里程碑"},
    )
    assert gen_resp.status_code == 200, gen_resp.text
    draft = gen_resp.json()
    draft_id = draft["id"]
    assert "周五前的关键里程碑" in draft["body_markdown"]

    put_resp = seeded_client.put(
        f"/api/agent/meetings/{meeting_id}/email-drafts/{draft_id}",
        json={
            "recipients": "lead@meetingmind.ai, qa@meetingmind.ai",
            "subject": "【修订版】会议跟进纪要",
            "body_markdown": "### 更新摘要\n\n已确认所有交付时间。",
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    updated = put_resp.json()
    assert updated["subject"] == "【修订版】会议跟进纪要"
    assert "lead@meetingmind.ai" in updated["recipients"]

    eml_resp = seeded_client.get(f"/api/agent/meetings/{meeting_id}/email-drafts/{draft_id}/export-eml")
    assert eml_resp.status_code == 200, eml_resp.text
    assert "message/rfc822" in eml_resp.headers.get("content-type", "")
    assert "X-Unsent: 1" in eml_resp.text
    assert "multipart/alternative" in eml_resp.text

    del_resp = seeded_client.delete(f"/api/agent/meetings/{meeting_id}/email-drafts/{draft_id}")
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json()["deleted"] is True


# ---------------------------------------------------------------------------
# 7. Real Binary PDF Knowledge Upload & RAG Search
# ---------------------------------------------------------------------------
def test_real_binary_pdf_upload_and_search(client: TestClient) -> None:
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "MeetingMind PDF Hybrid RAG Verification Spec 2026")
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    up_resp = client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("architecture_spec.pdf", pdf_bytes, "application/pdf")},
        data={"category": "project_doc", "title": "系统架构验收白皮书"},
    )
    assert up_resp.status_code == 201, up_resp.text
    uploaded = up_resp.json()
    assert "Hybrid RAG Verification Spec 2026" in uploaded["content"]

    search_resp = client.post(
        "/api/knowledge/search",
        json={"query": "Hybrid RAG Verification Spec 2026", "categories": ["project_doc"], "top_k": 5},
    )
    assert search_resp.status_code == 200, search_resp.text
    results = search_resp.json()["results"]
    assert any(r["source_id"] == uploaded["id"] for r in results)


# ---------------------------------------------------------------------------
# 8. Agent Tool Schemas & Multi-Target Connectivity Probing
# ---------------------------------------------------------------------------
def test_agent_tools_schema_and_multitarget_connectivity(client: TestClient) -> None:
    tools_resp = client.get("/api/agent/tools")
    assert tools_resp.status_code == 200
    tools_data = tools_resp.json()
    assert tools_data["total"] == 9
    assert len(tools_data["tools"]) == 9

    for target, expected_mode in (
        ("llm", "offline_fallback"),
        ("embedding", "hybrid_bm25_tfidf"),
        ("asr", "local"),
    ):
        probe = client.post("/api/agent/test-connection", json={"target": target})
        assert probe.status_code == 200, probe.text
        data = probe.json()
        assert "ok" in data and "mode" in data
        assert expected_mode in data["mode"]


# ---------------------------------------------------------------------------
# 9. Admin Integrity: Multi-Hop Org Cycle, Room Conflict 409 & Global Audit
# ---------------------------------------------------------------------------
def test_admin_org_cycle_room_conflict_and_agent_runs_audit(seeded_client: TestClient) -> None:
    # Multi-hop organization cycle protection: A -> B -> C, then A.parent = C must fail with 400.
    org_a = seeded_client.post("/api/admin/organizations", json={"name": "测试总部A", "code": "CYC-A"}).json()
    org_b = seeded_client.post(
        "/api/admin/organizations", json={"name": "测试分部B", "code": "CYC-B", "parent_id": org_a["id"]}
    ).json()
    org_c = seeded_client.post(
        "/api/admin/organizations", json={"name": "测试小组C", "code": "CYC-C", "parent_id": org_b["id"]}
    ).json()

    cycle_resp = seeded_client.put(
        f"/api/admin/organizations/{org_a['id']}",
        json={"parent_id": org_c["id"]},
    )
    assert cycle_resp.status_code == 400
    assert "循环" in cycle_resp.json()["detail"]

    # Room schedule conflict check + HTTP 409 enforcement + force_schedule override.
    room = seeded_client.post(
        "/api/admin/rooms",
        json={"name": "冲突检测专用会议室", "location": "9F", "capacity": 10, "status": "available"},
    ).json()
    m1 = seeded_client.post(
        "/api/meetings",
        json={
            "title": "排期占位会议",
            "room_id": room["id"],
            "scheduled_start": "2027-03-10T10:00:00Z",
            "scheduled_end": "2027-03-10T11:30:00Z",
        },
    )
    assert m1.status_code == 201, m1.text

    check_resp = seeded_client.get(
        "/api/admin/rooms/check-conflict",
        params={
            "room_id": room["id"],
            "scheduled_start": "2027-03-10T10:30:00Z",
            "duration_min": 90,
        },
    )
    assert check_resp.status_code == 200, check_resp.text
    assert check_resp.json()["conflict"] is True

    m2_conflict = seeded_client.post(
        "/api/meetings",
        json={
            "title": "重叠会议（应冲突）",
            "room_id": room["id"],
            "scheduled_start": "2027-03-10T10:30:00Z",
            "scheduled_end": "2027-03-10T12:00:00Z",
        },
    )
    assert m2_conflict.status_code == 409

    m2_forced = seeded_client.post(
        "/api/meetings",
        json={
            "title": "重叠会议（强制预约）",
            "room_id": room["id"],
            "scheduled_start": "2027-03-10T10:30:00Z",
            "scheduled_end": "2027-03-10T12:00:00Z",
            "force_schedule": True,
        },
    )
    assert m2_forced.status_code == 201, m2_forced.text

    # Global Agent Run Audit log endpoint.
    runs_resp = seeded_client.get("/api/admin/agent-runs", params={"limit": 20})
    assert runs_resp.status_code == 200, runs_resp.text
    runs = runs_resp.json()
    assert isinstance(runs, list)
    assert len(runs) >= 1
    assert "meeting_title" in runs[0]

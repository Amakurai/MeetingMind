"""End-to-end PyQt6 + Fluent Design GUI & API integration tests backed by a live FastAPI loopback server."""

from __future__ import annotations

import socket
import sys
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import app.main as app_main
from app.core.database import get_db
from app.seed.seed_data import seed_demo_data


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def live_pyqt_server(test_db_env: dict[str, Any]) -> Generator[str, None, None]:
    """Run a real uvicorn FastAPI server bound to an isolated seeded SQLite DB on an ephemeral port."""
    session_factory = test_db_env["session_factory"]
    s = session_factory()
    try:
        seed_demo_data(s)
    finally:
        s.close()

    fastapi_app = app_main.create_app(serve_frontend=False)

    def _override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    fastapi_app.dependency_overrides[get_db] = _override_get_db
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(
        fastapi_app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        ws="auto",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, daemon=True, name="test-pyqt-uvicorn")
    thread.start()

    deadline = time.monotonic() + 12.0
    ready = False
    with httpx.Client(timeout=1.5, trust_env=False) as hc:
        while time.monotonic() < deadline:
            try:
                if hc.get(f"{base_url}/api/health").status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.1)
    assert ready, "Test uvicorn server failed to start within timeout"

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        fastapi_app.dependency_overrides.clear()


def test_audio_helper_pcm_wav_and_cli_flags() -> None:
    """Verify PCM->WAV wrapping, RMS calculation, and updated desktop_app CLI flags."""
    import desktop_app
    from qt_frontend.audio_helper import compute_pcm16_rms, pcm16_to_wav_bytes

    pcm = (b"\x00\x20" * 1600)  # constant non-zero amplitude
    wav = pcm16_to_wav_bytes(pcm, sample_rate=16000)
    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
    assert compute_pcm16_rms(pcm) > 1000.0
    assert compute_pcm16_rms(b"\x00\x00" * 100) == 0.0

    args_default = desktop_app.parse_args([])
    assert args_default.browser is False
    assert args_default.webview is False

    args_wv = desktop_app.parse_args(["--webview", "--port", "0"])
    assert args_wv.webview is True
    assert args_wv.port == 0

    # Single-instance window matcher must ignore browsers/Explorer showing GitHub Release tabs
    assert desktop_app._is_meetingmind_window(
        "Release MeetingMind v2.3.0 · Amakurai/MeetingMind - Microsoft Edge",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ) is False
    assert desktop_app._is_meetingmind_window(
        desktop_app.APP_WINDOW_TITLE,
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ) is False
    assert desktop_app._is_meetingmind_window(
        desktop_app.APP_WINDOW_TITLE,
        r"C:\Users\demo\Downloads\MeetingMind.exe",
    ) is True


def test_main_window_loads_meetings_navigates_and_toggles_theme(qtbot, live_pyqt_server: str) -> None:
    """Verify MeetingMindMainWindow loads seeded data across all 4 views and toggles Light/Dark theme."""
    from qfluentwidgets import isDarkTheme
    from qt_frontend.main_window import MeetingMindMainWindow

    win = MeetingMindMainWindow(live_pyqt_server, dark=False, auto_load=True)
    qtbot.addWidget(win)

    # All 4 Fluent sub-interfaces have distinct non-empty objectNames
    names = {
        win.meetings_view.objectName(),
        win.workbench_view.objectName(),
        win.knowledge_view.objectName(),
        win.admin_view.objectName(),
    }
    assert len(names) == 4 and all(names)

    # Meetings lobby loads seeded rows via QThread
    qtbot.waitUntil(lambda: win.meetings_view.table.rowCount() >= 6, timeout=8000)
    assert int(win.meetings_view.ledger._value_labels["meetings"].text()) >= 6

    # Navigate to Knowledge Base
    win.switchTo(win.knowledge_view)
    qtbot.waitUntil(lambda: win.knowledge_view.docs_table.rowCount() >= 1, timeout=8000)
    assert win.knowledge_view.glos_table.rowCount() >= 1

    # Navigate to Admin & Data Insights Center
    win.switchTo(win.admin_view)
    qtbot.waitUntil(lambda: win.admin_view.org_table.rowCount() >= 1, timeout=8000)
    assert len(win.admin_view.scene_donut._items) >= 1
    assert len(win.admin_view.action_bars._rows) >= 1

    # Toggle Light <-> Dark Fluent Theme cleanly
    initial_dark = isDarkTheme()
    win.toggle_app_theme()
    assert isDarkTheme() is (not initial_dark)
    win.toggle_app_theme()
    assert isDarkTheme() is initial_dark

    win.close()


def test_workbench_sse_minutes_and_floating_caption(qtbot, live_pyqt_server: str) -> None:
    """Verify Workbench loads a meeting, streams 5-stage SSE minutes generation, and opens FloatingCaptionWindow."""
    from qt_frontend.api_client import BackendClient
    from qt_frontend.views.workbench_view import WorkbenchInterface

    client = BackendClient(live_pyqt_server)
    try:
        meetings = client.list_meetings()
        target_id = int(meetings[0]["id"])
        wb = WorkbenchInterface(client)
        qtbot.addWidget(wb)

        wb.load_meeting(target_id)
        qtbot.waitUntil(lambda: wb._meeting is not None and wb.tr_table.rowCount() >= 1, timeout=8000)
        old_version = int((wb._minutes or {}).get("current_version") or 0)

        # Trigger real 5-stage SSE minutes pipeline
        wb.run_generate_minutes()
        qtbot.waitUntil(
            lambda: wb._minutes is not None and int(wb._minutes.get("current_version") or 0) > old_version,
            timeout=15000,
        )
        assert wb.ver_table.rowCount() >= 1
        assert wb.min_md_edit.toPlainText().strip() != ""

        # Verify Visual Card edit -> Markdown / Preview bidirectional sync
        wb._switch_minutes_mode(1)
        wb.card_decisions_edit.setPlainText("同意本周五发布 v2.3.0 原生桌面版")
        assert wb._cards_dirty is True
        wb._switch_minutes_mode(0)
        assert "同意本周五发布 v2.3.0 原生桌面版" in wb.min_md_edit.toPlainText()
        assert wb._cards_dirty is False

        # Open native always-on-top FloatingCaptionWindow and verify controls
        wb.open_floating_caption()
        assert wb._floating_win is not None
        fc = wb._floating_win
        qtbot.addWidget(fc)
        orig_sz = fc._font_size
        fc._adjust_font(2)
        assert fc._font_size == orig_sz + 2
        fc.update_caption({"speaker_name": "张敏", "start_time": 12.0, "text": "测试同传原句", "translated_text": "Test caption"})
        assert "测试同传原句" in fc.source_label.text()
        assert "Test caption" in fc.target_label.text()

        wb.shutdown()
        wb.close()
    finally:
        client.close()


def test_voice_qa_sse_and_email_draft_dialogs(qtbot, live_pyqt_server: str) -> None:
    """Verify VoiceQADialog SSE streaming Q&A and EmailDraftDialog draft generation."""
    from qt_frontend.api_client import BackendClient
    from qt_frontend.dialogs.email_draft_dialog import EmailDraftDialog
    from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog

    client = BackendClient(live_pyqt_server)
    try:
        meeting = client.get_meeting(int(client.list_meetings()[0]["id"]))

        # 1. VoiceQADialog streaming SSE answer
        qa = VoiceQADialog(client, meeting)
        qtbot.addWidget(qa)
        qa.ask_question("总结本场会议的核心内容和待办")
        qtbot.waitUntil(
            lambda: qa._current_card is not None and len(qa._current_card.answer_text.strip()) > 10 and qa.send_btn.isEnabled(),
            timeout=15000,
        )
        assert len(qa._history) >= 2
        qa.close()

        # 2. EmailDraftDialog generation & loading
        em = EmailDraftDialog(client, meeting)
        qtbot.addWidget(em)
        em._generate_draft()
        qtbot.waitUntil(lambda: em._current_draft_id is not None and bool(em.subject_edit.text().strip()), timeout=10000)
        assert len(em.body_edit.toPlainText().strip()) > 20
        em.close()
    finally:
        client.close()


def test_knowledge_rag_search_and_admin_connectivity(qtbot, live_pyqt_server: str) -> None:
    """Verify KnowledgeInterface Hybrid RAG search UI and AdminInterface connectivity testing."""
    from qt_frontend.api_client import BackendClient
    from qt_frontend.views.admin_view import AdminInterface
    from qt_frontend.views.knowledge_view import KnowledgeInterface

    client = BackendClient(live_pyqt_server)
    try:
        kb = KnowledgeInterface(client)
        qtbot.addWidget(kb)
        kb.refresh_data()
        qtbot.waitUntil(lambda: kb.docs_table.rowCount() >= 1, timeout=8000)

        kb.rag_input.setText("RAG")
        kb._run_rag_search()
        qtbot.waitUntil(
            lambda: (not kb.rag_scroll.isHidden())
            and kb.rag_hits_lay.count() >= 1
            and kb.rag_meta_lbl.text() == f"匹配 {kb.rag_hits_lay.count()} 条",
            timeout=8000,
        )
        assert kb.stack.isHidden() and not kb.rag_clear_btn.isHidden()
        kb.rag_clear_btn.click()
        assert not kb.stack.isHidden() and kb.rag_scroll.isHidden() and not kb.rag_meta_lbl.text()
        kb.shutdown()
        kb.close()

        from qt_frontend.views.admin_view import _AgentDefinitionsDialog
        prompts, tools = client.get_agent_definitions()
        assert {"summary", "sections", "risks", "decisions", "action_items", "translation_polish"} <= {
            p["key"] for p in prompts
        }
        inspector = _AgentDefinitionsDialog(prompts, tools, None)
        qtbot.addWidget(inspector)
        assert "rag_context" in inspector.viewer.toPlainText()
        inspector.mode.widget("tools").click()
        assert inspector.choose.count() == len(tools)
        assert tools[0]["description"] in inspector.viewer.toPlainText()
        inspector.close()

        adm = AdminInterface(client)
        qtbot.addWidget(adm)
        adm.refresh_data()
        qtbot.waitUntil(lambda: adm.org_table.rowCount() >= 1 and bool(adm._health.get("data_dir")), timeout=8000)
        assert adm._locate_db_path() == Path(adm._health["data_dir"]) / "meetingmind.db"
        adm._test_conn("llm")
        qtbot.waitUntil(lambda: "[LLM]" in adm.conn_result_lbl.text(), timeout=8000)
        adm.shutdown()
        adm.close()
    finally:
        client.close()


def test_meeting_dialog_timezone_roundtrip_and_email_and_caption_in_place(qtbot, live_pyqt_server: str) -> None:
    """Regression tests: UTC<->local scheduled_start round-trip, empty email draft cleanup, and non-destructive caption sync."""
    from datetime import datetime, timezone

    from qt_frontend.api_client import BackendClient
    from qt_frontend.dialogs.email_draft_dialog import EmailDraftDialog
    from qt_frontend.dialogs.meeting_dialog import (
        MeetingEditDialog,
        local_naive_to_aware_iso,
        parse_utc_iso_to_local_naive,
    )
    from qt_frontend.views.workbench_view import WorkbenchInterface

    # 1. Pure timezone conversion round-trip must preserve the exact UTC instant (zero 8-hour drift)
    utc_naive_src = "2026-12-01T14:18:00"
    local_dt = parse_utc_iso_to_local_naive(utc_naive_src)
    aware_iso = local_naive_to_aware_iso(local_dt)
    roundtripped_utc = datetime.fromisoformat(aware_iso).astimezone(timezone.utc).replace(tzinfo=None)
    assert roundtripped_utc == datetime(2026, 12, 1, 14, 18, 0)

    client = BackendClient(live_pyqt_server)
    try:
        orgs = client.list_organizations()
        rooms = client.list_rooms()
        parts = client.list_participants()
        tpls = client.list_templates()
        settings = client.get_settings()
        meeting = client.get_meeting(int(client.list_meetings()[0]["id"]))
        meeting_copy = dict(meeting)
        meeting_copy["scheduled_start"] = utc_naive_src

        from PyQt6.QtWidgets import QWidget

        host = QWidget()
        host.resize(960, 720)
        qtbot.addWidget(host)

        dlg = MeetingEditDialog(
            client,
            orgs=orgs,
            rooms=rooms,
            participants=parts,
            templates=tpls,
            settings=settings,
            meeting=meeting_copy,
            parent=host,
        )
        qtbot.addWidget(dlg)
        payload, _ = dlg.get_payload()
        saved_utc = datetime.fromisoformat(payload["scheduled_start"]).astimezone(timezone.utc).replace(tzinfo=None)
        assert saved_utc == datetime(2026, 12, 1, 14, 18, 0)
        dlg.close()

        # 2. EmailDraftDialog clears editor fields when last draft is deleted & rejects blank subject
        em = EmailDraftDialog(client, meeting)
        qtbot.addWidget(em)
        em._generate_draft()
        qtbot.waitUntil(lambda: em._current_draft_id is not None and bool(em.subject_edit.text().strip()), timeout=10000)
        for d in list(em._drafts):
            client.delete_email_draft(int(meeting["id"]), int(d["id"]))
        em._load_drafts()
        qtbot.waitUntil(lambda: em._current_draft_id is None and em.subject_edit.text() == "", timeout=8000)
        assert em.body_edit.toPlainText() == ""
        assert em.recipients_edit.text() == ""
        em.close()

        # 3. FloatingCaptionWindow.segment_captured updates Workbench in-place without triggering load_meeting
        wb = WorkbenchInterface(client)
        qtbot.addWidget(wb)
        wb.load_meeting(int(meeting["id"]))
        qtbot.waitUntil(lambda: wb._meeting is not None and wb.tr_table.rowCount() >= 1, timeout=8000)
        before_rows = wb.tr_table.rowCount()
        wb.open_floating_caption()
        fc = wb._floating_win
        assert fc is not None
        qtbot.addWidget(fc)

        reload_calls: list[int] = []
        orig_load = wb.load_meeting
        wb.load_meeting = lambda mid: reload_calls.append(mid)  # type: ignore[method-assign]
        try:
            new_seg = {
                "id": 999999,
                "seq_no": before_rows + 1,
                "start_time": 120.0,
                "end_time": 124.0,
                "speaker_name": "测试发言人",
                "text": "这是一条很长的实时中文字幕用于验证悬浮字幕窗自动增高与工作台原地更新逻辑是否正常。",
                "translated_text": (
                    "This is a long real-time English translation caption verifying automatic window height growth "
                    "and in-place workbench updates without triggering a destructive full reload loop."
                ),
            }
            fc._on_chunk_uploaded({"segments": [new_seg]})
            assert reload_calls == []
            assert wb.tr_table.rowCount() == before_rows + 1
            assert fc.height() >= 192
        finally:
            wb.load_meeting = orig_load  # type: ignore[method-assign]
        wb.shutdown()
        wb.close()
    finally:
        client.close()


def test_demo_minutes_review_and_followup(qtbot, live_pyqt_server: str, monkeypatch) -> None:
    """The text route works end to end even when neither speech model is installed."""
    import json

    import qt_frontend.views.workbench_view as work
    from qt_frontend.api_client import BackendClient
    from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog

    client = BackendClient(live_pyqt_server)
    wb = work.WorkbenchInterface(client)
    qtbot.addWidget(wb)

    def idle():
        qtbot.waitUntil(lambda: not wb.busy and not wb._loading and not wb._workers._workers, timeout=18000)

    monkeypatch.setattr(work, "confirm_dialog", lambda *_a, **_kw: False)
    try:
        wb.start_sample("text", client.get_settings())
        idle()
        mid = wb._meeting_id
        assert mid and len(wb._segments) == 5 and wb._next_action == "generate"
        wb.next_btn.click()
        idle()
        original = wb._minutes
        assert len(json.loads(original["decisions_json"])) == len(json.loads(original["risks_json"])) == 1
        assert original["current_version"] == 1
        evidence = wb.evidence_browser.toPlainText()
        assert "会议大脑 → MeetingMind" in evidence and "检索到的资料" in evidence
        assert "整理 → 纠偏 → 检索 → 纪要 → 待办" in evidence
        assert len(wb._act_checks) == 2
        wb._switch_minutes_mode(1)
        summary = "在教室试用双语字幕，网络不稳定时使用备用录音。"
        wb.card_summary_edit.setPlainText(summary)
        assert wb.has_unsaved_or_recording and not wb.can_change_meeting()
        wb.min_save_btn.click()
        idle()
        assert wb._minutes["summary"] == summary
        assert wb._minutes["current_version"] == 2 and len(wb._versions) == 2
        assert summary in wb.diff_browser.toPlainText()
        assert wb._minutes["decisions_json"] == original["decisions_json"]
        assert wb._minutes["risks_json"] == original["risks_json"]
        assert "行动待办清单" in wb._minutes["markdown_content"]
        qa = VoiceQADialog(client, wb._meeting)
        qtbot.addWidget(qa)
        qa.ask_question("请问这次会议有哪些代办事项，分别由谁负责？")
        qtbot.waitUntil(lambda: bool(qa._history) and qa.send_btn.isEnabled(), timeout=12000)
        assert len(qa._current_card._sql_data["rows"]) == 2
        assert all(name in qa._current_card.answer_text for name in ("王老师", "李老师"))
        qa.close()
        wb.go_to("actions")
        first, second = [aid for aid, _ in wb._act_checks]
        wb._act_checks[0][1].click()
        assert wb._next_action == "confirm" and "勾选" in wb.next_btn.text()
        monkeypatch.setattr(work, "confirm_dialog", lambda *_a, **_kw: True)
        wb.next_btn.click()
        idle()
        assert [aid for aid, _ in wb._act_checks] == [second]
        client.update_action_item(second, {"status": "completed"})
        wb.next_btn.click()  # The other window finished it before the stale selection arrived.
        idle()
        states = {a["id"]: a["status"] for a in wb._action_items}
        assert states == {first: "confirmed", second: "completed"}
        body = client.generate_email_draft(mid, {"language": "zh"})["body_markdown"]
        assert body.count(summary) == 1 and "核心议题与章节要点" not in body
        assert len(client.list_email_drafts(mid)) == 1
    finally:
        wb.shutdown()
        client.close()


def test_demo_live_text_preserves_translation_and_proofread(qtbot, live_pyqt_server: str, monkeypatch) -> None:
    import qt_frontend.views.workbench_view as work
    from qt_frontend.api_client import BackendClient

    client = BackendClient(live_pyqt_server)
    wb = work.WorkbenchInterface(client)
    qtbot.addWidget(wb)

    def idle():
        qtbot.waitUntil(lambda: not wb.busy and not wb._loading and not wb._workers._workers, timeout=15000)

    try:
        mid = client.create_meeting({"title": "同步与校对测试", "language": "zh", "target_language": "en"})["id"]
        wb.load_meeting(mid)
        idle()
        wb._settings = {}
        wb.push_txt_edit.setText("第一句发言。")
        wb._push_realtime_line()
        idle()
        assert len(wb._segments) == 1
        seg = wb._segments[0]
        wb.bi_table.item(0, 2).setText("First sentence.")
        wb.push_txt_edit.setText("第二句发言。")
        wb._push_realtime_line()
        idle()
        wb._on_ws_segment(dict(wb._segments[-1]), False)
        wb.load_meeting(mid)
        idle()
        assert len(wb._segments) == wb.bi_table.rowCount() == 2
        assert wb.bi_table.item(0, 2).text() == "First sentence." and wb._has_translation_draft()
        wb._save_bilingual_row(0, seg["id"])
        idle()
        assert not wb._has_translation_draft()
        wb.tr_table.selectRow(0)
        wb.seg_text_edit.setPlainText("校对后的发言。")
        assert wb._segment_dirty()
        monkeypatch.setattr(work, "toast_warning", lambda *args, **kwargs: None)
        wb._correct_terminology()
        assert not wb.busy and wb._segment_dirty()
        wb.seg_save_btn.click()
        idle()
        assert wb.tr_table.item(0, 3).text() == "校对后的发言。"
        assert not wb._segments[0]["translated_text"]
        wb.tr_table.selectRow(0)
        assert wb._selected_seg_id == seg["id"]
    finally:
        wb.shutdown()
        client.close()

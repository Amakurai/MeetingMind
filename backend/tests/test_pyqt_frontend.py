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

    fastapi_app = app_main.create_app()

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
    assert args_default.demo is False
    assert args_default.portable is False

    args_custom = desktop_app.parse_args(["--demo", "--portable", "--port", "0"])
    assert args_custom.demo is True
    assert args_custom.portable is True
    assert args_custom.port == 0

    with pytest.raises(SystemExit):
        desktop_app.parse_args(["--browser"])
    with pytest.raises(SystemExit):
        desktop_app.parse_args(["--webview"])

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
    """Verify MeetingMindMainWindow loads seeded data across all 7 views and toggles Light/Dark theme."""
    from qfluentwidgets import isDarkTheme
    from qt_frontend.main_window import MeetingMindMainWindow

    win = MeetingMindMainWindow(live_pyqt_server, dark=False, auto_load=True)
    qtbot.addWidget(win)

    # All 7 Fluent sub-interfaces have distinct non-empty objectNames
    names = {
        win.meetings_view.objectName(),
        win.workbench_view.objectName(),
        win.agent_view.objectName(),
        win.knowledge_view.objectName(),
        win.insights_view.objectName(),
        win.admin_view.objectName(),
        win.settings_view.objectName(),
    }
    assert len(names) == 7 and all(names)
    # Heavyweight workspaces stay unbuilt until their first navigation.
    assert win.workbench_view.is_built is False
    assert win.agent_view.is_built is False
    assert win.knowledge_view.is_built is False
    assert win.insights_view.is_built is False
    assert win.admin_view.is_built is False
    assert win.settings_view.is_built is False

    # Meetings lobby loads seeded rows via QThread
    qtbot.waitUntil(lambda: win.meetings_view.table.rowCount() >= 6, timeout=8000)
    assert int(win.meetings_view.ledger._value_labels["meetings"].text()) >= 6
    assert not win.meetings_view.sample_menu_btn.isHidden()

    # Navigate to standalone AI Agent Hub and send a live conversational message
    win.switchTo(win.agent_view)
    qtbot.waitUntil(lambda: win.agent_view.is_built and win.agent_view.scope_combo.count() >= 7, timeout=8000)
    win.agent_view.send_message("列出最近的会议清单")
    qtbot.waitUntil(lambda: not win.agent_view._sending and len(win.agent_view._history) >= 2, timeout=10000)
    assert "会议" in win.agent_view._history[-1]["content"]

    # Navigate to Knowledge Base
    win.switchTo(win.knowledge_view)
    qtbot.waitUntil(lambda: win.knowledge_view.docs_table.rowCount() >= 1, timeout=8000)
    assert win.knowledge_view.glos_table.rowCount() >= 1
    assert win.knowledge_view.is_built is True

    # Navigate to Data Insights & Agent Audit Center
    win.switchTo(win.insights_view)
    qtbot.waitUntil(lambda: len(win.insights_view.scene_donut._items) >= 1, timeout=8000)
    assert len(win.insights_view.action_bars._rows) >= 1
    assert win.insights_view.is_built is True

    # Navigate to standalone Admin Management Center (Task 5: 6 modules)
    win.switchTo(win.admin_view)
    qtbot.waitUntil(lambda: win.admin_view.org_table.rowCount() >= 1, timeout=8000)
    assert win.admin_view.is_built is True
    for tab_key in ("rooms", "participants", "meetings", "minutes", "actions"):
        win.admin_view.switch_to_tab(tab_key)
    assert win.admin_view.room_table.rowCount() >= 1
    assert win.admin_view.part_table.rowCount() >= 1
    assert win.admin_view.mtg_table.rowCount() >= 1
    assert win.admin_view.min_table.rowCount() >= 1
    assert win.admin_view.act_table.rowCount() >= 1

    # Navigate directly to dedicated Model & System Settings page
    win.open_ai_settings()
    qtbot.waitUntil(lambda: win.settings_view.is_built and win.settings_view._loaded_once, timeout=8000)
    assert win.settings_view.db_info_lbl.text().startswith("应用版本")

    # Toggle Light <-> Dark Fluent Theme cleanly
    initial_dark = isDarkTheme()
    win.toggle_app_theme()
    assert isDarkTheme() is (not initial_dark)
    win.toggle_app_theme()
    assert isDarkTheme() is initial_dark

    win.close()


def test_lazy_views_build_on_demand_and_inherit_current_theme(qtbot, live_pyqt_server: str) -> None:
    """Theme changes must not force hidden pages to build, yet a later build uses the active palette."""
    from qfluentwidgets import isDarkTheme
    from qt_frontend.main_window import MeetingMindMainWindow

    win = MeetingMindMainWindow(live_pyqt_server, dark=False, auto_load=False)
    qtbot.addWidget(win)
    try:
        assert not win.knowledge_view.is_built
        win.toggle_app_theme()
        assert not win.knowledge_view.is_built
        assert isDarkTheme() is True

        win.switchTo(win.knowledge_view)
        assert win.knowledge_view.is_built is True
        assert "#1E2025" in win.knowledge_view.built_view().styleSheet()
        qtbot.waitUntil(lambda: win.knowledge_view.docs_table.rowCount() >= 1, timeout=8000)
        assert win.knowledge_view.mins_table.rowCount() == 0

        win.knowledge_view.tabs.setCurrentItem("minutes")
        win.knowledge_view.stack.setCurrentIndex(1)
        qtbot.waitUntil(lambda: win.knowledge_view.mins_table.rowCount() >= 1, timeout=4000)
    finally:
        win.close()


def test_lobby_filter_reuses_row_widgets_and_routes_current_meeting(qtbot, live_pyqt_server: str) -> None:
    """Filtering must update pooled rows in place while action buttons follow the new row data."""
    from qt_frontend.api_client import BackendClient
    from qt_frontend.views.meetings_view import MeetingsInterface

    client = BackendClient(live_pyqt_server)
    try:
        view = MeetingsInterface(client)
        qtbot.addWidget(view)
        view.refresh_data()
        qtbot.waitUntil(lambda: view.table.rowCount() >= 6, timeout=8000)
        assert len(view._meeting_rows) == 6
        actions_before = view.table.cellWidget(0, 7)
        first = view._meetings[0]

        view.search_edit.setText(str(first["title"]))
        visible = [row for row in range(view.table.rowCount()) if not view.table.isRowHidden(row)]
        assert visible == [0]
        assert view.table.item(0, 0).text() == first["title"]
        assert view.table.cellWidget(0, 7) is actions_before

        selected: list[int] = []
        view.meeting_selected.connect(selected.append)
        view._meeting_rows[0]["open_btn"].click()
        assert selected == [int(first["id"])]
        assert int(view._meeting_rows[0]["edit_btn"].property("meeting_id")) == int(first["id"])

        view.search_edit.setText("")
        visible = [row for row in range(view.table.rowCount()) if not view.table.isRowHidden(row)]
        assert len(visible) == len(view._meetings) >= 6
        assert view.table.cellWidget(0, 7) is actions_before
        view.shutdown()
        view.close()
    finally:
        client.close()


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
    """Verify KnowledgeInterface Hybrid RAG search UI, Insights definitions dialog, and dedicated SettingsInterface."""
    from qt_frontend.api_client import BackendClient
    from qt_frontend.views.insights_view import InsightsInterface
    from qt_frontend.views.knowledge_view import KnowledgeInterface
    from qt_frontend.views.settings_view import SettingsInterface

    client = BackendClient(live_pyqt_server)
    try:
        kb = KnowledgeInterface(client)
        qtbot.addWidget(kb)
        kb.refresh_data()
        qtbot.waitUntil(lambda: kb.docs_table.rowCount() >= 1, timeout=8000)

        kb.rag_input.setText("WMS")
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

        ins = InsightsInterface(client)
        qtbot.addWidget(ins)
        ins.refresh_data()
        qtbot.waitUntil(lambda: len(ins.scene_donut._items) >= 1, timeout=8000)
        ins.switch_to_tab("runs")
        qtbot.waitUntil(lambda: ins.run_table.rowCount() >= 1, timeout=8000)
        ins.shutdown()
        ins.close()

        cfg = SettingsInterface(client)
        qtbot.addWidget(cfg)
        cfg.refresh_data()
        qtbot.waitUntil(lambda: cfg._loaded_once and bool(cfg._health.get("data_dir")), timeout=8000)
        assert cfg._locate_db_path() == Path(cfg._health["data_dir"]) / "meetingmind.db"
        cfg._apply_ai_preset("deepseek_pro")
        assert cfg.llm_model.text() == "deepseek-v4-pro"
        cfg._apply_ai_preset("gemini_embedding")
        assert cfg.emb_model.text() == "gemini-embedding-001"
        cfg._apply_ai_preset("doubao_asr")
        assert cfg.asr_model.text() == "volc.seedasr.auc"
        cfg._test_conn("llm")
        qtbot.waitUntil(lambda: "[LLM]" in cfg.conn_result_lbl.text(), timeout=8000)
        cfg.shutdown()
        cfg.close()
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
        assert wb.step_transcript_btn.property("stepState") == "done"
        assert wb.step_minutes_btn.property("stepState") == "current"
        wb.next_btn.click()
        idle()
        assert wb.step_minutes_btn.property("stepState") == "done"
        assert wb.step_actions_btn.property("stepState") == "warn"
        original = wb._minutes
        assert len(json.loads(original["decisions_json"])) == len(json.loads(original["risks_json"])) == 1
        assert original["current_version"] == 1
        evidence = wb.evidence_browser.toPlainText()
        assert "仓储系统 → WMS" in evidence and "检索到的资料" in evidence
        assert "整理 → 纠偏 → 检索 → 纪要 → 待办" in evidence
        assert len(wb._act_checks) == 2
        wb._switch_minutes_mode(1)
        summary = "本周先在华东仓上线新版扫码入库，扫码枪断网时启用离线扫码方案。"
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
        assert all(name in qa._current_card.answer_text for name in ("张经理", "王主管"))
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


def test_module_switch_optimizations_and_lazy_rendering(qtbot, live_pyqt_server: str) -> None:
    """Verify disabled switch animation, mutation_seq tracking, stale-skip refresh, lazy admin tabs, and theme refresh."""
    from qt_frontend.main_window import MeetingMindMainWindow
    from qt_frontend.theme import cached_fluent_icon
    from qfluentwidgets import FluentIcon as FIF, isDarkTheme

    win = MeetingMindMainWindow(live_pyqt_server, dark=False, auto_load=True)
    qtbot.addWidget(win)
    try:
        assert win.stackedWidget.isAnimationEnabled() is False
        qtbot.waitUntil(lambda: win.meetings_view.table.rowCount() >= 6, timeout=8000)

        # Read-only requests & search must not bump mutation_seq
        seq0 = win.client.mutation_seq
        _ = win.client.list_meetings()
        _ = win.client.search_knowledge("RAG")
        assert win.client.mutation_seq == seq0

        # Navigate across Knowledge, Insights, Admin & Settings to populate initial caches
        win.switchTo(win.knowledge_view)
        qtbot.waitUntil(lambda: win.knowledge_view.docs_table.rowCount() >= 1, timeout=8000)
        win.switchTo(win.insights_view)
        qtbot.waitUntil(lambda: len(win.insights_view.scene_donut._items) >= 1, timeout=8000)
        win.insights_view.switch_to_tab("runs")
        qtbot.waitUntil(lambda: win.insights_view.run_table.rowCount() >= 1, timeout=8000)

        win.switchTo(win.admin_view)
        qtbot.waitUntil(lambda: win.admin_view.org_table.rowCount() >= 1, timeout=8000)

        # Hidden admin tabs are lazily deferred until visited (6 focused tabs)
        assert 1 in win.admin_view._dirty_tabs
        assert win.admin_view._built_tabs == {0}
        for key, idx, table_attr in (
            ("rooms", 1, "room_table"),
            ("participants", 2, "part_table"),
            ("meetings", 3, "mtg_table"),
            ("minutes", 4, "min_table"),
            ("actions", 5, "act_table"),
        ):
            win.admin_view.pivot.setCurrentItem(key)
            win.admin_view.stack.setCurrentIndex(idx)
            assert idx not in win.admin_view._dirty_tabs
            assert idx in win.admin_view._built_tabs
            assert getattr(win.admin_view, table_attr).rowCount() >= 1

        # Dedicated Settings page loads on demand and preserves unsaved edits when switching away/back
        win.switchTo(win.settings_view)
        qtbot.waitUntil(lambda: win.settings_view._loaded_once, timeout=8000)
        assert win.settings_view.db_info_lbl.text().startswith("应用版本")
        win.settings_view.llm_model.setText("unsaved-local-edit")
        win.switchTo(win.admin_view)
        win.switchTo(win.settings_view)
        assert win.settings_view.llm_model.text() == "unsaved-local-edit"

        # Revisiting views without mutations skips redundant refresh_data calls
        calls = {"meetings": 0, "knowledge": 0, "insights": 0, "admin": 0, "settings": 0}
        orig_m = win.meetings_view.refresh_data
        orig_k = win.knowledge_view.refresh_data
        orig_i = win.insights_view.refresh_data
        orig_a = win.admin_view.refresh_data
        orig_s = win.settings_view.refresh_data
        win.meetings_view.refresh_data = lambda: (calls.__setitem__("meetings", calls["meetings"] + 1), orig_m())[1]  # type: ignore[method-assign]
        win.knowledge_view.refresh_data = lambda: (calls.__setitem__("knowledge", calls["knowledge"] + 1), orig_k())[1]  # type: ignore[method-assign]
        win.insights_view.refresh_data = lambda: (calls.__setitem__("insights", calls["insights"] + 1), orig_i())[1]  # type: ignore[method-assign]
        win.admin_view.refresh_data = lambda: (calls.__setitem__("admin", calls["admin"] + 1), orig_a())[1]  # type: ignore[method-assign]
        win.settings_view.refresh_data = lambda: (calls.__setitem__("settings", calls["settings"] + 1), orig_s())[1]  # type: ignore[method-assign]

        win.switchTo(win.meetings_view)
        win.switchTo(win.knowledge_view)
        win.switchTo(win.insights_view)
        win.switchTo(win.admin_view)
        win.switchTo(win.settings_view)
        assert calls == {"meetings": 0, "knowledge": 0, "insights": 0, "admin": 0, "settings": 0}

        # Mutating via win.client bumps mutation_seq and invalidates cached views on switch
        created = win.client.create_meeting({"title": "模块切换缓存失效测试会议", "language": "zh", "target_language": "en"})
        assert win.client.mutation_seq == seq0 + 1
        win.switchTo(win.meetings_view)
        qtbot.waitUntil(lambda: calls["meetings"] == 1, timeout=4000)
        qtbot.waitUntil(
            lambda: any(
                win.meetings_view.table.item(r, 0) is not None
                and win.meetings_view.table.item(r, 0).text() == "模块切换缓存失效测试会议"
                for r in range(win.meetings_view.table.rowCount())
            ),
            timeout=8000,
        )
        win.switchTo(win.admin_view)
        qtbot.waitUntil(lambda: calls["admin"] == 1, timeout=4000)
        qtbot.waitUntil(lambda: not win.admin_view._dirty_tabs or 5 not in win.admin_view._dirty_tabs, timeout=8000)
        win.client.delete_meeting(int(created["id"]))
        assert win.client.mutation_seq == seq0 + 2

        # Theme toggle updates cached icons and tags cleanly
        light_icon = cached_fluent_icon(FIF.EDIT, 15)
        initial_dark = isDarkTheme()
        win.toggle_app_theme()
        assert isDarkTheme() is (not initial_dark)
        dark_icon = cached_fluent_icon(FIF.EDIT, 15)
        assert light_icon is not dark_icon
        win.toggle_app_theme()
        assert isDarkTheme() is initial_dark
    finally:
        win.close()


def test_reset_workspace_resets_workbench_and_dialog_guards(qtbot, live_pyqt_server: str) -> None:
    """Verify workspace reset clears deleted meeting state, dialog table guards, closed client retry, and caption close."""
    from PyQt6.QtWidgets import QAbstractItemView

    from qt_frontend.api_client import BackendClient
    from qt_frontend.dialogs.knowledge_dialogs import _GlossarySuggestDialog
    from qt_frontend.main_window import MeetingMindMainWindow

    win = MeetingMindMainWindow(live_pyqt_server, dark=False, auto_load=True)
    qtbot.addWidget(win)
    try:
        qtbot.waitUntil(lambda: win.meetings_view.table.rowCount() >= 6, timeout=8000)
        created = win.client.create_meeting({"title": "待重置清理测试会议", "language": "zh", "target_language": "en"})
        mid = int(created["id"])
        assert win.open_meeting(mid) is True
        qtbot.waitUntil(lambda: win.workbench_view._meeting_id == mid and win.workbench_view._meeting is not None, timeout=8000)

        # Open and close floating caption cleanly
        win.workbench_view.open_floating_caption()
        fc = win.workbench_view._floating_win
        assert fc is not None
        fc.close()
        assert fc._closing is True
        assert fc._ws_worker is None

        # Simulate workspace reset while deleted meeting is active
        win.client.delete_meeting(mid)
        win._on_demo_reset()
        wb = win.workbench_view
        assert wb._meeting_id is None
        assert wb._meeting is None
        assert wb.body.currentIndex() == 1

        # Glossary suggestion dialog table must be read-only and row-selectable
        sug_dlg = _GlossarySuggestDialog(win.client, [], on_adopted=lambda: None, parent=win)
        qtbot.addWidget(sug_dlg)
        assert sug_dlg.table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
        assert sug_dlg.table.selectionBehavior() == QAbstractItemView.SelectionBehavior.SelectRows
        sug_dlg.close()

        # Closed BackendClient falls back to a transient httpx.Client without raising RuntimeError
        tmp_client = BackendClient(live_pyqt_server)
        tmp_client.close()
        assert tmp_client.health().get("status") == "ok"
    finally:
        win.close()

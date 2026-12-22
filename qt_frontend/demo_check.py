"""Opt-in packaged UI self-test. The launcher requires an empty workspace."""

from __future__ import annotations

import json
import time
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from qt_frontend.dialogs.help_guide import GUIDE_SECTIONS, HelpGuideDialog, SAMPLE_SUMMARY
from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog
from qt_frontend.main_window import MeetingMindMainWindow
from qt_frontend.meeting_flow import is_reference


def check_demo(base: str) -> dict[str, Any]:
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    window = MeetingMindMainWindow(base)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(1280, 720)
    lobby, wb = window.meetings_view, window.workbench_view
    client = window.client
    qa = None

    def wait(test, stage: str, timeout: float = 45) -> None:
        until = time.monotonic() + timeout
        while not test():
            if time.monotonic() > until:
                raise RuntimeError(f"Self-check timed out at {stage}")
            app.processEvents()
            time.sleep(0.02)
        app.processEvents()

    def idle() -> bool:
        return not wb.busy and not wb._loading and not wb._workers._workers

    def require(ok, label):
        if not ok:
            raise RuntimeError(f"Self-check failed at {label}")

    try:
        window.show()
        wait(lambda: lobby.table.rowCount() > 0, "lobby")
        require(lobby.sample_audio_btn.isEnabled(), "offline speech model")
        guide = HelpGuideDialog(window._guide_step(), window)
        require(guide.select.count() == len(GUIDE_SECTIONS) and guide.select.currentIndex() == 0, "guide")
        guide.select.setCurrentIndex(3)
        require(guide.prev.isEnabled() and guide.next.isEnabled(), "guide navigation")
        guide.close()
        prompts, tools = client.get_agent_definitions()
        require({"summary", "sections", "decisions", "risks", "action_items", "translation_polish"}
                <= {p["key"] for p in prompts}, "required prompt templates")
        lobby.sample_audio_btn.click()
        wait(idle, "sample recognition", 180)
        require(wb._meeting and wb._next_action == "generate", "recording upload")
        mid = wb._meeting_id
        count = len(wb._segments)
        require(count >= 4 and all(s.get("source") == "whisper" for s in wb._segments), "audio transcript")
        require([s["start_time"] for s in wb._segments] == sorted(s["start_time"] for s in wb._segments),
                "chronological timestamps")
        wb.next_btn.click()
        wait(idle, "streaming minutes")
        require(wb._minutes and wb._minutes["current_version"] == 1, "first revision")
        traces = next(r for r in wb._meeting["agent_runs"] if r["task_type"] == "generate_minutes")
        steps = traces.get("tool_traces") or json.loads(traces["tool_traces_json"])
        refs = steps[2]["detail"]["citations"]
        corrections = steps[1]["detail"]["changes"]
        require(refs and corrections and "WMS" in wb.evidence_browser.toPlainText(), "RAG and terms")
        decisions = json.loads(wb._minutes["decisions_json"])
        risks = json.loads(wb._minutes["risks_json"])
        require(decisions and risks and len(wb._action_items) == 2, "decisions, risks and actions")
        wb._switch_minutes_mode(1)
        summary = SAMPLE_SUMMARY
        wb.card_summary_edit.setPlainText(summary)
        wb.min_save_btn.click()
        wait(idle, "save revision")
        require(wb._minutes["current_version"] == 2 and summary in wb.diff_browser.toPlainText(),
                "second revision and diff")
        require(wb._next_action == "translate", "offline translation model")
        wb.next_btn.click()
        wait(idle, "translation", 120)
        require(all(s.get("translated_text") and not is_reference(s["translated_text"]) for s in wb._segments),
                "bilingual transcript")
        qa = VoiceQADialog(client, wb._meeting, parent=window, settings=wb._settings)
        qa.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        qa.show()
        require(qa.sample_btn.isVisible(), "question recording")
        qa.sample_btn.click()
        wait(lambda: qa._history and qa.send_btn.isEnabled(), "voice question and streaming answer", 120)
        answer = qa._current_card.answer_text
        rows = qa._current_card._sql_data["rows"]
        require(len(rows) == 2 and "张经理" in answer and "王主管" in answer, "meeting-specific SQL")
        qa.close()
        wb.next_btn.click()
        require(wb.stack.currentIndex() == 3 and len(wb._act_checks) == 2, "action checks")
        # Avoid any physical playback. Only the muted Qt player is exercised.
        player = wb.audio_bar._qt_player
        require(player is not None, "Qt Multimedia")
        wb.audio_bar._audio_output.setMuted(True)
        wait(player.isSeekable, "audio loading")
        expected = int(1000 * wb._action_items[0]["source_timestamp"])
        wb.act_table.cellWidget(0, 6).click()
        wait(lambda: abs(wb.audio_bar._position_ms - expected) < 1200, "audio position", 8)
        player.pause()
        require(wb.stack.currentIndex() == 0 and wb._selected_seg_id, "source sentence")
        ids = [i for i, _ in wb._act_checks]
        confirmed = client.batch_confirm_action_items(ids, pending_only=True)
        require(confirmed["updated_count"] == 2, "confirm actions")
        draft = client.generate_email_draft(mid, {"language": "zh"})
        require(summary in draft["body_markdown"], "email draft")
        return {
            "native_window": True, "guide_steps": len(GUIDE_SECTIONS), "sample_transcript_segments": count,
            "prompt_templates": len(prompts), "tool_definitions": len(tools),
            "steps": [s["tool"] for s in steps], "knowledge_hits": len(refs),
            "term_changes": len(corrections), "decisions": len(decisions), "risks": len(risks),
            "revision": wb._minutes["current_version"], "diff": True, "translated_segments": len(wb._segments),
            "sample_voice_sql_rows": len(rows), "muted_seek_ms": expected,
            "confirmed": confirmed["updated_count"], "email_drafts": len(client.list_email_drafts(mid)),
        }
    finally:
        if qa is not None and qa.isVisible():
            qa.close()
        wb._minutes_dirty = wb._cards_dirty = False
        window.close()
        app.processEvents()

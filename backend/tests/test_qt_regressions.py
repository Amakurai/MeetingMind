"""Regression tests for Qt thread, race, state and desktop lifecycle fixes."""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Any

import pytest
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QWidget

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class _DummyClient:
    api_base = "http://127.0.0.1:9/api"
    ws_base = "ws://127.0.0.1:9"

    def get_transcript_ws_url(self, meeting_id: int) -> str:
        return f"{self.ws_base}/ws/meetings/{meeting_id}/transcript"

    def check_room_conflict(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"conflict": False}


class _FakeRecorder:
    def __init__(self, recording: bool = False) -> None:
        self.recording = recording
        self.stop_calls = 0

    @property
    def is_recording(self) -> bool:
        return self.recording

    def stop_full_recording(self) -> bytes:
        self.stop_calls += 1
        self.recording = False
        return b""

    def stop_chunk_stream(self) -> None:
        self.stop_calls += 1
        self.recording = False


def _meeting_dict(meeting_id: int, transcripts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": meeting_id,
        "title": f"回归会议 {meeting_id}",
        "status": "in_progress",
        "scene_type": "meeting",
        "language": "zh",
        "target_language": "en",
        "transcripts": transcripts or [],
        "action_items": [],
        "minutes": None,
        "agent_runs": [],
        "audio_file_path": None,
        "audio_duration_sec": 0.0,
        "updated_at": "2026-01-01T00:00:00",
        "participants": [],
    }


def test_reset_guard_and_reset_to_empty_clears_recording_and_pending_state(
    qtbot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qt_frontend.main_window as main_window_mod
    import qt_frontend.views.workbench_view as workbench_mod
    from qt_frontend.main_window import MeetingMindMainWindow
    from qt_frontend.views.workbench_view import WorkbenchInterface

    wb = WorkbenchInterface(_DummyClient())
    qtbot.addWidget(wb)
    fake_full = _FakeRecorder(recording=True)
    fake_live = _FakeRecorder(recording=True)
    wb._full_recorder = fake_full
    wb._live_recorder = fake_live
    wb._meeting_id = 42
    wb._meeting = _meeting_dict(42)
    wb._busy = "正在识别录音"
    fake_main = types.SimpleNamespace(workbench_view=wb)
    warnings: list[tuple[Any, ...]] = []
    monkeypatch.setattr(main_window_mod, "toast_warning", lambda *a, **k: warnings.append(a))

    assert MeetingMindMainWindow._guard_workspace_reset(fake_main) is False
    wb._busy = ""
    assert MeetingMindMainWindow._guard_workspace_reset(fake_main) is False
    assert len(warnings) == 2

    old_generation = wb._live_generation
    wb._loading = True
    wb._ws_ignored = True
    wb._minutes_dirty = True
    wb._cards_dirty = True
    wb._live_queue.append((b"pcm", 0.0))
    wb._pending_ws_segments.append({"id": 9, "meeting_id": 42})
    wb.bi_min_tgt.setPlainText("旧译文")
    wb.push_txt_edit.setText("未发送的发言")

    wb.reset_to_empty()

    assert fake_full.stop_calls == 1 and fake_live.stop_calls == 1
    assert wb._meeting_id is None and wb._meeting is None
    assert wb._busy == "" and wb._loading is False and wb._ws_ignored is False
    assert not wb._live_queue and not wb._pending_ws_segments
    assert not wb._recording() and not wb.busy and not wb.has_unsaved_or_recording
    wb._live_done(old_generation)  # stale completion must not pop a new queue
    assert MeetingMindMainWindow._guard_workspace_reset(fake_main) is True
    wb.shutdown()


def test_delete_guard_blocks_recording_and_confirms_active_unsaved_meeting(
    qtbot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qt_frontend.main_window as main_window_mod
    import qt_frontend.views.workbench_view as workbench_mod
    from qt_frontend.main_window import MeetingMindMainWindow
    from qt_frontend.views.workbench_view import WorkbenchInterface

    wb = WorkbenchInterface(_DummyClient())
    qtbot.addWidget(wb)
    wb._full_recorder = _FakeRecorder()
    wb._live_recorder = _FakeRecorder()
    wb._meeting_id = 7
    wb._meeting = _meeting_dict(7)
    fake_main = types.SimpleNamespace(workbench_view=wb)
    assert MeetingMindMainWindow._guard_meeting_delete(fake_main, 8) is True

    wb.push_txt_edit.setText("尚未发送")
    confirm_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        workbench_mod,
        "confirm_dialog",
        lambda *a, **k: confirm_calls.append(a) or False,
    )
    assert MeetingMindMainWindow._guard_meeting_delete(fake_main, 7) is False
    assert len(confirm_calls) == 1
    monkeypatch.setattr(workbench_mod, "confirm_dialog", lambda *a, **k: True)
    assert MeetingMindMainWindow._guard_meeting_delete(fake_main, 7) is True

    wb._full_recorder.recording = True
    warnings: list[tuple[Any, ...]] = []
    monkeypatch.setattr(workbench_mod, "toast_warning", lambda *a, **k: warnings.append(a))
    confirm_calls.clear()
    assert MeetingMindMainWindow._guard_meeting_delete(fake_main, 7) is False
    assert not confirm_calls and warnings

    wb._full_recorder.recording = False
    wb.push_txt_edit.clear()
    MeetingMindMainWindow._on_meeting_deleted(fake_main, 7)
    assert wb._meeting_id is None and not wb.has_unsaved_or_recording
    wb.shutdown()


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        (
            {
                "asr_target": "openai_whisper|https://api.openai.com/v1/",
                "has_asr_api_key": False,
                "has_llm_api_key": True,
                "llm_base_url": "https://api.openai.com/v1",
            },
            True,
        ),
        (
            {
                "asr_target": "openai_whisper|https://speech.example/v1",
                "has_asr_api_key": False,
                "has_llm_api_key": True,
                "llm_base_url": "https://chat.example/v1",
            },
            False,
        ),
        (
            {
                "asr_target": "openai_whisper|https://speech.example/v1",
                "has_asr_api_key": True,
                "has_llm_api_key": False,
                "llm_base_url": "https://chat.example/v1",
            },
            True,
        ),
        (
            {
                "asr_target": "openai_whisper|https://api.openai.com/v1",
                "has_asr_api_key": False,
                "has_llm_api_key": False,
                "llm_base_url": "https://api.openai.com/v1",
            },
            False,
        ),
    ],
)
def test_asr_available_matches_backend_llm_key_reuse(settings: dict[str, Any], expected: bool) -> None:
    from qt_frontend.meeting_flow import asr_available

    assert asr_available(settings) is expected


def test_ws_segment_arriving_during_load_is_buffered_then_merged(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    from qt_frontend.views.workbench_view import WorkbenchInterface

    wb = WorkbenchInterface(_DummyClient())
    qtbot.addWidget(wb)
    scheduled: list[dict[str, Any]] = []
    monkeypatch.setattr(
        wb._workers,
        "run",
        lambda fn, *args, on_ok=None, on_err=None, on_finally=None, **kwargs: scheduled.append(
            {"on_ok": on_ok, "on_err": on_err}
        ),
    )
    monkeypatch.setattr(wb, "_start_ws", lambda meeting_id: setattr(wb, "_ws_meeting_id", meeting_id))
    new_seg = {
        "id": 201,
        "meeting_id": 7,
        "seq_no": 2,
        "speaker_name": "张经理",
        "start_time": 3.0,
        "end_time": 5.0,
        "text": "加载期间的新发言",
        "cleaned_text": None,
        "translated_text": None,
        "language": "zh",
        "source": "realtime",
    }

    wb.load_meeting(7)
    assert wb._loading
    wb._on_ws_segment(new_seg, False)
    assert wb._pending_ws_segments == [new_seg]
    assert not wb._segments
    done = scheduled[-1]["on_ok"]
    done((_meeting_dict(7), [], [], {}))
    assert wb._loading is False and not wb._pending_ws_segments
    assert [s["id"] for s in wb._segments] == [201]

    # A pending segment from meeting 8 must be discarded when switching to 9.
    wb.load_meeting(8)
    wb._on_ws_segment({**new_seg, "id": 208, "meeting_id": 8}, False)
    assert len(wb._pending_ws_segments) == 1
    wb.load_meeting(9)
    assert not wb._pending_ws_segments
    scheduled[-1]["on_ok"]((_meeting_dict(9), [], [], {}))
    assert wb._segments == []
    wb.shutdown()


def test_qa_stream_cancel_unblocks_slow_request_thread_safely() -> None:
    from qt_frontend.api_client import QaStreamWorker

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = int(srv.getsockname()[1])
    accepted = threading.Event()
    release = threading.Event()

    def serve() -> None:
        conn, _ = srv.accept()
        accepted.set()
        try:
            conn.settimeout(2.0)
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            # Deliberately never send headers or an SSE event until the test ends.
            release.wait(5.0)
        except OSError:
            pass
        finally:
            conn.close()

    server_thread = threading.Thread(target=serve, daemon=True)
    server_thread.start()
    worker = QaStreamWorker(f"http://127.0.0.1:{port}/api", 1, "阻塞问题")
    worker.start()
    try:
        assert accepted.wait(3.0)
        assert worker.isRunning()
        worker.cancel()
        assert worker.wait(2000) is True
        assert not worker.isRunning()
    finally:
        release.set()
        worker.cancel()
        worker.wait(1000)
        srv.close()
        server_thread.join(2.0)


def test_voice_qa_ignores_callbacks_from_an_old_stream_generation(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    import qt_frontend.dialogs.voice_qa_dialog as voice_mod
    from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog

    created: list[Any] = []

    class _FakeStreamWorker(QObject):
        trace_received = pyqtSignal(dict)
        token_received = pyqtSignal(str)
        sql_received = pyqtSignal(dict)
        citations_received = pyqtSignal(list)
        completed = pyqtSignal(dict)
        failed = pyqtSignal(str)

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__()
            self.running = False
            created.append(self)

        def start(self) -> None:
            self.running = True

        def isRunning(self) -> bool:  # noqa: N802 - mirrors QThread API
            return self.running

        def cancel(self) -> None:
            self.running = False

        def wait(self, timeout: int = 0) -> bool:
            self.running = False
            return True

    monkeypatch.setattr(voice_mod, "QaStreamWorker", _FakeStreamWorker)
    dlg = VoiceQADialog(_DummyClient(), {"id": 1, "title": "测试"}, settings={})
    qtbot.addWidget(dlg)
    dlg.ask_question("第一个问题")
    first_worker = created[-1]
    first_card = dlg._current_card
    first_worker.running = False
    dlg.ask_question("第二个问题")
    second_worker = created[-1]
    second_card = dlg._current_card

    first_worker.token_received.emit("过期答案")
    first_worker.completed.emit({"status": "completed"})

    assert first_card is not second_card
    assert first_card.answer_text == ""
    assert second_card.answer_text == ""
    assert not dlg._history
    assert not dlg.send_btn.isEnabled()
    assert not dlg.stop_btn.isHidden()
    assert second_worker.isRunning()
    dlg.close()


def test_meeting_conflict_checks_ignore_stale_out_of_order_responses(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog

    parent = QWidget()
    qtbot.addWidget(parent)
    dlg = MeetingEditDialog(
        _DummyClient(),
        orgs=[],
        rooms=[{"id": 1, "name": "A"}, {"id": 2, "name": "B"}],
        participants=[],
        templates=[],
        settings={},
        meeting=None,
        parent=parent,
    )
    calls: list[Any] = []
    monkeypatch.setattr(dlg._workers, "run", lambda fn, *args, on_ok=None, **kwargs: calls.append(on_ok))
    idx_a = dlg.room_combo.findData(1)
    idx_b = dlg.room_combo.findData(2)

    dlg.room_combo.setCurrentIndex(idx_a)  # old request A
    stale_conflict = calls[-1]
    dlg.room_combo.setCurrentIndex(idx_b)  # newer request B
    current_free = calls[-1]
    assert dlg.conflict_banner.isHidden()
    current_free({"conflict": False})
    stale_conflict({"conflict": True, "message": "A 的过期冲突"})
    assert dlg.conflict_banner.isHidden()
    assert not dlg.force_check.isChecked()

    dlg.room_combo.setCurrentIndex(idx_a)  # old request A2
    stale_free = calls[-1]
    dlg.room_combo.setCurrentIndex(idx_b)  # newer request B2
    current_conflict = calls[-1]
    current_conflict({"conflict": True, "message": "B 当前确实冲突"})
    assert not dlg.conflict_banner.isHidden()
    stale_free({"conflict": False})
    assert not dlg.conflict_banner.isHidden()
    dlg.close()


def test_qt_email_draft_guards_unsaved_edits_on_switch_and_generate(
    qtbot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qt_frontend.dialogs.email_draft_dialog import EmailDraftDialog

    class _EmailClient:
        def __init__(self) -> None:
            self.updated: list[tuple[int, int, dict[str, Any]]] = []
            self.generated: list[dict[str, Any]] = []

        def update_email_draft(self, meeting_id: int, draft_id: int, payload: dict[str, Any]) -> dict[str, Any]:
            self.updated.append((meeting_id, draft_id, payload))
            return {
                "id": draft_id,
                "meeting_id": meeting_id,
                "subject": payload["subject"],
                "recipients": payload["recipients"],
                "body_markdown": payload["body_markdown"],
                "language": "zh",
                "status": "draft",
                "created_at": "2026-01-01T00:00:00",
            }

        def generate_email_draft(self, meeting_id: int, payload: dict[str, Any]) -> dict[str, Any]:
            self.generated.append(payload)
            return {
                "id": 3,
                "meeting_id": meeting_id,
                "subject": "新生成的草稿",
                "recipients": "",
                "body_markdown": "Generated body",
                "language": payload.get("language") or "zh",
                "status": "draft",
                "created_at": "2026-01-01T00:00:00",
            }

    client = _EmailClient()
    monkeypatch.setattr(EmailDraftDialog, "_load_drafts", lambda self, *a, **k: None)
    dlg = EmailDraftDialog(client, {"id": 1, "title": "测试", "participants": []})
    qtbot.addWidget(dlg)
    first = {
        "id": 1,
        "meeting_id": 1,
        "subject": "草稿一",
        "recipients": "a@example.com",
        "body_markdown": "one",
        "language": "zh",
    }
    second = {
        "id": 2,
        "meeting_id": 1,
        "subject": "草稿二",
        "recipients": "b@example.com",
        "body_markdown": "two",
        "language": "en",
    }
    dlg._show_drafts([first, second], select_id=1)
    dlg.body_edit.setPlainText("edited draft one")
    assert dlg._has_unsaved_changes()

    monkeypatch.setattr(dlg, "_ask_unsaved_changes", lambda: "cancel")
    dlg.draft_combo.setCurrentIndex(1)
    assert dlg.draft_combo.currentIndex() == 0
    assert dlg._current_draft_id == 1
    assert dlg.body_edit.toPlainText() == "edited draft one"

    monkeypatch.setattr(dlg, "_ask_unsaved_changes", lambda: "save")
    dlg.draft_combo.setCurrentIndex(1)
    qtbot.waitUntil(lambda: dlg._current_draft_id == 2 and not dlg._transition_in_progress, timeout=3000)
    assert client.updated[-1][1] == 1
    assert client.updated[-1][2]["body_markdown"] == "edited draft one"
    assert dlg._drafts[0]["body_markdown"] == "edited draft one"
    assert dlg.body_edit.toPlainText() == "two"

    dlg.body_edit.setPlainText("unsaved second edit")
    monkeypatch.setattr(dlg, "_ask_unsaved_changes", lambda: "cancel")
    dlg._generate_draft()
    assert not client.generated
    assert dlg._current_draft_id == 2
    assert dlg.body_edit.toPlainText() == "unsaved second edit"

    monkeypatch.setattr(dlg, "_ask_unsaved_changes", lambda: "discard")
    dlg._generate_draft()
    qtbot.waitUntil(lambda: dlg._current_draft_id == 3 and not dlg._generating, timeout=3000)
    assert len(client.generated) == 1
    assert dlg.subject_edit.text() == "新生成的草稿"
    assert not dlg._has_unsaved_changes()
    dlg.close()


def test_wal_backup_failure_does_not_raw_copy_database(
    qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import qt_frontend.views.settings_view as settings_mod
    from qt_frontend.views.settings_view import SettingsInterface

    cfg = SettingsInterface(_DummyClient())
    qtbot.addWidget(cfg)
    src = tmp_path / "meetingmind.db"
    src.write_bytes(b"not a sqlite database: marker-do-not-copy")
    dest = tmp_path / "backup.db"
    cfg._health = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(settings_mod.QFileDialog, "getSaveFileName", lambda *a, **k: (str(dest), ""))
    errors: list[Any] = []
    successes: list[Any] = []
    monkeypatch.setattr(settings_mod, "toast_error", lambda *a, **k: errors.append(a))
    monkeypatch.setattr(settings_mod, "toast_success", lambda *a, **k: successes.append(a))

    cfg._backup_sqlite_db()

    assert errors and not successes
    assert not dest.exists() or dest.read_bytes() != src.read_bytes()


def test_owned_browser_process_is_terminated_then_killed_on_timeout() -> None:
    import desktop_app

    class _Proc:
        def __init__(self) -> None:
            self.terminated = 0
            self.killed = 0
            self.waits: list[float | None] = []

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            self.terminated += 1

        def kill(self) -> None:
            self.killed += 1

        def wait(self, timeout: float | None = None) -> int:
            self.waits.append(timeout)
            if len(self.waits) == 1:
                raise subprocess.TimeoutExpired("browser", timeout)
            return 0

    proc = _Proc()
    desktop_app._stop_owned_browser_process(proc, logging.getLogger("test.qt-review"))  # type: ignore[arg-type]
    assert proc.terminated == 1 and proc.killed == 1
    assert proc.waits == [3.0, 2.0]


def test_browser_tray_exit_invokes_owned_process_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    import desktop_app

    class _FakeProc:
        returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    proc = _FakeProc()
    stopped: list[Any] = []
    monkeypatch.setattr(
        desktop_app,
        "_launch_browser_app_window",
        lambda *_a, **_k: proc,
    )
    monkeypatch.setattr(desktop_app, "get_asset_path", lambda *_a, **_k: None)
    monkeypatch.setattr(
        desktop_app,
        "_stop_owned_browser_process",
        lambda p, _logger, **_k: stopped.append(p),
    )

    class _Menu:
        SEPARATOR = object()

        def __init__(self, *items: Any) -> None:
            self.items = items

    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Menu = _Menu  # type: ignore[attr-defined]
    fake_pystray.MenuItem = lambda *a, **k: (a, k)  # type: ignore[attr-defined]

    class _Icon:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def run(self) -> None:
            return None

        def stop(self) -> None:
            return None

    fake_pystray.Icon = _Icon  # type: ignore[attr-defined]
    fake_image = types.ModuleType("PIL.Image")

    class _Image:
        @staticmethod
        def new(*_a: Any, **_k: Any) -> object:
            return object()

    fake_image.new = _Image.new  # type: ignore[attr-defined]
    fake_image_draw = types.ModuleType("PIL.ImageDraw")

    class _Draw:
        @staticmethod
        def Draw(_img: object) -> Any:
            return types.SimpleNamespace(ellipse=lambda *_a, **_k: None)

    fake_image_draw.Draw = _Draw.Draw  # type: ignore[attr-defined]
    fake_pil = types.ModuleType("PIL")
    fake_pil.Image = fake_image  # type: ignore[attr-defined]
    fake_pil.ImageDraw = fake_image_draw  # type: ignore[attr-defined]
    fake_image.ImageDraw = fake_image_draw  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_image)
    monkeypatch.setitem(sys.modules, "PIL.ImageDraw", fake_image_draw)

    desktop_app._run_browser_tray_mode(
        "http://127.0.0.1:9/",
        Path("."),
        Path("."),
        logging.getLogger("test.qt-review"),
    )
    assert stopped == [proc]


def test_live_transcript_updates_are_incremental_and_preserve_drafts(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """A live segment must patch its row instead of rebuilding both tables and losing cell widgets."""
    from qt_frontend.views.workbench_view import WorkbenchInterface

    wb = WorkbenchInterface(_DummyClient())
    qtbot.addWidget(wb)

    def segment(i: int, text: str | None = None) -> dict[str, Any]:
        return {
            "id": i,
            "meeting_id": 1,
            "seq_no": i,
            "speaker_name": "甲" if i % 2 else "乙",
            "start_time": i * 2.0,
            "end_time": i * 2.0 + 1.5,
            "text": text or f"第{i}句发言",
            "cleaned_text": None,
            "translated_text": f"Sentence {i}",
            "language": "zh",
            "source": "realtime",
        }

    wb._meeting_id = 1
    wb._meeting = _meeting_dict(1, [segment(i) for i in range(1, 4)])
    wb._segments = list(wb._meeting["transcripts"])
    wb._render_transcripts()
    wb._render_bilingual()
    wb.bi_table.item(0, 2).setText("手工校对译文")
    widgets_before = [wb.bi_table.cellWidget(i, 3) for i in range(3)]

    def fail_full_render() -> None:
        raise AssertionError("incremental merge unexpectedly rebuilt the full table")

    monkeypatch.setattr(wb, "_render_transcripts", fail_full_render)
    monkeypatch.setattr(wb, "_render_bilingual", fail_full_render)

    wb._merge_incoming([segment(4)])
    assert len(wb._segments) == wb.tr_table.rowCount() == wb.bi_table.rowCount() == 4
    assert wb.tr_table.item(3, 3).text() == "第4句发言"
    assert wb.bi_table.item(3, 2).text() == "Sentence 4"
    assert wb.bi_table.item(0, 2).text() == "手工校对译文"
    assert all(wb.bi_table.cellWidget(i, 3) is widgets_before[i] for i in range(3))

    changed = segment(2, "已更正的发言")
    changed["cleaned_text"] = "已更正的发言"
    changed["translated_text"] = "Corrected sentence"
    wb._merge_incoming([changed])
    assert wb.tr_table.item(1, 3).text() == "已更正的发言"
    assert wb.bi_table.item(1, 2).text() == "Corrected sentence"
    assert wb.bi_table.item(0, 2).text() == "手工校对译文"
    assert wb.bi_table.cellWidget(0, 3) is widgets_before[0]
    wb.shutdown()

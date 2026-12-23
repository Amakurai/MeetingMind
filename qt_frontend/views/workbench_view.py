"""Meeting Workbench (会议工作台) — Audio/Transcript, Bilingual Simultaneous, Minutes/Versions & Action Items."""

from __future__ import annotations

import html
import mimetypes
import re
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    Action,
    DropDownPushButton,
    FluentIcon as FIF,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TogglePushButton,
    TransparentToolButton,
)

from qt_frontend.api_client import (
    ApiError,
    BackendClient,
    MinutesStreamWorker,
    TranscriptWsWorker,
    run_parallel,
)
from qt_frontend.audio_helper import AudioPlayerBar, WavMicRecorder
from qt_frontend.dialogs.email_draft_dialog import EmailDraftDialog
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog
from qt_frontend.meeting_flow import (
    SAMPLE_TEXT, SAMPLE_TITLE, asr_available, can_seek, engine_description,
    is_reference, is_seed_audio, sample_recording, source_row,
)
from qt_frontend.minutes_editor import apply_cards, read_cards, revision_fields
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    LANG_LABELS,
    MEETING_STATUS_LABELS,
    MINUTES_STATUS_LABELS,
    PRIORITY_LABELS,
    RAG_SOURCE_LABELS,
    SCENE_LABELS,
    apply_dialog_qss,
    apply_surface_qss,
    format_datetime,
    format_diff_html,
    format_seconds,
    make_tag,
    palette_tokens,
    render_markdown_html,
    safe_json_list,
    ui_font,
)
from qt_frontend.ui_utils import (
    WorkerPool,
    confirm_dialog,
    format_error,
    freeze_table,
    make_cell_button,
    make_cell_checkbox,
    make_cell_combo,
    make_crud_cell,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)
from qt_frontend.widgets.floating_caption import FloatingCaptionWindow

from qt_frontend.dialogs.workbench_dialogs import (
    _ActionItemEditDialog,
    _AutonomousAgentDialog,
    _BatchSpeakerDialog,
    _ImportTextDialog,
)


class WorkbenchInterface(QWidget):
    """Full-featured 4-tab Meeting Workbench with live WebSocket, Audio, SSE Minutes, Diff/Rollback & Floating Caption."""

    back_requested = pyqtSignal()
    new_requested = pyqtSignal()
    sample_started = pyqtSignal()
    sample_requested = pyqtSignal(str)
    open_settings_requested = pyqtSignal()
    open_agent_requested = pyqtSignal(int)

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workbenchInterface")
        self._client = client
        self._workers = WorkerPool()
        self._meeting_id: int | None = None
        self._meeting: dict[str, Any] | None = None
        self._segments: list[dict[str, Any]] = []
        self._minutes: dict[str, Any] | None = None
        self._versions: list[dict[str, Any]] = []
        self._action_items: list[dict[str, Any]] = []
        self._templates: list[dict[str, Any]] = []
        self._selected_seg_id: int | None = None
        self._action_filter = ""
        self._compare_after_save = False
        self._minutes_dirty = False
        self._cards_dirty = False
        self._updating_minutes_ui = False
        self._settings: dict[str, Any] = {}
        self._busy = ""
        self._fetch_id = 0
        self._loading = False
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._fit_tables)
        self._closing = False
        self._live_queue: deque[tuple[bytes, float]] = deque()
        self._live_generation = 0
        self._pending_ws_segments: list[dict[str, Any]] = []
        self._live_origin = 0.0
        self._ws_ignored = False
        self._next_action = ""
        self._audio_key = None
        self._ws_meeting_id: int | None = None
        self._last_diff_text: str | None = None
        self._table_revs: dict[int, int] = {0: 0, 1: 0, 2: 0}
        self._fitted_state: dict[int, tuple[int, int, int]] = {}
        self._last_meta_width = -1
        self._defer_flow = False

        self._ws_worker: TranscriptWsWorker | None = None
        self._minutes_worker: MinutesStreamWorker | None = None
        self._floating_win: FloatingCaptionWindow | None = None
        self._qa_dialog: VoiceQADialog | None = None

        self._full_recorder = WavMicRecorder(self)
        self._full_recorder.elapsed_changed.connect(self._on_full_rec_tick)
        self._full_recorder.error_occurred.connect(lambda m: toast_warning(self, "录音失败", m))

        self._live_recorder = WavMicRecorder(self)
        self._live_recorder.chunk_ready.connect(self._on_live_chunk)
        self._live_recorder.error_occurred.connect(lambda m: toast_warning(self, "实时同传失败", m))

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 14)
        root.setSpacing(10)

        # ---- Top Header Bar ----
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.back_btn = TransparentToolButton(FIF.LEFT_ARROW, self)
        self.back_btn.setToolTip("返回会议大厅")
        self.back_btn.clicked.connect(self.back_requested.emit)

        self.title_label = SubtitleLabel("会议工作台", self)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label = CaptionLabel("", self)
        self.meta_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label.setWordWrap(True)

        self.status_combo = ComboBox(self)
        for code, lbl in MEETING_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)
        self.status_combo.setFixedWidth(96)
        self.status_combo.currentIndexChanged.connect(self._on_quick_status_changed)

        self.info_btn = TransparentToolButton(FIF.EDIT, self)
        self.info_btn.setToolTip("编辑会议信息与参会人")
        self.info_btn.clicked.connect(self._edit_meeting_info)
        self.caption_btn = PushButton(FIF.PIN, "悬浮字幕", self)
        self.caption_btn.setToolTip("打开独立置顶实时双语字幕窗口")
        self.caption_btn.clicked.connect(self.open_floating_caption)
        self.qa_btn = PushButton(FIF.CHAT, "语音问答", self)
        self.qa_btn.setToolTip("基于转写、知识库与 SQL 进行流式问答")
        self.qa_btn.clicked.connect(self.open_voice_qa)
        self.auto_agent_btn = PushButton(FIF.ROBOT, "自主 Agent", self)
        self.auto_agent_btn.setToolTip("下达自然语言复合指令或一键全链路闭环调度 9 大工具")
        self.auto_agent_btn.clicked.connect(self.open_autonomous_agent)
        self.email_btn = PushButton(FIF.MAIL, "邮件草稿", self)
        self.email_btn.setToolTip("起草、编辑、导出或通过 SMTP 直接发送跟进邮件")
        self.email_btn.clicked.connect(self.open_email_draft)
        self.gen_minutes_btn = PushButton(FIF.ROBOT, "生成纪要", self)
        self.gen_minutes_btn.clicked.connect(self.run_generate_minutes)
        self.next_btn = PrimaryPushButton(FIF.CHEVRON_RIGHT, "下一步", self)
        self.next_btn.clicked.connect(self._run_next)

        hdr.addWidget(self.back_btn)
        hdr.addWidget(self.title_label, 1)
        hdr.addWidget(self.info_btn)
        hdr.addWidget(self.status_combo)
        hdr.addWidget(self.caption_btn)
        hdr.addWidget(self.qa_btn)
        hdr.addWidget(self.auto_agent_btn)
        hdr.addWidget(self.email_btn)
        root.addLayout(hdr)
        root.addWidget(self.meta_label)

        # ---- 5-Step Full-Workflow Guided Stepper Bar (compact labels so zero clipping at 960px+) ----
        self.flow_bar = QFrame(self)
        self.flow_bar.setObjectName("FlowStepperCard")
        flow_lay = QHBoxLayout(self.flow_bar)
        flow_lay.setContentsMargins(12, 7, 12, 7)
        flow_lay.setSpacing(6)
        flow_lay.addWidget(CaptionLabel("流程", self.flow_bar))
        self.step_transcript_btn = self._make_flow_step("1 转写", "上传录音、开启实时同传或导入文字稿", self.flow_bar)
        self.step_transcript_btn.clicked.connect(lambda: self.go_to("transcript"))
        self.step_minutes_btn = self._make_flow_step("2 纪要", "一键生成结构化纪要并校对修订版本", self.flow_bar)
        self.step_minutes_btn.clicked.connect(lambda: self.go_to("minutes"))
        self.step_bilingual_btn = self._make_flow_step("3 双语", "一键翻译转写与纪要并校对双语译文", self.flow_bar)
        self.step_bilingual_btn.clicked.connect(lambda: self.go_to("bilingual"))
        self.step_actions_btn = self._make_flow_step("4 待办", "核实责任人与截止日期并批量确认待办", self.flow_bar)
        self.step_actions_btn.clicked.connect(lambda: self.go_to("actions"))
        self.step_deliver_btn = self._make_flow_step("5 交付", "起草/发送跟进邮件，并将纪要发布归档入知识库", self.flow_bar)
        self.step_deliver_btn.clicked.connect(self._run_delivery_step)

        for idx, btn in enumerate(
            (
                self.step_transcript_btn,
                self.step_minutes_btn,
                self.step_bilingual_btn,
                self.step_actions_btn,
                self.step_deliver_btn,
            )
        ):
            if idx > 0:
                arr = QLabel("→", self.flow_bar)
                arr.setObjectName("FlowStepArrow")
                flow_lay.addWidget(arr)
            flow_lay.addWidget(btn)
        flow_lay.addStretch(1)
        flow_lay.addWidget(self.next_btn)
        root.addWidget(self.flow_bar)

        # ---- SSE 5-Step Progress Strip (visible during minutes generation) ----
        self.sse_banner = QFrame(self)
        self.sse_banner.setObjectName("SubtleBanner")
        sse_lay = QVBoxLayout(self.sse_banner)
        sse_lay.setContentsMargins(12, 8, 12, 8)
        sse_lay.setSpacing(6)
        sse_top = QHBoxLayout()
        self.sse_step_lbl = StrongBodyLabel("", self.sse_banner)
        self.sse_step_lbl.setWordWrap(True)
        self.sse_pct_lbl = CaptionLabel("0%", self.sse_banner)
        self.sse_pct_lbl.setFont(ui_font(9, mono=True))
        sse_top.addWidget(self.sse_step_lbl, 1)
        sse_top.addWidget(self.sse_pct_lbl)
        self.sse_progress = ProgressBar(self.sse_banner)
        self.sse_progress.setRange(0, 100)
        sse_lay.addLayout(sse_top)
        sse_lay.addWidget(self.sse_progress)
        self.sse_banner.setVisible(False)
        root.addWidget(self.sse_banner)

        # ---- 4-Tab Segmented Bar ----
        tab_bar = QHBoxLayout()
        self.tabs = SegmentedWidget(self)
        self.tabs.addItem("transcript", "1  录音与转写", lambda: self.stack.setCurrentIndex(0))
        self.tabs.addItem("minutes", "2  纪要与版本", lambda: self.stack.setCurrentIndex(2))
        self.tabs.addItem("bilingual", "3  双语对照", lambda: self.stack.setCurrentIndex(1))
        self.tabs.addItem("actions", "4  确认待办", lambda: self.stack.setCurrentIndex(3))
        self.tabs.setCurrentItem("transcript")

        self.ws_status_lbl = CaptionLabel("", self)
        self.refresh_btn = TransparentToolButton(FIF.SYNC, self)
        self.refresh_btn.setToolTip("刷新当前会议数据")
        self.refresh_btn.clicked.connect(self._refresh_clicked)

        tab_bar.addWidget(self.tabs)
        tab_bar.addStretch(1)
        tab_bar.addWidget(self.ws_status_lbl)
        tab_bar.addWidget(self.refresh_btn)
        root.addLayout(tab_bar)

        # ---- Stacked Content ----
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_transcript_tab())
        self.stack.addWidget(self._build_bilingual_tab())
        self.stack.addWidget(self._build_minutes_tab())
        self.stack.addWidget(self._build_actions_tab())
        self.stack.currentChanged.connect(self._update_flow)
        self.stack.currentChanged.connect(lambda: self._resize_timer.start(20))
        self.transcript_split.splitterMoved.connect(lambda *_: self._resize_timer.start(100))
        self.body = QStackedWidget(self)
        self.body.addWidget(self.stack)
        welcome = QFrame(self.body)
        welcome.setObjectName("SectionPanel")
        welcome_lay = QVBoxLayout(welcome)
        welcome_lay.setContentsMargins(40, 24, 40, 24)
        welcome_lay.setSpacing(14)
        welcome_lay.addStretch()
        self.welcome_title = SubtitleLabel("选择或新建一场会议开始全流程", welcome)
        self.welcome_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_title.setWordWrap(True)
        self.welcome_note = BodyLabel(
            "标准闭环：① 录入或上传录音/文字 → ② 一键生成结构化纪要 → ③ 生成双语对照 → ④ 核对并确认待办 → ⑤ 起草邮件并归档入库。",
            welcome,
        )
        self.welcome_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.welcome_note.setWordWrap(True)
        self.welcome_note.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        welcome_lay.addWidget(self.welcome_title)
        welcome_lay.addWidget(self.welcome_note)
        self.welcome_buttons = QWidget(welcome)
        buttons = QHBoxLayout(self.welcome_buttons)
        choose = PrimaryPushButton(FIF.HOME, "去会议中心选会", welcome)
        choose.clicked.connect(self.back_requested.emit)
        create = PushButton(FIF.ADD, "新建会议", welcome)
        create.clicked.connect(self.new_requested.emit)
        sample_btn = PushButton(FIF.PLAY, "用示例文字体验", welcome)
        sample_btn.clicked.connect(lambda: self.sample_requested.emit("text"))
        cfg_btn = PushButton(FIF.SETTING, "调整模型设置", welcome)
        cfg_btn.clicked.connect(self.open_settings_requested.emit)
        buttons.addWidget(choose)
        buttons.addWidget(create)
        buttons.addWidget(sample_btn)
        buttons.addWidget(cfg_btn)
        welcome_lay.addWidget(self.welcome_buttons, 0, Qt.AlignmentFlag.AlignCenter)

        # Quick-resume recent meetings card inside empty Workbench so users don't bounce back to Meetings Center
        self.recent_card = QFrame(welcome)
        self.recent_card.setObjectName("AgentTraceBox")
        self.recent_card.setMaximumWidth(680)
        rc_lay = QVBoxLayout(self.recent_card)
        rc_lay.setContentsMargins(16, 12, 16, 12)
        rc_lay.setSpacing(6)
        rc_hdr = QHBoxLayout()
        rc_hdr.addWidget(StrongBodyLabel("最近会议快捷进入", self.recent_card))
        rc_hdr.addStretch(1)
        rc_hdr.addWidget(CaptionLabel("点击任意会议直接打开工作台", self.recent_card))
        rc_lay.addLayout(rc_hdr)
        self._recent_list_layout = QVBoxLayout()
        self._recent_list_layout.setSpacing(6)
        rc_lay.addLayout(self._recent_list_layout)
        self.recent_card.setVisible(False)
        welcome_lay.addWidget(self.recent_card, 0, Qt.AlignmentFlag.AlignHCenter)

        welcome_lay.addStretch()
        self.body.addWidget(welcome)
        root.addWidget(self.body, 1)

        self._set_loaded_state(False)
        self.refresh_recent_meetings()

    @property
    def has_unsaved_or_recording(self) -> bool:
        return bool(self._minutes_dirty or self._recording() or self.push_txt_edit.text().strip()
                    or self._segment_dirty() or self._has_translation_draft())

    @property
    def busy(self) -> bool:
        return bool(self._busy or self._live_queue)

    def _set_loaded_state(self, loaded: bool) -> None:
        self.body.setCurrentIndex(0 if loaded else 1)
        for w in (self.status_combo, self.info_btn, self.caption_btn, self.qa_btn, self.auto_agent_btn,
                  self.email_btn, self.meta_label, self.flow_bar, self.tabs, self.ws_status_lbl,
                  self.refresh_btn, self.next_btn):
            w.setVisible(loaded)
        self._update_flow()

    @staticmethod
    def _make_flow_step(text: str, tooltip: str, parent: QWidget) -> QPushButton:
        btn = QPushButton(text, parent)
        btn.setObjectName("FlowStepBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        btn.setProperty("stepState", "pending")
        return btn

    @staticmethod
    def _set_step_state(btn: QPushButton, text: str, state: str) -> None:
        if btn.text() != text:
            btn.setText(text)
        if btn.property("stepState") != state:
            btn.setProperty("stepState", state)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
            btn.update()

    def _run_delivery_step(self) -> None:
        if not self._meeting or self.busy or self._loading:
            return
        menu = RoundMenu(parent=self.step_deliver_btn)
        act_email = Action(FIF.MAIL, "起草 / 发送跟进邮件", menu)
        act_email.triggered.connect(lambda: self.open_email_draft(generate=not bool(self._meeting.get("email_drafts"))))
        menu.addAction(act_email)
        if self._minutes:
            act_archive = Action(FIF.LIBRARY, "发布纪要并归档至知识库", menu)
            act_archive.triggered.connect(self._archive_minutes)
            menu.addAction(act_archive)
        menu.exec(self.step_deliver_btn.mapToGlobal(self.step_deliver_btn.rect().bottomLeft()))

    def go_to(self, key: str) -> None:
        index = ("transcript", "bilingual", "minutes", "actions").index(key)
        self.tabs.setCurrentItem(key)
        self.stack.setCurrentIndex(index)
        self._update_flow()

    def _recording(self) -> bool:
        return self._full_recorder.is_recording or self._live_recorder.is_recording

    def _segment_dirty(self) -> bool:
        if not self._selected_seg_id:
            return False
        seg = next((s for s in self._segments if s["id"] == self._selected_seg_id), None)
        if not seg:
            return False
        return any(a.strip() != str(seg.get(b) or "").strip() for a, b in (
            (self.seg_speaker_edit.text(), "speaker_name"), (self.seg_text_edit.toPlainText(), "text"),
            (self.seg_clean_edit.toPlainText(), "cleaned_text"), (self.seg_trans_edit.toPlainText(), "translated_text"),
        ))

    def _translation_drafts(self) -> tuple[dict[int, str], str | None]:
        rows = {}
        for i, seg in enumerate(self._segments):
            cell = self.bi_table.item(i, 2)
            if cell and cell.text() != (seg.get("translated_text") or ""):
                rows[int(seg["id"])] = cell.text()
        minutes = self.bi_min_tgt.toPlainText()
        saved = str((self._minutes or {}).get("translated_markdown") or "").replace("\r\n", "\n")
        return rows, minutes if minutes != saved else None

    def _has_translation_draft(self) -> bool:
        rows, minutes = self._translation_drafts()
        return bool(rows) or minutes is not None

    def can_change_meeting(self) -> bool:
        if self.busy or self._recording():
            toast_warning(self, "请先停止录音或等待当前处理完成")
            return False
        return not self.has_unsaved_or_recording or confirm_dialog(
            self, "保留未保存的内容？", "当前会议有未保存的修改或尚未添加的发言。继续会放弃这些内容。",
            yes_text="放弃并继续", cancel_text="返回保存",
        )

    def _refresh_clicked(self) -> None:
        if self._meeting_id and self.can_change_meeting():
            self.load_meeting(self._meeting_id, discard=True)

    def _set_busy(self, message: str = "") -> None:
        self._busy = message
        self.sse_banner.setVisible(bool(message))
        self.sse_step_lbl.setText(message)
        self.sse_pct_lbl.clear()
        self.sse_progress.setValue(0)
        self.sse_progress.hide()
        self.stack.setEnabled(not message)
        self._update_flow()

    def _update_flow(self) -> None:
        if not self._meeting or self._defer_flow:
            return
        count = len(self._segments)
        translated = sum(bool(s.get("translated_text")) and not is_reference(s["translated_text"]) for s in self._segments)
        pending = sum(a.get("status") == "pending_confirm" for a in self._action_items)
        recording = self._recording()
        active = not (self.busy or self._loading)
        for widget in (self.status_combo, self.info_btn, self.refresh_btn, self.email_btn, self.qa_btn, self.auto_agent_btn):
            widget.setEnabled(active and not recording)
        self.caption_btn.setEnabled(not self._busy and not self._loading)
        if self._floating_win:
            self._floating_win.set_live_state(self._live_recorder.is_recording, active and not recording, len(self._live_queue))
        for control in (self.push_btn, self.push_sp_edit, self.push_txt_edit, self.editor_panel):
            control.setEnabled(active and not recording)
        for page_index in (1, 2, 3):
            self.stack.widget(page_index).setEnabled(not recording and not self._live_queue)
        self.rec_live_btn.setText("停止同传" if self._live_recorder.is_recording else
                                  f"处理中 ({len(self._live_queue)})" if self._live_queue else "实时同传")
        self.gen_minutes_btn.setEnabled(active and bool(count) and not recording)
        self.min_regen_btn.setEnabled(active and bool(count) and not recording)
        self.min_regen_btn.setText("重新生成" if self._minutes else "生成纪要")
        self.min_save_btn.setEnabled(active and bool(self._minutes) and self._minutes_dirty)
        self.min_archive_btn.setEnabled(active and bool(self._minutes))
        self.min_export_btn.setEnabled(active and bool(self._minutes))
        self.min_mode_seg.setEnabled(bool(self._minutes))
        self.min_note_edit.setEnabled(bool(self._minutes))
        if self._minutes:
            ver_txt = "未保存" if self._minutes_dirty else f"v{self._minutes.get('current_version')}"
            ver_tone = "warning" if self._minutes_dirty else "accent"
            self.min_version_label.setText(ver_txt)
            if self.min_version_label.property("tagTone") != ver_tone:
                self.min_version_label.setProperty("tagTone", ver_tone)
                self.min_version_label.style().unpolish(self.min_version_label)
                self.min_version_label.style().polish(self.min_version_label)
            self.min_version_label.setVisible(True)
        else:
            self.min_version_label.setText("")
            self.min_version_label.setVisible(False)
        self.min_status_combo.setEnabled(bool(self._minutes))
        is_minutes = self.bi_stack.currentIndex() == 1
        self.translate_btn.setEnabled(active and bool(self._minutes if is_minutes else count) and not recording)
        self.act_extract_btn.setEnabled(active and bool(count) and not recording)
        self.rec_live_btn.setEnabled(self._live_recorder.is_recording or (active and not recording))
        self.rec_full_btn.setEnabled(self._full_recorder.is_recording or (active and not recording))
        for control in (self.upload_audio_btn, self.import_txt_btn, self.more_btn):
            control.setEnabled(active and not recording)
        self.retrans_btn.setEnabled(bool(self._meeting.get("audio_file_path")))
        for action in (self.organize_btn, self.term_btn, self.speaker_btn, *self.export_actions):
            action.setEnabled(bool(count))
        self._update_meta()
        page = self.stack.currentIndex()
        if self._minutes_dirty:
            action, label = "save", "保存修改"
        elif not count and not self._minutes:
            action, label = ("import", "导入文字") if page != 0 else ("", "")
        elif page == 3:
            selected = sum(chk.isChecked() for _, chk in getattr(self, "_act_checks", []))
            if pending and self._action_filter not in ("", "pending_confirm"):
                action, label = "pending", f"查看待确认 ({pending})"
            elif selected:
                action, label = "confirm", f"确认勾选 ({selected})"
            elif pending:
                action, label = "confirm", f"确认全部 ({pending})"
            elif self._action_items:
                action, label = "email", "生成邮件草稿"
            else:
                action, label = "add", "新增待办"
        elif ((page == 2 and self._minutes and translated == 0)
              or (page == 1 and not is_minutes)) and translated < count and self._has_translation_model():
            action, label = "translate", "翻译转写"
        elif page in (1, 2) and self._minutes:
            action, label = "actions", f"核对待办 ({pending})" if pending else "查看待办"
        elif self._minutes:
            action, label = "minutes", "查看纪要"
        else:
            action, label = "generate", "生成纪要"
        self._next_action = action
        self.translate_btn.setVisible(True)
        self.next_btn.setText(label)
        self.next_btn.setVisible(bool(action))
        self.next_btn.setEnabled(active and not recording)
        self.email_btn.setVisible(action != "email")
        self.gen_minutes_btn.setVisible(bool(count) and not self._minutes and action != "generate")

        # Sync 5-step workflow stepper pills (compact labels)
        published = bool(self._minutes and self._minutes.get("status") == "published")
        self._set_step_state(
            self.step_transcript_btn,
            f"✓ 1 转写({count})" if count else "1 转写",
            "done" if count else "current",
        )
        self._set_step_state(
            self.step_minutes_btn,
            f"✓ 2 纪要(v{self._minutes.get('current_version')})" if self._minutes else "2 纪要",
            "done" if self._minutes else ("current" if count else "pending"),
        )
        bi_done = bool(count and translated >= count)
        self._set_step_state(
            self.step_bilingual_btn,
            f"✓ 3 双语" if bi_done else (f"3 双语({translated}/{count})" if count else "3 双语"),
            "done" if bi_done else ("current" if (self._minutes and not bi_done and self._has_translation_model()) else "pending"),
        )
        act_done = bool(self._action_items) and pending == 0
        self._set_step_state(
            self.step_actions_btn,
            f"✓ 4 待办({len(self._action_items)})" if act_done else (f"4 待办({pending}待确认)" if pending else "4 待办"),
            "done" if act_done else ("warn" if pending else ("current" if self._minutes else "pending")),
        )
        self._set_step_state(
            self.step_deliver_btn,
            "✓ 5 已入库" if published else "5 交付",
            "done" if published else ("current" if (self._minutes and pending == 0) else "pending"),
        )
        for step_btn in (
            self.step_transcript_btn,
            self.step_minutes_btn,
            self.step_bilingual_btn,
            self.step_actions_btn,
            self.step_deliver_btn,
        ):
            step_btn.setEnabled(active and not recording)

    def _has_translation_model(self) -> bool:
        pair = f"{self.bi_src_combo.currentData()}-{self.bi_tgt_combo.currentData()}"
        return self.bi_src_combo.currentData() != self.bi_tgt_combo.currentData() and bool(
            self._settings.get("has_llm_api_key") or pair in self._settings.get("offline_translation_pairs", []))

    def _run_next(self) -> None:
        action = self._next_action
        if self.busy or self._loading:
            return
        if action == "translate":
            self.go_to("bilingual")
            self.bi_mode_seg.setCurrentItem("segs")
            self.bi_stack.setCurrentIndex(0)
            self._run_bilingual_translate()
        elif action == "generate":
            self.run_generate_minutes()
        elif action == "import":
            self.go_to("transcript")
            self._import_dialogue_text()
        elif action == "save":
            self.go_to("minutes")
            self._save_minutes_new_version()
        elif action == "confirm":
            self._batch_confirm_actions()
        elif action == "pending":
            self.act_seg.setCurrentItem("pending_confirm")
            self._set_action_filter("pending_confirm")
        elif action == "add":
            self._edit_action_item(None)
        elif action == "email":
            self.open_email_draft(generate=True)
        elif action:
            self.go_to(action)

    def _start_waiting(self, title: str, note: str) -> None:
        self.title_label.setText("会议工作台")
        self.welcome_title.setText(title)
        self.welcome_note.setText(note)
        self.welcome_buttons.hide()
        self.recent_card.hide()
        self._set_loaded_state(False)

    def refresh_recent_meetings(self) -> None:
        """Populate the 1-click recent meetings list on the Workbench empty state."""
        list_fn = getattr(self._client, "list_meetings", None)
        if self._closing or self._meeting is not None or not callable(list_fn):
            return

        def _ok(meetings: list[dict[str, Any]]) -> None:
            if self._closing or self._meeting is not None:
                return
            while self._recent_list_layout.count():
                item = self._recent_list_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            top5 = list(meetings or [])[:5]
            if not top5:
                self.recent_card.setVisible(False)
                return
            for m in top5:
                mid = int(m["id"])
                title = str(m.get("title") or f"会议 #{mid}")
                scene = SCENE_LABELS.get(str(m.get("scene_type") or ""), "")
                st = MEETING_STATUS_LABELS.get(str(m.get("status") or ""), "")
                tr_cnt = int(m.get("transcript_count") or 0)
                has_min = "已有纪要" if m.get("has_minutes") else "待生成纪要"
                btn = QPushButton(f"#{mid}  {title}    ·    {scene} / {st} · {tr_cnt}句 · {has_min}", self.recent_card)
                btn.setObjectName("AgentPromptChip")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _=False, x=mid: self.load_meeting(x))
                self._recent_list_layout.addWidget(btn)
            self.recent_card.setVisible(self.welcome_buttons.isVisible())

        self._workers.run(self._client.list_meetings, on_ok=_ok)

    def _load_error(self, error: Any) -> None:
        self._loading = False
        self._set_busy()
        self._meeting = None
        self._meeting_id = None
        self._start_waiting("无法打开会议", format_error(error))
        self.welcome_buttons.show()

    def start_sample(self, kind: str, settings: dict[str, Any]) -> None:
        audio = kind == "audio"
        if audio and not self._confirm_asr_target(settings):
            return
        self._stop_ws()
        self._fetch_id += 1
        self._close_aux_windows()
        self._meeting_id = None
        self._meeting = None
        self._settings = settings
        self._busy = "sample"
        self.sample_started.emit()
        self._start_waiting("正在识别示例录音" if audio else "正在导入示例文字",
                            "这段示例录音约 25 秒。首次加载本地模型需要一些时间。" if audio
                            else "正在创建示例会议并导入五句对话文本。")
        def run():
            raw = sample_recording().read_bytes() if audio else None
            meeting = self._client.create_meeting({
                "title": SAMPLE_TITLE + (" · 示例录音" if audio else " · 示例文字"),
                "language": "zh", "target_language": "en", "status": "in_progress",
                "scene_type": "meeting", "scheduled_start": datetime.now().astimezone().isoformat(),
            })
            mid = int(meeting["id"])
            try:
                if audio:
                    result = self._client.upload_audio_bytes(
                        mid, sample_recording().name, raw, language="zh", expected_asr_target=settings.get("asr_target")
                    )
                    if result.get("status") != "transcribed":
                        return mid, result.get("message") or "未能识别录音，可导入文字或重试。"
                else:
                    self._client.import_transcript_text(mid, {"raw_text": SAMPLE_TEXT, "auto_translate": False})
                return mid, ""
            except Exception as exc:
                return mid, format_error(exc)

        def done(result):
            mid, warning = result
            self._set_busy()
            self.load_meeting(mid, discard=True)
            if warning:
                toast_warning(self, "示例会议已创建，录入未完成", warning)

        self._workers.run(run, on_ok=done, on_err=self._load_error)

    # =========================================================================
    # Tab 0: Audio & Transcript Proofreading
    # =========================================================================
    def _build_transcript_tab(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)

        self.audio_bar = AudioPlayerBar(page)
        lay.addWidget(self.audio_bar)

        # Action strip
        tools = QHBoxLayout()
        tools.setSpacing(6)
        self.upload_audio_btn = PushButton(FIF.MUSIC_FOLDER, "上传录音", page)
        self.upload_audio_btn.clicked.connect(self._upload_audio_file)

        self.rec_full_btn = TogglePushButton(FIF.MICROPHONE, "本地录音", page)
        self.rec_full_btn.setFixedHeight(32)
        self.rec_full_btn.clicked.connect(self._toggle_full_recording)

        self.rec_live_btn = TogglePushButton(FIF.SPEAKERS, "实时同传", page)
        self.rec_live_btn.setFixedHeight(32)
        self.rec_live_btn.clicked.connect(self._toggle_live_interpretation)

        self.import_txt_btn = PushButton(FIF.DOCUMENT, "导入文字", page)
        self.import_txt_btn.clicked.connect(self._import_dialogue_text)
        self.more_btn = DropDownPushButton("更多操作", page)
        self.tools_menu = RoundMenu(parent=self.more_btn)
        self.more_btn.setMenu(self.tools_menu)
        self.retrans_btn = Action(FIF.SYNC, "重新识别当前录音", self)
        self.organize_btn = Action(FIF.ALIGNMENT, "整理口语", self)
        self.term_btn = Action(FIF.DICTIONARY, "修正专业术语", self)
        self.speaker_btn = Action(FIF.PEOPLE, "批量修改发言人", self)
        for act, handler in (
            (self.retrans_btn, self._retranscribe_audio), (self.organize_btn, self._organize_transcript),
            (self.term_btn, self._correct_terminology), (self.speaker_btn, self._batch_replace_speaker),
        ):
            act.triggered.connect(handler)
            self.tools_menu.addAction(act)
        self.tools_menu.addSeparator()
        self.export_actions = []
        for code in ("srt", "txt", "json"):
            act = Action(FIF.DOWNLOAD, f"导出 {code.upper()}", self)
            act.triggered.connect(lambda _=False, fmt=code: self._export_transcript(fmt))
            self.tools_menu.addAction(act)
            self.export_actions.append(act)

        for b in (self.upload_audio_btn, self.rec_full_btn, self.rec_live_btn, self.import_txt_btn, self.more_btn):
            tools.addWidget(b)
        tools.addStretch(1)
        tools.addWidget(self.gen_minutes_btn)
        lay.addLayout(tools)

        self.input_hint = CaptionLabel("", page)
        self.input_hint.setWordWrap(True)
        lay.addWidget(self.input_hint)
        self.empty_input = QFrame(page)
        self.empty_input.setObjectName("SectionPanel")
        empty = QVBoxLayout(self.empty_input)
        empty.setContentsMargins(40, 20, 40, 20)
        empty.setSpacing(10)
        empty.addStretch(1)
        self.empty_title = SubtitleLabel("记录第一句发言", self.empty_input)
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_title.setWordWrap(True)
        self.empty_help = BodyLabel("上传一段会议录音、导入多行文字，或直接在下方输入发言。", self.empty_input)
        self.empty_help.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_help.setWordWrap(True)
        self.empty_help.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        empty.addWidget(self.empty_title)
        empty.addWidget(self.empty_help)
        self.retry_btn = PushButton(FIF.SYNC, "重新识别当前录音", self.empty_input)
        self.retry_btn.clicked.connect(self._retranscribe_audio)
        empty.addWidget(self.retry_btn, 0, Qt.AlignmentFlag.AlignCenter)
        empty.addStretch(1)
        lay.addWidget(self.empty_input, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal, page)
        self.transcript_split = splitter
        splitter.setChildrenCollapsible(False)
        self.tr_table = TableWidget(splitter)
        self.tr_table.setColumnCount(4)
        self.tr_table.setHorizontalHeaderLabels(["序号", "时间", "发言人", "转写内容  ·  选中一行校对"])
        self.tr_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tr_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tr_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tr_table.verticalHeader().setVisible(False)
        self.tr_table.setBorderVisible(True)
        self.tr_table.setBorderRadius(8)
        self.tr_table.itemSelectionChanged.connect(self._on_tr_selected)
        self.tr_table.cellClicked.connect(self._on_tr_cell_clicked)
        hdr = self.tr_table.horizontalHeader()
        for i, width in enumerate((70, 112, 126)):
            hdr.setSectionResizeMode(i, QHeaderView.ResizeMode.Fixed)
            self.tr_table.setColumnWidth(i, width)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tr_table.setWordWrap(True)
        self.tr_table.verticalHeader().setMinimumSectionSize(48)
        self.tr_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        self.editor_panel = QFrame(splitter)
        self.editor_panel.setObjectName("SectionPanel")
        self.editor_panel.setMinimumWidth(326)
        self.editor_panel.setMaximumWidth(415)
        panel = QVBoxLayout(self.editor_panel)
        panel.setContentsMargins(12, 10, 12, 10)
        panel.setSpacing(6)
        line = QHBoxLayout()
        self.seg_meta_lbl = StrongBodyLabel("", self.editor_panel)
        close = TransparentToolButton(FIF.CLOSE, self.editor_panel)
        close.setToolTip("收起校对面板")
        close.clicked.connect(self._close_editor)
        line.addWidget(self.seg_meta_lbl, 1)
        line.addWidget(close)
        panel.addLayout(line)
        scroll = QScrollArea(self.editor_panel)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        right = QWidget(scroll)
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(1, 0, 8, 0)
        r_lay.setSpacing(6)
        self.seg_speaker_edit = LineEdit(right)
        self.seg_speaker_edit.setPlaceholderText("说话人姓名")
        self.seg_text_edit = PlainTextEdit(right)
        self.seg_text_edit.setPlaceholderText("转写原文")
        self.seg_text_edit.setMinimumHeight(68)
        self.seg_text_edit.setMaximumHeight(92)
        self.seg_clean_edit = PlainTextEdit(right)
        self.seg_clean_edit.setPlaceholderText("口语整理/术语纠偏后的文本")
        self.seg_clean_edit.setMinimumHeight(64)
        self.seg_clean_edit.setMaximumHeight(86)
        self.seg_trans_edit = PlainTextEdit(right)
        self.seg_trans_edit.setPlaceholderText("目标语种双语译文")
        self.seg_trans_edit.setMinimumHeight(60)
        self.seg_trans_edit.setMaximumHeight(82)

        r_lay.addWidget(CaptionLabel("说话人", right))
        r_lay.addWidget(self.seg_speaker_edit)
        r_lay.addSpacing(2)
        r_lay.addWidget(CaptionLabel("转写原文", right))
        r_lay.addWidget(self.seg_text_edit)
        r_lay.addSpacing(2)
        r_lay.addWidget(CaptionLabel("校对稿（优先用于纪要）", right))
        r_lay.addWidget(self.seg_clean_edit)
        r_lay.addSpacing(2)
        r_lay.addWidget(CaptionLabel("双语译文", right))
        r_lay.addWidget(self.seg_trans_edit)
        r_lay.addSpacing(4)

        seg_btns = QHBoxLayout()
        self.seg_save_btn = PrimaryPushButton(FIF.SAVE, "保存校对", right)
        self.seg_save_btn.clicked.connect(self._save_selected_segment)
        self.seg_merge_btn = PushButton("向下合并", right)
        self.seg_merge_btn.clicked.connect(self._merge_selected_segment)
        self.seg_del_btn = PushButton(FIF.DELETE, "删除", right)
        self.seg_del_btn.clicked.connect(self._delete_selected_segment)
        seg_btns.addWidget(self.seg_save_btn)
        seg_btns.addWidget(self.seg_merge_btn)
        seg_btns.addWidget(self.seg_del_btn)
        r_lay.addStretch()
        scroll.setWidget(right)
        panel.addWidget(scroll, 1)
        panel.addLayout(seg_btns)
        splitter.addWidget(self.tr_table)
        splitter.addWidget(self.editor_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        self.editor_panel.hide()
        lay.addWidget(splitter, 1)

        push_row = QHBoxLayout()
        push_row.setSpacing(6)
        self.push_sp_edit = LineEdit(page)
        self.push_sp_edit.setPlaceholderText("发言人")
        self.push_sp_edit.setFixedWidth(117)
        self.push_txt_edit = LineEdit(page)
        self.push_txt_edit.setPlaceholderText("输入一句发言，按回车添加，例如「请张经理在周五前提交接口测试报告。」")
        self.push_txt_edit.returnPressed.connect(self._push_realtime_line)
        self.push_btn = PrimaryPushButton(FIF.SEND, "添加发言", page)
        self.push_btn.clicked.connect(self._push_realtime_line)
        push_row.addWidget(self.push_sp_edit)
        push_row.addWidget(self.push_txt_edit, 1)
        push_row.addWidget(self.push_btn)
        lay.addLayout(push_row)
        return page

    # =========================================================================
    # Tab 1: Bilingual Simultaneous & Translation Proofreading
    # =========================================================================
    def _build_bilingual_tab(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.bi_src_combo = ComboBox(page)
        self.bi_tgt_combo = ComboBox(page)
        for code in ("zh", "en", "ja"):
            self.bi_src_combo.addItem(LANG_LABELS[code], userData=code)
            self.bi_tgt_combo.addItem(LANG_LABELS[code], userData=code)
        self.bi_src_combo.setFixedWidth(124)
        self.bi_tgt_combo.setFixedWidth(124)

        self.translate_btn = PushButton(FIF.LANGUAGE, "翻译转写", page)
        self.translate_btn.clicked.connect(self._run_bilingual_translate)

        self.bi_mode_seg = SegmentedWidget(page)
        self.bi_mode_seg.addItem("segs", "转写双语对照", lambda: self.bi_stack.setCurrentIndex(0))
        self.bi_mode_seg.addItem("mins", "纪要双语对照", lambda: self.bi_stack.setCurrentIndex(1))
        self.bi_mode_seg.setCurrentItem("segs")

        bar.addWidget(CaptionLabel("源语:", page))
        bar.addWidget(self.bi_src_combo)
        bar.addWidget(CaptionLabel("→ 目标语:", page))
        bar.addWidget(self.bi_tgt_combo)
        bar.addWidget(self.translate_btn)
        bar.addStretch(1)
        bar.addWidget(self.bi_mode_seg)
        lay.addLayout(bar)

        self.translation_hint = CaptionLabel("", page)
        self.translation_hint.setWordWrap(True)
        lay.addWidget(self.translation_hint)
        self.bi_stack = QStackedWidget(page)
        self.bi_stack.currentChanged.connect(self._refresh_translation_hint)
        self.bi_src_combo.currentIndexChanged.connect(self._refresh_translation_hint)
        self.bi_tgt_combo.currentIndexChanged.connect(self._refresh_translation_hint)

        # Sub 0: Transcript bilingual side-by-side table
        self.bi_table = TableWidget(page)
        self.bi_table.setColumnCount(4)
        self.bi_table.setHorizontalHeaderLabels(["时间 · 说话人", "源语原文", "目标语译文（双击可编辑）", "保存"])
        self.bi_table.verticalHeader().setVisible(False)
        self.bi_table.setBorderVisible(True)
        self.bi_table.setBorderRadius(8)
        bh = self.bi_table.horizontalHeader()
        bh.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.bi_table.setColumnWidth(0, 162)
        self.bi_table.setWordWrap(True)
        self.bi_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.bi_table.verticalHeader().setMinimumSectionSize(58)
        bh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        bh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        bh.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.bi_table.setColumnWidth(3, 84)
        self.bi_stack.addWidget(self.bi_table)

        # Sub 1: Minutes bilingual split
        min_bi = QWidget(page)
        mb_lay = QVBoxLayout(min_bi)
        mb_lay.setContentsMargins(0, 0, 0, 0)
        mb_lay.setSpacing(6)
        mb_split = QSplitter(Qt.Orientation.Horizontal, min_bi)
        self.bi_min_src = QTextBrowser(mb_split)
        self.bi_min_src.setObjectName("MarkdownViewer")
        right_wrap = QWidget(mb_split)
        rw_lay = QVBoxLayout(right_wrap)
        rw_lay.setContentsMargins(0, 0, 0, 0)
        rw_lay.setSpacing(6)
        self.bi_min_tgt = PlainTextEdit(right_wrap)
        self.bi_min_tgt.setPlaceholderText("生成纪要后，可点击“翻译纪要”或直接在此校对译文。")
        save_bi_min = PrimaryPushButton(FIF.SAVE, "保存纪要译文", right_wrap)
        save_bi_min.clicked.connect(self._save_translated_minutes)
        rw_lay.addWidget(self.bi_min_tgt, 1)
        rw_lay.addWidget(save_bi_min, 0, Qt.AlignmentFlag.AlignRight)
        mb_split.addWidget(self.bi_min_src)
        mb_split.addWidget(right_wrap)
        mb_lay.addWidget(mb_split, 1)
        self.bi_stack.addWidget(min_bi)

        lay.addWidget(self.bi_stack, 1)
        return page

    # =========================================================================
    # Tab 2: Minutes Editor, Visual Cards, Version History & Diff / Rollback
    # =========================================================================
    def _build_minutes_tab(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.min_tpl_combo = ComboBox(page)
        self.min_tpl_combo.setMinimumWidth(210)
        self.min_status_combo = ComboBox(page)
        for code, lbl in MINUTES_STATUS_LABELS.items():
            self.min_status_combo.addItem(lbl, userData=code)
        self.min_status_combo.setFixedWidth(94)
        self.min_status_combo.currentIndexChanged.connect(self._mark_minutes_dirty)

        self.min_regen_btn = PushButton(FIF.ROBOT, "重新生成", page)
        self.min_regen_btn.setToolTip("按所选模板生成新的草稿版本，保留旧版")
        self.min_regen_btn.clicked.connect(self.run_generate_minutes)
        self.min_archive_btn = PushButton(FIF.LIBRARY, "发布入库", page)
        self.min_archive_btn.setToolTip("将当前版本发布为知识库中的历史纪要")
        self.min_archive_btn.clicked.connect(self._archive_minutes)
        self.min_mode_seg = SegmentedWidget(page)
        self.min_mode_seg.addItem("preview", "预览", lambda: self._switch_minutes_mode(0))
        self.min_mode_seg.addItem("cards", "卡片编辑", lambda: self._switch_minutes_mode(1))
        self.min_mode_seg.addItem("markdown", "Markdown", lambda: self._switch_minutes_mode(2))
        self.min_mode_seg.setCurrentItem("preview")

        bar.addWidget(self.min_tpl_combo)
        bar.addWidget(self.min_status_combo)
        bar.addWidget(self.min_regen_btn)
        bar.addWidget(self.min_archive_btn)
        self.min_export_btn = DropDownPushButton(FIF.DOWNLOAD, "导出", page)
        export_menu = RoundMenu(parent=self.min_export_btn)
        for text, fmt in (("网页文件 (.html)", "html"), ("Markdown (.md)", "md")):
            item = Action(FIF.DOCUMENT, text, export_menu)
            item.triggered.connect(lambda _=False, ext=fmt: self._export_minutes(ext))
            export_menu.addAction(item)
        self.min_export_btn.setMenu(export_menu)
        bar.addWidget(self.min_export_btn)
        bar.addStretch(1)
        lay.addLayout(bar)

        split = QSplitter(Qt.Orientation.Horizontal, page)

        left = QWidget(split)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(8)

        self.min_version_label = make_tag("", "accent")
        self.min_version_label.setVisible(False)
        self.min_enter_edit_btn = PushButton(FIF.EDIT, "编辑纪要", left)
        self.min_enter_edit_btn.setFixedHeight(28)
        self.min_enter_edit_btn.setToolTip("切换到结构化卡片编辑模式修订纪要内容")
        self.min_enter_edit_btn.clicked.connect(lambda: (self.min_mode_seg.setCurrentItem("cards"), self._switch_minutes_mode(1)))
        min_header = QHBoxLayout()
        min_header.setContentsMargins(0, 0, 8, 0)
        min_header.setSpacing(8)
        min_header.addWidget(self.min_mode_seg)
        min_header.addStretch(1)
        min_header.addWidget(self.min_enter_edit_btn)
        min_header.addWidget(self.min_version_label)
        l_lay.addLayout(min_header)
        self.min_stack = QStackedWidget(left)
        # 0: Preview
        self.min_preview = QTextBrowser(left)
        self.min_preview.setObjectName("MarkdownViewer")
        self.min_preview.setOpenExternalLinks(True)
        self.min_stack.addWidget(self.min_preview)

        # 1: Visual Cards Bidirectional Editor
        card_scroll = QScrollArea(left)
        card_scroll.setWidgetResizable(True)
        card_scroll.setFrameShape(QFrame.Shape.NoFrame)
        card_body = QWidget(card_scroll)
        cf = QFormLayout(card_body)
        cf.setSpacing(8)
        self.card_title_edit = LineEdit(card_body)
        self.card_summary_edit = PlainTextEdit(card_body)
        self.card_summary_edit.setFixedHeight(80)
        self.card_sections_edit = PlainTextEdit(card_body)
        self.card_sections_edit.setPlaceholderText("以“### 章节标题”开头，下方填写要点")
        self.card_sections_edit.setMinimumHeight(140)
        self.card_decisions_edit = PlainTextEdit(card_body)
        self.card_decisions_edit.setPlaceholderText("每行一条关键决议")
        self.card_decisions_edit.setFixedHeight(84)
        self.card_risks_edit = PlainTextEdit(card_body)
        self.card_risks_edit.setPlaceholderText("每行一条风险与阻塞项")
        self.card_risks_edit.setFixedHeight(84)
        self.card_title_edit.textChanged.connect(self._mark_cards_dirty)
        self.card_summary_edit.textChanged.connect(self._mark_cards_dirty)
        self.card_sections_edit.textChanged.connect(self._mark_cards_dirty)
        self.card_decisions_edit.textChanged.connect(self._mark_cards_dirty)
        self.card_risks_edit.textChanged.connect(self._mark_cards_dirty)
        cf.addRow("纪要标题", self.card_title_edit)
        cf.addRow("执行摘要", self.card_summary_edit)
        cf.addRow("议题章节", self.card_sections_edit)
        cf.addRow("关键决议", self.card_decisions_edit)
        cf.addRow("风险与问题", self.card_risks_edit)
        card_scroll.setWidget(card_body)
        self.min_stack.addWidget(card_scroll)

        # 2: Markdown Source Editor
        self.min_md_edit = PlainTextEdit(left)
        self.min_md_edit.setFont(ui_font(10, mono=True))
        self.min_md_edit.textChanged.connect(self._mark_minutes_dirty)
        self.min_stack.addWidget(self.min_md_edit)

        l_lay.addWidget(self.min_stack, 1)

        self.min_save_bar = QWidget(left)
        save_row = QHBoxLayout(self.min_save_bar)
        save_row.setContentsMargins(0, 0, 0, 0)
        save_row.setSpacing(8)
        self.min_note_edit = LineEdit(self.min_save_bar)
        self.min_note_edit.setPlaceholderText("变更说明（选填），例如 补充决议的理由")
        self.min_note_edit.textChanged.connect(self._mark_minutes_dirty)
        self.min_save_btn = PrimaryPushButton(FIF.SAVE, "保存为新版本", self.min_save_bar)
        self.min_save_btn.clicked.connect(self._save_minutes_new_version)
        save_row.addWidget(self.min_note_edit, 1)
        save_row.addWidget(self.min_save_btn)
        self.min_save_bar.setVisible(False)
        l_lay.addWidget(self.min_save_bar)

        # Right: Version History + Diff + Rollback
        right = QFrame(split)
        right.setObjectName("SectionPanel")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(12, 10, 12, 10)
        r_lay.setSpacing(8)
        self.min_side_seg = SegmentedWidget(right)
        self.min_side_seg.addItem("basis", "生成依据", lambda: self.min_side_stack.setCurrentIndex(0))
        self.min_side_seg.addItem("history", "版本历史", lambda: self.min_side_stack.setCurrentIndex(1))
        self.min_side_seg.setCurrentItem("basis")
        r_lay.addWidget(self.min_side_seg)
        self.min_side_stack = QStackedWidget(right)
        self.evidence_browser = QTextBrowser(right)
        self.evidence_browser.setObjectName("MarkdownViewer")
        self.min_side_stack.addWidget(self.evidence_browser)
        history = QWidget(right)
        history_layout = QVBoxLayout(history)
        history_layout.setContentsMargins(0, 0, 0, 0)
        history_layout.setSpacing(6)
        self.min_side_stack.addWidget(history)
        r_lay.addWidget(self.min_side_stack, 1)

        self.ver_table = TableWidget(right)
        self.ver_table.setColumnCount(3)
        self.ver_table.setHorizontalHeaderLabels(["版本", "变更说明", "时间"])
        self.ver_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ver_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ver_table.verticalHeader().setVisible(False)
        self.ver_table.setMaximumHeight(180)
        self.ver_table.itemSelectionChanged.connect(self._preview_selected_version)
        vh = self.ver_table.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        vh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        vh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        history_layout.addWidget(self.ver_table)

        diff_ctl = QHBoxLayout()
        diff_ctl.setSpacing(6)
        self.v1_combo = ComboBox(right)
        self.v2_combo = ComboBox(right)
        self.diff_btn = PushButton(FIF.HISTORY, "对比", right)
        self.diff_btn.clicked.connect(self._run_version_diff)
        self.rollback_btn = PushButton(FIF.RETURN, "回滚", right)
        self.rollback_btn.setToolTip("将纪要回滚至当前选中行版本")
        self.rollback_btn.clicked.connect(self._rollback_selected_version)
        diff_ctl.addWidget(self.v1_combo, 1)
        diff_ctl.addWidget(CaptionLabel("vs", right))
        diff_ctl.addWidget(self.v2_combo, 1)
        diff_ctl.addWidget(self.diff_btn)
        diff_ctl.addWidget(self.rollback_btn)
        history_layout.addLayout(diff_ctl)

        self.diff_browser = QTextBrowser(right)
        self.diff_browser.setObjectName("MarkdownViewer")
        self.diff_browser.setPlainText("选择两个历史版本点击“对比”查看逐行差异。")
        history_layout.addWidget(self.diff_browser, 1)

        split.addWidget(left)
        split.addWidget(right)
        split.setChildrenCollapsible(False)
        right.setMinimumWidth(315)
        left.setMinimumWidth(367)
        split.setSizes([635, 355])
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)
        return page

    # =========================================================================
    # Tab 3: Action Items Confirmation
    # =========================================================================
    def _build_actions_tab(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.act_seg = SegmentedWidget(page)
        self.act_seg.addItem("all", "全部", lambda: self._set_action_filter(""))
        self.act_seg.addItem("pending_confirm", "待确认", lambda: self._set_action_filter("pending_confirm"))
        self.act_seg.addItem("confirmed", "已确认", lambda: self._set_action_filter("confirmed"))
        self.act_seg.addItem("in_progress", "进行中", lambda: self._set_action_filter("in_progress"))
        self.act_seg.addItem("completed", "已完成", lambda: self._set_action_filter("completed"))
        self.act_seg.setCurrentItem("all")

        self.act_extract_btn = PushButton(FIF.ROBOT, "从转写提取", page)
        self.act_extract_btn.clicked.connect(self._extract_action_items)
        self.act_batch_btn = PushButton(FIF.ACCEPT, "批量确认", page)
        self.act_batch_btn.setToolTip("批量确认勾选或全部待确认待办事项")
        self.act_batch_btn.clicked.connect(self._batch_confirm_actions)
        self.act_add_btn = PushButton(FIF.ADD, "新增待办", page)
        self.act_add_btn.clicked.connect(lambda: self._edit_action_item(None))

        bar.addWidget(self.act_seg)
        bar.addStretch(1)
        bar.addWidget(self.act_extract_btn)
        bar.addWidget(self.act_batch_btn)
        bar.addWidget(self.act_add_btn)
        lay.addLayout(bar)

        self.act_table = TableWidget(page)
        self.act_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.act_table.setColumnCount(8)
        self.act_table.setHorizontalHeaderLabels(["选", "待办事项", "负责人", "优先级", "状态", "截止日期", "查看出处", "操作"])
        self.act_table.verticalHeader().setVisible(False)
        self.act_table.setBorderVisible(True)
        self.act_table.setBorderRadius(8)
        ah = self.act_table.horizontalHeader()
        ah.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(0, 42)
        ah.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ah.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ah.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(3, 92)
        ah.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(4, 114)
        ah.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        ah.setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        ah.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(7, 92)
        lay.addWidget(self.act_table, 1)
        return page

    # =========================================================================
    # Data Loading & WebSocket Sync
    # =========================================================================
    def _close_aux_windows(self) -> None:
        self.audio_bar.stop()
        self._audio_key = None
        for name in ("_floating_win", "_qa_dialog"):
            child = getattr(self, name)
            if child is not None:
                child.close()
                setattr(self, name, None)

    def _clear_editor_transient_state(self) -> None:
        self._selected_seg_id = None
        self.editor_panel.hide()
        self.seg_meta_lbl.clear()
        for widget in (self.seg_speaker_edit, self.seg_text_edit, self.seg_clean_edit, self.seg_trans_edit):
            widget.clear()
        self.min_note_edit.clear()
        self._last_diff_text = None
        self.diff_browser.setPlainText("保存第二版后，可以对比两次修改。")

    def reset_to_empty(self) -> None:
        self._fetch_id += 1
        self._live_generation += 1
        self._loading = False
        self._meeting_id = None
        self._meeting = None
        self._live_queue.clear()
        self._pending_ws_segments.clear()
        # Clear the meeting id before flushing recorders so a final live chunk
        # cannot enqueue an upload for the meeting that is being discarded.
        self._full_recorder.stop_full_recording()
        self._live_recorder.stop_chunk_stream()
        self._stop_ws()
        self._close_aux_windows()
        self._minutes = None
        self._segments = []
        self._versions = []
        self._action_items = []
        self._minutes_dirty = False
        self._cards_dirty = False
        self._busy = ""
        self._ws_ignored = False
        self._compare_after_save = False
        self._next_action = ""
        self.push_txt_edit.clear()
        self.push_sp_edit.clear()
        self._clear_editor_transient_state()
        self.bi_min_src.clear()
        self.bi_min_tgt.clear()
        self.title_label.setText("会议工作台")
        self.welcome_title.setText("选择或新建一场会议开始全流程")
        self.welcome_note.setText("标准闭环：① 录入或上传录音/文字 → ② 一键生成结构化纪要 → ③ 生成双语对照 → ④ 核对并确认待办 → ⑤ 起草邮件并归档入库。")
        self.welcome_buttons.show()
        self._set_busy()
        self._set_loaded_state(False)
        self.refresh_recent_meetings()

    def load_meeting(self, meeting_id: int, *, discard: bool = False) -> None:
        meeting_id = int(meeting_id)
        changed = self._meeting_id != meeting_id or self._meeting is None
        self._pending_ws_segments.clear()
        self._fetch_id += 1
        request_id = self._fetch_id
        if changed:
            self._stop_ws()
            self._close_aux_windows()
            self._meeting = None
            self._minutes = None
            self._segments = []
            self._action_items = []
            self._action_filter = ""
            self.act_seg.setCurrentItem("all")
            self.go_to("transcript")
            self.bi_mode_seg.setCurrentItem("segs")
            self.bi_stack.setCurrentIndex(0)
            self._select_minutes_page()
            self._start_waiting("正在打开会议", "加载转写、纪要和待办…")
        if changed or discard:
            self.push_txt_edit.clear()
            self.push_sp_edit.clear()
            self._clear_editor_transient_state()
            self._minutes_dirty = self._cards_dirty = False
        self._meeting_id = meeting_id
        self._loading = True
        self._update_flow()

        def fetch():
            return run_parallel(
                lambda: self._client.get_meeting(meeting_id),
                lambda: self._client.list_minutes_versions(meeting_id),
                self._client.list_templates,
                self._client.get_settings,
            )

        def done(result) -> None:
            if request_id != self._fetch_id or self._closing:
                return
            self._loading = False
            meeting, versions, self._templates, self._settings = result
            keep_minutes = self._minutes_dirty and not changed and not discard
            keep_editor = self._segment_dirty() and not changed and not discard
            drafts, translation = self._translation_drafts() if not (changed or discard) else ({}, None)
            self._meeting = meeting
            self._action_items = list(meeting.get("action_items") or [])
            self._versions = versions
            self._segments = list(meeting.get("transcripts") or [])
            with freeze_table(self):
                self._defer_flow = True
                try:
                    minutes_html: str | None = None
                    if not keep_minutes:
                        self._minutes = meeting.get("minutes")
                        minutes_html = self._render_minutes(meeting.get("agent_runs") or [])
                    if not keep_editor:
                        self._selected_seg_id = None
                        self.editor_panel.hide()
                    self._render_meeting_header(meeting)
                    self._render_bilingual(drafts=drafts, minutes_html=minutes_html)
                    if translation is not None:
                        self.bi_min_tgt.setPlainText(translation)
                    self._render_transcripts()
                    self._render_versions()
                    self._render_action_items()
                finally:
                    self._defer_flow = False
                self._set_loaded_state(True)
            pending_ws = self._pending_ws_segments
            self._pending_ws_segments = []
            if pending_ws:
                self._merge_incoming(pending_ws)
            if changed:
                self.tr_table.scrollToTop()
                self.bi_table.scrollToTop()
            if self._ws_meeting_id != meeting_id:
                self._start_ws(meeting_id)
            QTimer.singleShot(0, self._fit_tables)

        def failed(error) -> None:
            if request_id != self._fetch_id or self._closing:
                return
            self._loading = False
            if changed:
                self._pending_ws_segments.clear()
                self._load_error(error)
            else:
                self._update_flow()
                pending_ws = self._pending_ws_segments
                self._pending_ws_segments = []
                if pending_ws:
                    self._merge_incoming(pending_ws)
                toast_error(self, "刷新失败，已保留当前内容", format_error(error))

        self._workers.run(fetch, on_ok=done, on_err=failed)

    def _update_meta(self) -> None:
        m = self._meeting or {}
        if not m:
            return
        title = str(m.get("title") or "")
        self.title_label.setToolTip(title)
        self.title_label.setText(self.title_label.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(125, self.title_label.width() - 3)
        ))
        scene = SCENE_LABELS.get(str(m.get("scene_type") or ""), "会议")
        names = {"zh": "中文", "en": "英文", "ja": "日文"}
        src, tgt = m.get("language"), m.get("target_language")
        context = f"{scene}   ·   {names.get(src, src)} → {names.get(tgt, tgt)}   ·   {len(self._segments)} 句转写"
        if self._minutes:
            context += f"   ·   纪要 v{self._minutes.get('current_version')}"
        context += f"   ·   {len(self._action_items)} 项待办"
        self.meta_label.setText(context)
        self.meta_label.setToolTip(" / ".join(x for x in (m.get("organization_name"), m.get("room_name"), m.get("host_name")) if x))
        self.input_hint.setText(
            "这是预置案例，短录音与示例文字稿不逐句对应。要验证时间定位，请回到大厅识别示例录音。"
            if is_seed_audio(m) else
            "点时间回听，点内容校对。语音识别不区分发言人，可手动补充姓名。"
            if any(can_seek(m, s) for s in self._segments) else
            "已导入文字，未指定的时间按发言长度估算。点选一句即可修改。"
            if self._segments and all(s.get("source") == "import" for s in self._segments) else
            "实时发言会同步到悬浮字幕。点击任意一行校对。" if self._segments else "上传录音、开启实时同传，或直接在下方输入发言。"
        )
        self.input_hint.setToolTip("")
        self.empty_input.setVisible(not self._segments)
        self.transcript_split.setVisible(bool(self._segments))
        audio = bool(m.get("audio_file_path"))
        self.retry_btn.setVisible(audio)
        self.empty_title.setText("已保存录音，尚无转写" if audio else "记录第一句发言")
        self.empty_help.setText(
            "可重新识别录音，也可以导入文字或在下方直接添加发言。"
            if audio else "上传会议录音、导入多行文字，或直接在下方输入一句发言。"
        )
        has_model = asr_available(self._settings)
        self.rec_live_btn.setToolTip("按停顿分段识别，有翻译模型时同步翻译" if has_model else "需要本地语音模型或已配置的语音服务")
        self.ws_status_lbl.setToolTip("实时文字和同传字幕的连接状态，与语音模型是否可用无关")

    def apply_settings(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings or {})
        if self._meeting is not None:
            self._update_meta()
            self._refresh_translation_hint()
            self._update_flow()

    def _render_meeting_header(self, m: dict[str, Any]) -> None:
        self._update_meta()
        self.status_combo.blockSignals(True)
        for i in range(self.status_combo.count()):
            if self.status_combo.itemData(i) == m.get("status"):
                self.status_combo.setCurrentIndex(i)
                break
        self.status_combo.blockSignals(False)
        for combo, key in ((self.bi_src_combo, "language"), (self.bi_tgt_combo, "target_language")):
            combo.blockSignals(True)
            for i in range(combo.count()):
                if combo.itemData(i) == m.get(key):
                    combo.setCurrentIndex(i)
                    break
            combo.blockSignals(False)
        self._refresh_translation_hint()
        self.audio_bar.setVisible(bool(m.get("audio_file_path")))
        audio_key = (m["id"], m.get("audio_file_path"))
        if audio_key != self._audio_key:
            self._audio_key = audio_key
            if m.get("audio_file_path"):
                self.audio_bar.load_audio(
                    self._client.get_meeting_audio_url(int(m["id"])), duration_sec=float(m.get("audio_duration_sec") or 0.0),
                    label="示例片段" if is_seed_audio(m) else "会议录音",
                )
            else:
                self.audio_bar.load_audio(None)
        self.min_tpl_combo.blockSignals(True)
        self.min_tpl_combo.clear()
        self.min_tpl_combo.addItem("默认场景模板", userData=None)
        for template in self._templates:
            self.min_tpl_combo.addItem(str(template.get("name") or ""), userData=int(template["id"]))
        for i in range(self.min_tpl_combo.count()):
            if self.min_tpl_combo.itemData(i) == m.get("template_id"):
                self.min_tpl_combo.setCurrentIndex(i)
                break
        self.min_tpl_combo.blockSignals(False)

    def _start_ws(self, meeting_id: int) -> None:
        self._stop_ws()
        ws = TranscriptWsWorker(self._client.get_transcript_ws_url(meeting_id))
        self._ws_worker = ws
        self._ws_meeting_id = meeting_id
        self.ws_status_lbl.setText("正在连接字幕…")
        ws.connection_changed.connect(
            lambda ok, w=ws: self._on_ws_status(w, ok)
        )
        ws.segment_received.connect(
            lambda seg, replace, w=ws: self._on_ws_segment(seg, replace) if self._ws_worker is w else None
        )
        ws.start()

    def _on_ws_status(self, worker: TranscriptWsWorker, ok: bool) -> None:
        if self._ws_worker is not worker:
            return
        try:
            self.ws_status_lbl.setText("字幕已连接" if ok else "字幕重连中…")
        except RuntimeError:
            pass

    def _stop_ws(self) -> None:
        if self._ws_worker is not None:
            worker, self._ws_worker = self._ws_worker, None
            self._ws_meeting_id = None
            worker.stop()
            if not worker.wait(100):
                worker.setParent(self)
                worker.finished.connect(worker.deleteLater)

    def _on_ws_segment(self, seg: dict[str, Any], replace_existing: bool) -> None:
        if (self._closing or self._ws_ignored or not self._meeting_id
                or seg.get("meeting_id", self._meeting_id) != self._meeting_id):
            return
        if replace_existing:
            if self.has_unsaved_or_recording:
                toast_warning(self, "文字稿已更新", "请保存修改后刷新。")
                return
            self.load_meeting(self._meeting_id)
            return
        if self._loading:
            self._pending_ws_segments.append(seg)
            return
        self._merge_incoming([seg])

    def _merge_incoming(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        old_segments = self._segments
        old = {int(s["id"]): s for s in old_segments}
        incoming = {
            int(s["id"]): s
            for s in rows
            if s.get("id") and s.get("meeting_id", self._meeting_id) == self._meeting_id
        }
        incoming = {key: value for key, value in incoming.items() if old.get(key) != value}
        if not incoming:
            return
        drafts, _ = self._translation_drafts()
        merged = dict(old)
        merged.update(incoming)
        new_segments = sorted(merged.values(), key=lambda s: (s.get("seq_no", 0), s["id"]))

        # Streaming usually appends a row or edits the tail. Update those rows in
        # place instead of rebuilding every hidden table and cell widget per message.
        old_order_kept = len(new_segments) >= len(old_segments) and all(
            new_segments[i].get("id") == old_segments[i].get("id")
            for i in range(len(old_segments))
        )
        self._segments = new_segments
        if old_order_kept:
            changed_indices = [
                i for i, segment in enumerate(old_segments)
                if int(segment["id"]) in incoming
            ]
            self._apply_incremental_segments(
                changed_indices,
                new_segments[len(old_segments):],
                drafts,
            )
        else:
            self._render_transcripts()
            self._render_bilingual(update_minutes=False, drafts=drafts)
        self._update_flow()
        self.tr_table.scrollToBottom()
        if self.bi_table.isVisible():
            self.bi_table.scrollToBottom()

    def _apply_incremental_segments(
        self,
        changed_indices: list[int],
        appended: list[dict[str, Any]],
        drafts: dict[int, str],
    ) -> None:
        """Patch only changed/appended rows, preserving existing cell widgets and selection."""
        old_count = len(self._segments) - len(appended)
        self.tr_table.blockSignals(True)
        try:
            with freeze_table(self.tr_table), freeze_table(self.bi_table):
                if appended:
                    self.tr_table.setRowCount(len(self._segments))
                    self.bi_table.setRowCount(len(self._segments))
                for i in changed_indices:
                    segment = self._segments[i]
                    self._set_transcript_row(i, segment)
                    self._update_bilingual_row(i, segment, drafts.get(int(segment["id"])))
                for offset, segment in enumerate(appended):
                    i = old_count + offset
                    self._set_transcript_row(i, segment)
                    self._set_bilingual_row(i, segment)
        finally:
            self.tr_table.blockSignals(False)
        if changed_indices or appended:
            self._table_revs[0] += 1
            self._table_revs[1] += 1
            self._resize_timer.start(30)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "body"):
            self._resize_timer.start(90)

    def _fit_tables(self) -> None:
        if self._closing:
            return
        if self.width() != self._last_meta_width:
            self._last_meta_width = self.width()
            self._update_meta()
        for key, table, columns in ((0, self.tr_table, (3,)), (1, self.bi_table, (1, 2)), (2, self.act_table, (1,))):
            if not table.isVisible():
                continue
            state = (table.viewport().width(), table.rowCount(), self._table_revs[key])
            if self._fitted_state.get(key) == state:
                continue
            self._fitted_state[key] = state
            min_h = max(table.verticalHeader().minimumSectionSize(), 44 if key == 2 else 48)
            metrics = table.fontMetrics()
            with freeze_table(table):
                for row in range(table.rowCount()):
                    height = min_h
                    for column in columns:
                        item = table.item(row, column)
                        if item and item.text():
                            bounds = metrics.boundingRect(
                                0, 0, max(60, table.columnWidth(column) - 46), 10000,
                                Qt.TextFlag.TextWordWrap, item.text(),
                            )
                            height = max(height, bounds.height() + 22)
                    table.setRowHeight(row, height)
        self.ws_status_lbl.setVisible(self.width() > 865 and self._meeting is not None)

    def _set_transcript_row(self, i: int, s: dict[str, Any]) -> None:
        num = QTableWidgetItem(str(s.get("seq_no") or i + 1))
        num.setData(Qt.ItemDataRole.UserRole, int(s["id"]))
        self.tr_table.setItem(i, 0, num)
        playable = can_seek(self._meeting or {}, s)
        when = QTableWidgetItem(("▶  " if playable else "") + format_seconds(s.get("start_time")))
        when.setToolTip("点击回听这句话" if playable else "此句没有对应的录音位置")
        self.tr_table.setItem(i, 1, when)
        speaker = QTableWidgetItem(str(s.get("speaker_name") or "发言人"))
        speaker.setToolTip(speaker.text())
        self.tr_table.setItem(i, 2, speaker)
        content = QTableWidgetItem(str(s.get("cleaned_text") or s.get("text") or ""))
        content.setToolTip(str(s.get("text") or ""))
        self.tr_table.setItem(i, 3, content)

    def _render_transcripts(self) -> None:
        self.tr_table.blockSignals(True)
        try:
            with freeze_table(self.tr_table):
                self.tr_table.clearSelection()
                self.tr_table.setRowCount(len(self._segments))
                for i, s in enumerate(self._segments):
                    self._set_transcript_row(i, s)
                    if self._selected_seg_id == s.get("id"):
                        self.tr_table.selectRow(i)
        finally:
            self.tr_table.blockSignals(False)
        self._table_revs[0] += 1
        self._resize_timer.start(30)

    def _on_tr_cell_clicked(self, row: int, col: int) -> None:
        if col == 1 and 0 <= row < len(self._segments):
            seg = self._segments[row]
            if can_seek(self._meeting or {}, seg):
                self.audio_bar.seek_and_play(float(seg.get("start_time") or 0.0))
            else:
                toast_info(self, "此句没有对应的录音位置")

    def _close_editor(self) -> None:
        if self._segment_dirty() and not confirm_dialog(self, "放弃本句修改？", "校对内容尚未保存。", yes_text="放弃"):
            return
        self._selected_seg_id = None
        self.editor_panel.hide()
        self.tr_table.clearSelection()
        self._resize_timer.start(30)

    def _on_tr_selected(self) -> None:
        rows = self.tr_table.selectionModel().selectedRows()
        if not rows:
            return
        index = rows[0].row()
        if not 0 <= index < len(self._segments):
            return
        seg = self._segments[index]
        if self._selected_seg_id == seg.get("id"):
            return
        if self._segment_dirty() and not confirm_dialog(self, "放弃本句修改？", "校对内容尚未保存。", yes_text="放弃"):
            previous = next((i for i, s in enumerate(self._segments) if s["id"] == self._selected_seg_id), None)
            if previous is not None:
                self.tr_table.selectRow(previous)
            return
        self._selected_seg_id = int(seg["id"])
        self.editor_panel.show()
        self.seg_meta_lbl.setText(f"校对第 {index+1} 句  ·  {format_seconds(seg.get('start_time'))} – {format_seconds(seg.get('end_time'))}")
        self.seg_speaker_edit.setText(str(seg.get("speaker_name") or ""))
        self.seg_text_edit.setPlainText(str(seg.get("text") or ""))
        self.seg_clean_edit.setPlainText(str(seg.get("cleaned_text") or ""))
        self.seg_trans_edit.setPlainText(str(seg.get("translated_text") or ""))
        self._resize_timer.start(30)

    def _save_selected_segment(self) -> None:
        if not self._meeting_id or not self._selected_seg_id:
            toast_info(self, "请先选择一句转写")
            return
        if not self.seg_text_edit.toPlainText().strip():
            self.seg_text_edit.setFocus()
            toast_warning(self, "原句不能为空，移除本句请使用删除")
            return
        if self._has_translation_draft():
            self.go_to("bilingual")
            toast_warning(self, "请先保存双语对照中修改过的译文")
            return
        mid, sid = self._meeting_id, self._selected_seg_id
        payload = {
            "speaker_name": self.seg_speaker_edit.text().strip() or "发言人",
            "text": self.seg_text_edit.toPlainText().strip(),
            "cleaned_text": self.seg_clean_edit.toPlainText().strip() or None,
            "translated_text": self.seg_trans_edit.toPlainText().strip() or None,
        }
        self._write("正在保存校对…", lambda: self._client.update_transcript(mid, sid, payload),
                    lambda _: self._finish_segment_edit("句段校对已保存"))

    def _finish_segment_edit(self, message: str) -> None:
        self._selected_seg_id = None
        self.editor_panel.hide()
        toast_success(self, message, "已有纪要保持原样，需要时可重新生成。" if self._minutes else "")
        if self._meeting_id:
            self.load_meeting(self._meeting_id)

    def _merge_selected_segment(self) -> None:
        mid, sid = self._meeting_id, self._selected_seg_id
        if not mid or not sid or not self._check_edits():
            return
        if self._segments and self._segments[-1].get("id") == sid:
            toast_info(self, "已是最后一句，无法向下合并")
            return
        if not confirm_dialog(self, "合并相邻两句？", "合并后使用本句的发言人和起始时间。", yes_text="合并"):
            return
        self._write("正在合并…", lambda: self._client.merge_transcript_next(mid, sid),
                    lambda _: self._finish_segment_edit("已与下一句合并"))

    def _delete_selected_segment(self) -> None:
        mid, sid = self._meeting_id, self._selected_seg_id
        if not mid or not sid or not self._check_edits():
            return
        if not confirm_dialog(self, "删除转写句段", "确定删除当前选中的转写句段吗？", yes_text="删除"):
            return
        self._write("正在删除…", lambda: self._client.delete_transcript(mid, sid),
                    lambda _: self._finish_segment_edit("已删除句段"))

    def _confirm_asr_target(self, settings: dict[str, Any]) -> bool:
        target = str(settings.get("asr_target") or "")
        if target.startswith(("openai_whisper|", "doubao_asr|")):
            return confirm_dialog(
                self, "使用云端语音识别？", f"录音将发送到 {target.partition('|')[2]}。请确认可以将这段音频交给该服务处理。",
                yes_text="继续识别",
            )
        return True

    def _write(self, description: str, operation, on_saved, *, ignore_ws: bool = False) -> None:
        if self.busy or not self._meeting_id or self._loading or self._recording():
            return
        self._ws_ignored = ignore_ws
        self._set_busy(description)
        def done(value):
            self._ws_ignored = False
            self._set_busy()
            on_saved(value)
        def fail(exc):
            self._ws_ignored = False
            self._set_busy()
            toast_error(self, "操作未完成", format_error(exc))
        self._workers.run(operation, on_ok=done, on_err=fail)

    def _push_realtime_line(self) -> None:
        mid = self._meeting_id
        if not mid or self.busy or self._loading or self._recording():
            return
        txt = self.push_txt_edit.text().strip()
        if not txt:
            self.push_txt_edit.setFocus()
            return
        payload = {
            "speaker_name": self.push_sp_edit.text().strip() or "发言人", "text": txt,
            "language": (self._meeting or {}).get("language") or "zh",
            "auto_translate": self._has_translation_model(),
        }
        def saved(rows):
            self._merge_incoming(rows)
            if self.push_txt_edit.text().strip() == txt:
                self.push_txt_edit.clear()
            self.push_txt_edit.setFocus()
            if self._minutes:
                toast_info(self, "已添加发言", "现有纪要保留原版，可在纪要页重新生成。")
        self._write("正在添加发言并同步字幕…", lambda: self._client.push_realtime_transcript(mid, payload), saved)

    def _confirm_upload(self) -> bool:
        m = self._meeting or {}
        if m.get("audio_file_path") and not confirm_dialog(
            self, "替换当前录音？", "每场会议只保留一份主录音。确认后，成功上传的新录音将替换原文件。",
            yes_text="替换录音",
        ):
            return False
        if self._segments and not confirm_dialog(
            self, "这场会议已有文字稿", "识别成功后会替换原稿和校对记录。若要保留原稿，请取消并新建会议。",
            yes_text="识别成功后替换",
        ):
            return False
        return self._confirm_asr_target(self._settings)

    def _upload_audio_file(self) -> None:
        if not self._meeting_id or self.busy or not self._check_edits():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择会议录音文件", "", "音频文件 (*.wav *.mp3 *.m4a *.flac *.ogg *.webm);;所有文件 (*.*)",
        )
        if path and self._confirm_upload():
            fp = Path(path)
            self._upload_recording(fp.name, fp.read_bytes)

    def _upload_recording(self, name: str, read) -> None:
        mid, m = self._meeting_id, self._meeting or {}
        replace = bool(self._segments)
        target = self._settings.get("asr_target")
        def upload():
            return self._client.upload_audio_bytes(
                mid, name, read(), content_type=mimetypes.guess_type(name)[0] or "audio/wav",
                language=m.get("language"), expected_audio=m.get("audio_file_path"),
                replace_existing=replace, expected_asr_target=target,
            )
        self._write("正在保存并识别录音，首次加载模型需要一点时间…", upload, self._audio_completed, ignore_ws=True)

    def _audio_completed(self, result: dict[str, Any]) -> None:
        if result.get("status") == "transcribed":
            toast_success(self, f"识别完成，共 {len(result.get('segments') or [])} 句", "请核对人名和时间。")
        else:
            toast_warning(self, "未生成新转写", str(result.get("message") or "请检查录音或识别设置。"))
        if self._meeting_id:
            self.load_meeting(self._meeting_id)

    def _toggle_full_recording(self) -> None:
        if self._full_recorder.is_recording:
            wav = self._full_recorder.stop_full_recording()
            self.rec_full_btn.setChecked(False)
            self.rec_full_btn.setText("本地录音")
            self._update_flow()
            if not wav:
                toast_warning(self, "录音过短", "未采集到有效音频。")
                return
            self._upload_recording(f"recording_{self._meeting_id}.wav", lambda: wav)
            return
        if not self._meeting_id or self._recording() or not self._check_edits() or not self._confirm_upload():
            self.rec_full_btn.setChecked(False)
            return
        started = self._full_recorder.start_full_recording()
        self.rec_full_btn.setChecked(started)
        self.rec_full_btn.setText("停止 0s" if started else "本地录音")
        self._update_flow()

    def _on_full_rec_tick(self, sec: int) -> None:
        if self._full_recorder.is_recording:
            self.rec_full_btn.setText(f"停止 {sec}s")

    def _toggle_live_interpretation(self) -> None:
        if self._live_recorder.is_recording:
            self._live_recorder.stop_chunk_stream()
            self.rec_live_btn.setChecked(False)
            self._update_flow()
            toast_info(self, "已停止实时同传收音", "正在处理剩余语音，请稍候。" if self._live_queue else "")
            return
        self.rec_live_btn.setChecked(False)
        if (not self._meeting_id or self._closing or self.busy or self._loading
                or self._recording() or not self._check_edits()):
            return
        if not asr_available(self._settings):
            toast_warning(self, "尚未配置语音识别", "请用下方输入框添加发言，或到后台管理配置语音服务。")
            return
        if not self._confirm_asr_target(self._settings):
            return
        self._live_origin = max((float(s.get("end_time") or 0.0) for s in self._segments), default=0.0)
        if self._live_recorder.start_chunk_stream(chunk_sec=4.0):
            self.rec_live_btn.setChecked(True)
            self.rec_live_btn.setText("停止同传")
            self._update_flow()
            toast_info(self, "同传收音中", "按语音停顿分段识别，字幕同步到悬浮窗。")

    def _on_live_chunk(self, wav: bytes, offset_sec: float) -> None:
        if not self._meeting_id or self._closing:
            return
        # Keep the in-flight chunk at the head. Slower recognition must not
        # reorder speech or lose the last buffered phrase when recording stops.
        self._live_queue.append((wav, self._live_origin + offset_sec))
        self._update_flow()
        if len(self._live_queue) == 1:
            self._upload_next_chunk()

    def _upload_next_chunk(self) -> None:
        wav, offset_sec = self._live_queue[0]
        generation = self._live_generation
        self._workers.run(
            self._client.upload_live_audio_chunk,
            self._meeting_id,
            wav,
            speaker_name="现场发言",
            language=(self._meeting or {}).get("language"),
            auto_translate=self._has_translation_model(),
            offset_sec=offset_sec,
            on_ok=lambda res: self._handle_live_chunk_res(res) if generation == self._live_generation else None,
            on_err=lambda e: (
                toast_warning(self, "实时分片转写异常", format_error(e))
                if generation == self._live_generation else None
            ),
            on_finally=lambda: self._live_done(generation),
        )

    def _live_done(self, generation: int) -> None:
        if generation != self._live_generation or self._closing:
            return
        if not self._live_queue:
            self._update_flow()
            return
        self._live_queue.popleft()
        if self._live_queue:
            self._upload_next_chunk()
        self._update_flow()

    def _handle_live_chunk_res(self, res: dict[str, Any]) -> None:
        if self._closing:
            return
        if res.get("segments"):
            self._merge_incoming(res["segments"])
            if self._floating_win and self._floating_win.isVisible():
                self._floating_win.update_caption(res["segments"][-1])
        elif res.get("status") in ("audio_only", "unavailable"):
            if self._live_recorder.is_recording:
                self._toggle_live_interpretation()
            toast_warning(self, "未配置可用实时 ASR 引擎", str(res.get("message") or ""))

    def _retranscribe_audio(self) -> None:
        mid, m = self._meeting_id, self._meeting or {}
        if not mid or not m.get("audio_file_path") or self.busy or not self._check_edits():
            return
        replace = bool(self._segments)
        if replace and not confirm_dialog(
            self, "重新识别当前录音？", "仅在成功识别后替换整份文字稿和人工校对。失败时保留原文。",
            yes_text="重新识别并替换",
        ):
            return
        if not self._confirm_asr_target(self._settings):
            return
        self._write("正在重新识别录音…", lambda: self._client.retranscribe_audio(
            mid, expected_audio=m.get("audio_file_path"), replace_existing=replace,
            expected_updated_at=m.get("updated_at"), expected_asr_target=self._settings.get("asr_target"),
        ), self._audio_completed, ignore_ws=True)

    def _import_dialogue_text(self) -> None:
        mid = self._meeting_id
        if not mid or not self._check_edits():
            return
        dlg = _ImportTextDialog(self.window())
        dlg.replace_chk.setVisible(bool(self._segments))
        if dlg.exec():
            payload = dlg.get_payload()
            if payload["replace_existing"] and not confirm_dialog(
                self, "替换全部文字稿？", "原文字稿和人工校对会被删除。", yes_text="替换",
            ):
                return
            self._write(
                "正在导入文字…", lambda: self._client.import_transcript_text(mid, payload),
                lambda segs: (toast_success(self, f"已导入 {len(segs)} 句发言"), self.load_meeting(mid)), ignore_ws=True,
            )

    def _check_edits(self) -> bool:
        if self._segment_dirty():
            self.go_to("transcript")
            toast_warning(self, "请先保存本句校对，或收起校对面板放弃修改")
            return False
        if self._has_translation_draft():
            self.go_to("bilingual")
            toast_warning(self, "请先保存修改过的译文")
            return False
        if self._minutes_dirty:
            self.go_to("minutes")
            toast_warning(self, "请先将纪要修改保存为新版本")
            return False
        return True

    def _organize_transcript(self) -> None:
        mid = self._meeting_id
        if mid and self._check_edits():
            self._write("正在整理口语…", lambda: self._client.organize_transcript(mid),
                        lambda r: (toast_success(self, "口语整理完成", str(r.get("summary") or "")),
                                   self.load_meeting(mid)))

    def _correct_terminology(self) -> None:
        mid = self._meeting_id
        if mid and self._check_edits():
            self._write("正在核对专业术语…", lambda: self._client.correct_terminology(mid),
                        lambda r: (toast_success(self, f"已修正 {r.get('corrected_count', 0)} 处术语表达"),
                                   self.load_meeting(mid)))

    def _batch_replace_speaker(self) -> None:
        mid = self._meeting_id
        if not mid or not self._check_edits():
            return
        dlg = _BatchSpeakerDialog([str(s.get("speaker_name") or "") for s in self._segments], self.window())
        if dlg.exec():
            payload = dlg.get_payload()
            self._write("正在更新发言人…", lambda: self._client.batch_replace_speaker(mid, payload),
                        lambda r: (toast_success(self, f"已更新 {r.get('updated_count', 0)} 条发言人署名"),
                                   self.load_meeting(mid)))

    def _export_transcript(self, fmt: str) -> None:
        if not self._meeting_id:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出转写字幕", f"meeting_{self._meeting_id}_transcript.{fmt}", f"*.{fmt}")
        if not path:
            return
        self._workers.run(
            self._client.export_transcript,
            self._meeting_id,
            fmt,
            on_ok=lambda raw: (Path(path).write_bytes(raw), toast_success(self, "导出成功", Path(path).name)),
            on_err=lambda e: toast_error(self, "导出失败", format_error(e)),
        )

    # =========================================================================
    # Bilingual Tab Operations
    # =========================================================================
    def _refresh_translation_hint(self) -> None:
        if not self._meeting:
            return
        src, dst = self.bi_src_combo.currentData(), self.bi_tgt_combo.currentData()
        is_minutes = self.bi_stack.currentIndex() == 1
        if src == dst:
            hint = "源语言和目标语言相同，请选择不同语种。"
        elif self._settings.get("has_llm_api_key"):
            hint = "优先使用已配置的文本模型。请核对人名、数字和日期。"
        elif self._has_translation_model():
            hint = "使用本地翻译模型。请核对人名、数字和日期。"
        else:
            hint = "当前语种未配置翻译模型。词表只能替换短语，请勿当作完整翻译。"
        if is_minutes and not self._minutes:
            hint = "请先生成会议纪要，再翻译正文。"
        elif not is_minutes and not self._segments:
            hint = "请先录入会议内容。"
        elif not is_minutes:
            count = sum(bool(s.get("translated_text")) and not is_reference(s["translated_text"]) for s in self._segments)
            if count > 0 and not self._settings.get("has_llm_api_key") and not self._has_translation_model():
                hint = (
                    f"已译 {count} / {len(self._segments)} 句   ·   "
                    "当前未配置外部翻译模型，点击「翻译转写」重译时将仅提供词表参考（建议在「模型与设置」配置 LLM）。"
                )
            else:
                hint = f"已译 {count} / {len(self._segments)} 句   ·   " + hint
        self.translation_hint.setText(hint)
        self.translate_btn.setText("翻译纪要" if is_minutes else "翻译转写")
        self._update_flow()

    def _update_bilingual_row(
        self,
        i: int,
        s: dict[str, Any],
        draft: str | None = None,
    ) -> None:
        meta = QTableWidgetItem(f"{format_seconds(s.get('start_time'))} · {s.get('speaker_name') or '发言人'}")
        src = QTableWidgetItem(str(s.get("cleaned_text") or s.get("text") or ""))
        tgt = QTableWidgetItem(str(draft if draft is not None else (s.get("translated_text") or "")))
        for item in (meta, src):
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        for j, item in enumerate((meta, src, tgt)):
            item.setToolTip(item.text())
            self.bi_table.setItem(i, j, item)

    def _set_bilingual_row(self, i: int, s: dict[str, Any]) -> None:
        sid = int(s["id"])
        self._update_bilingual_row(i, s)
        wrapper = QWidget(self.bi_table)
        wrapper.setObjectName("TableCellWrap")
        btn = make_cell_button("保存", wrapper, tooltip="保存这一句的译文", height=26)
        btn.clicked.connect(lambda _=False, row=i, x=sid: self._save_bilingual_row(row, x))
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(5, 4, 5, 4)
        layout.addWidget(btn)
        self.bi_table.setCellWidget(i, 3, wrapper)

    def _render_bilingual(
        self,
        *,
        update_minutes: bool = True,
        drafts: dict[int, str] | None = None,
        minutes_html: str | None = None,
    ) -> None:
        with freeze_table(self.bi_table):
            self.bi_table.setRowCount(0)
            self.bi_table.setRowCount(len(self._segments))
            for i, seg in enumerate(self._segments):
                self._set_bilingual_row(i, seg)
                if drafts and int(seg["id"]) in drafts:
                    self.bi_table.item(i, 2).setText(drafts[int(seg["id"])])
        self._table_revs[1] += 1
        if update_minutes:
            if minutes_html is None:
                minutes_html = render_markdown_html((self._minutes or {}).get("markdown_content") or "尚未生成纪要。")
            self.bi_min_src.setHtml(minutes_html)
            self.bi_min_tgt.setPlainText(str((self._minutes or {}).get("translated_markdown") or ""))
            self.bi_min_tgt.setReadOnly(not self._minutes)
        self._refresh_translation_hint()
        self._resize_timer.start(30)

    def _save_bilingual_row(self, row: int, seg_id: int) -> None:
        mid = self._meeting_id
        if not mid or self.busy:
            return
        item = self.bi_table.item(row, 2)
        if not item or row >= len(self._segments) or self._segments[row]["id"] != seg_id:
            return
        text = item.text().strip()
        def saved(updated):
            seg = next((s for s in self._segments if s.get("id") == seg_id), None)
            if not seg:
                return
            if self._selected_seg_id == seg_id and self.seg_trans_edit.toPlainText() == str(seg.get("translated_text") or ""):
                self.seg_trans_edit.setPlainText(text)
            seg.update(updated)
            index = self._segments.index(seg)
            cell = self.bi_table.item(index, 2)
            if cell and cell.text().strip() == text:
                cell.setText(text)
                cell.setToolTip(text)
                self._table_revs[1] += 1
                self.bi_table.resizeRowToContents(index)
            self._refresh_translation_hint()
            toast_success(self, "译文已保存")
        self._write("正在保存译文…", lambda: self._client.update_transcript(mid, seg_id, {"translated_text": text}), saved)

    def _run_bilingual_translate(self) -> None:
        mid = self._meeting_id
        if not mid or self.busy or not self._check_edits():
            return
        minutes_only = self.bi_stack.currentIndex() == 1
        src, dst = self.bi_src_combo.currentData(), self.bi_tgt_combo.currentData()
        if src == dst:
            toast_warning(self, "请选择不同的源语言和目标语言")
            return
        if (minutes_only and not self._minutes) or (not minutes_only and not self._segments):
            toast_info(self, "请先生成纪要" if minutes_only else "请先录入会议内容")
            return
        if not self._has_translation_model() and not confirm_dialog(
            self, "当前语种未配置翻译模型", "只能做词表替换，结果会明确标注为参考。仍要继续吗？", yes_text="查看词表参考"
        ):
            return
        has_translation = self._minutes.get("translated_markdown") if minutes_only else any(
            s.get("translated_text") for s in self._segments
        )
        if has_translation and not confirm_dialog(
            self, "重新翻译？", "本次会替换当前视图的已有译文，包括手动校对过的内容。", yes_text="重新翻译"
        ):
            return
        payload = {
            "source_language": src, "target_language": dst, "include_minutes": minutes_only,
            "include_transcripts": not minutes_only, "polish": True,
        }
        def saved(result):
            texts = [result.get("translated_markdown")] if minutes_only else [
                seg.get("translated_text") for seg in result.get("segments", [])
            ]
            if any(is_reference(text) for text in texts):
                toast_warning(self, "有内容仅供参考，请核对", result.get("summary", ""))
            else:
                toast_success(self, "纪要翻译完成" if minutes_only else f"已翻译 {result.get('translated_count', 0)} 句")
            self.load_meeting(mid)
        self._write("正在翻译纪要…" if minutes_only else "正在逐句翻译…", lambda: self._client.translate_meeting(mid, payload), saved)

    def _save_translated_minutes(self) -> None:
        mid = self._meeting_id
        if not mid or not self._minutes:
            toast_warning(self, "暂无可保存纪要")
            return
        if self._minutes_dirty:
            toast_warning(self, "请先保存纪要正文")
            return
        payload = {
            "expected_version": self._minutes.get("current_version"),
            "translated_markdown": self.bi_min_tgt.toPlainText(),
            "change_note": "校对双语纪要译文",
        }
        def saved(result):
            self._minutes = result
            self.load_meeting(mid)
            toast_success(self, "纪要译文已保存")
        self._write("正在保存译文…", lambda: self._client.update_meeting_minutes(mid, payload), saved)

    # =========================================================================
    # Minutes SSE Generation, Bidirectional Cards, Versioning & Diff/Rollback
    # =========================================================================
    def run_generate_minutes(self) -> None:
        if not self._meeting_id or self._loading or self.busy or self._recording():
            return
        if not self._segments:
            toast_info(self, "请先添加发言或上传录音")
            self.go_to("transcript")
            return
        if self.push_txt_edit.text().strip():
            toast_warning(self, "还有一句发言没有添加，请先按回车添加或清空")
            self.go_to("transcript")
            self.push_txt_edit.setFocus()
            return
        if (self._minutes_worker and self._minutes_worker.isRunning()) or not self._check_edits():
            return
        self._set_busy("正在准备转写和模板…")
        self.sse_progress.show()
        self._ws_ignored = True
        payload = {
            "expected_version": int((self._minutes or {}).get("current_version") or 0),
            "template_id": self.min_tpl_combo.currentData(),
            "extract_actions": True,
        }
        worker = MinutesStreamWorker(self._client.api_base, self._meeting_id, payload)
        self._minutes_worker = worker
        worker.step_progress.connect(self._on_minutes_sse_step)
        worker.completed.connect(self._on_minutes_sse_done)
        worker.failed.connect(self._on_minutes_sse_failed)
        worker.start()

    def _on_minutes_sse_step(self, step_idx: int, trace: dict[str, Any]) -> None:
        step = int(trace.get("step") or step_idx + 1)
        finished = step if trace.get("status") == "completed" else step - 1
        self.sse_progress.setValue(finished * 20)
        self.sse_pct_lbl.setText(f"{finished * 20}%")
        self.sse_step_lbl.setText(f"{step}/5   {trace.get('label', '正在生成纪要')}")

    def _select_minutes_page(self, history: bool = False) -> None:
        self.min_mode_seg.setCurrentItem("preview")
        self.min_stack.setCurrentIndex(0)
        self.min_side_seg.setCurrentItem("history" if history else "basis")
        self.min_side_stack.setCurrentIndex(1 if history else 0)

    def _on_minutes_sse_done(self, result: dict[str, Any]) -> None:
        self._ws_ignored = False
        self._client.mark_mutated()
        self._set_busy()
        version = result["minutes"]["current_version"]
        count = sum(item.get("status") == "pending_confirm" for item in result.get("action_items", []))
        toast_success(self, f"已生成纪要草稿 v{version}", f"{count} 项待办待确认，可先核对内容再发布。")
        self._select_minutes_page()
        self.go_to("minutes")
        if self._meeting_id:
            self.load_meeting(self._meeting_id)

    def _on_minutes_sse_failed(self, code: int, msg: str) -> None:
        self._ws_ignored = False
        self._set_busy()
        if code == 409:
            toast_warning(self, "版本已更新，请重试", msg)
            if self._meeting_id:
                self.load_meeting(self._meeting_id)
        else:
            toast_error(self, "纪要生成失败", msg)

    def _render_evidence(self, runs: list[dict[str, Any]]) -> None:
        run = max((r for r in runs if r.get("task_type") == "generate_minutes" and r.get("status") == "completed"),
                  key=lambda r: int(r.get("id", 0)), default={})
        traces = run.get("tool_traces") or safe_json_list(run.get("tool_traces_json"))
        details = {t["tool"]: t["detail"] for t in traces if t.get("tool") and isinstance(t.get("detail"), dict)}
        generated = details.get("generate_minutes", {})
        if not self._minutes:
            self.evidence_browser.setPlainText("生成后，这里会显示术语修正、检索到的资料和各步骤的处理结果。")
            return
        if not generated.get("version"):
            self.evidence_browser.setPlainText(
                "此版本没有保存生成依据。可在“版本历史”查看修改记录，或重新生成以记录检索结果。"
            )
            return
        colors = palette_tokens()
        esc = html.escape
        accent = colors["accent"]
        muted = colors["text_secondary"]
        engine = "已配置大模型" if generated.get("llm_configured") else "本地规则提取"
        parts = [f"<b>最近一次生成　v{generated['version']}</b>　<span style='color:{muted}'>{engine}</span>"]
        names = {"organize_transcript": "整理", "correct_terminology": "纠偏", "retrieve_knowledge": "检索",
                 "generate_minutes": "纪要", "extract_action_items": "待办"}
        steps = [names.get(t.get("tool"), esc(str(t.get("label") or ""))) for t in traces]
        if steps:
            parts.append(f"<p style='color:{muted}'>" + " → ".join(steps) + "</p>")
        changes = details.get("correct_terminology", {}).get("changes", [])
        refs = details.get("retrieve_knowledge", {}).get("citations", [])
        if changes:
            parts.append("<p><b>术语修正</b></p>")
            for change in changes:
                prefix = f"第 {change['seq_no']} 句　" if change.get("seq_no") else ""
                parts.append(f"<p>{prefix}{esc(str(change.get('before') or ''))} → "
                             f"<b style='color:{accent}'>{esc(str(change.get('after') or ''))}</b></p>")
        parts.append(f"<p><b>检索到的资料 · {len(refs)} 条</b></p>")
        if refs:
            parts.append(f"<p style='color:{muted}'>以下为生成时匹配的片段，供人工核对。</p>")
        for ref in refs:
            kind = RAG_SOURCE_LABELS.get(ref.get("source_type"), "参考资料")
            title = esc(str(ref.get("title") or "未命名资料"))
            snippet = " ".join(str(ref.get("snippet") or "").split())
            excerpt = esc(snippet[:85] + ("…" if len(snippet) > 85 else ""))
            parts.append(f"<p><b style='color:{accent}'>{kind}</b>　{title}<br>"
                         f"<span style='color:{muted}'>{excerpt}</span></p>")
        parts.append("<p><b>处理过程</b></p>")
        for trace in traces:
            label = esc(str(trace.get("label") or ""))
            summary = esc(str(trace.get("summary") or ""))
            parts.append(f"<p>{trace.get('step', '')}　{label}　{trace.get('duration_ms', 0)} ms"
                         f"<br><span style='color:{muted}'>{summary}</span></p>")
        self.evidence_browser.setHtml(
            f"<div style='font-size:13px;color:{colors['text']}'>" + "".join(parts) + "</div>"
        )

    def _populate_cards(self) -> None:
        fields = read_cards(self.min_md_edit.toPlainText(), self._minutes or {})
        self._card_baseline = fields
        self._updating_minutes_ui = True
        try:
            self.card_title_edit.setText(fields["title"])
            self.card_summary_edit.setPlainText(fields["summary"])
            self.card_sections_edit.setPlainText(fields["sections"])
            self.card_decisions_edit.setPlainText(fields["decisions"])
            self.card_risks_edit.setPlainText(fields["risks"])
        finally:
            self._updating_minutes_ui = False

    def _render_minutes(self, agent_runs: list[dict[str, Any]]) -> str | None:
        self._render_evidence(agent_runs)
        m = self._minutes or {}
        rendered_html: str | None = None
        self._updating_minutes_ui = True
        try:
            for i in range(self.min_status_combo.count()):
                if self.min_status_combo.itemData(i) == m.get("status", "draft"):
                    self.min_status_combo.setCurrentIndex(i)
                    break
            md = str(m.get("markdown_content") or "")
            if m:
                rendered_html = render_markdown_html(md)
                self.min_preview.setHtml(rendered_html)
            else:
                self.min_preview.setPlainText("添加发言或上传录音后，点击“生成纪要”。可在上方选用其他模板。")
            self.min_md_edit.setPlainText(md)
            self.min_note_edit.clear()
        finally:
            self._updating_minutes_ui = False
        self._populate_cards()
        self._minutes_dirty = self._cards_dirty = False
        self._sync_minutes_edit_chrome()
        return rendered_html

    def _apply_card_edits(self) -> None:
        if not self._cards_dirty:
            return
        fields = {
            "title": self.card_title_edit.text(),
            "summary": self.card_summary_edit.toPlainText(),
            "sections": self.card_sections_edit.toPlainText(),
            "decisions": self.card_decisions_edit.toPlainText(),
            "risks": self.card_risks_edit.toPlainText(),
        }
        md = apply_cards(self.min_md_edit.toPlainText(), self._card_baseline, fields)
        self.min_md_edit.setPlainText(md)
        self._card_baseline = read_cards(md, self._minutes or {})
        self._cards_dirty = False

    def _sync_minutes_edit_chrome(self) -> None:
        in_edit = self.min_stack.currentIndex() != 0
        self.min_save_bar.setVisible(in_edit or self._minutes_dirty)
        self.min_enter_edit_btn.setVisible((not in_edit) and bool(self._minutes))

    def _switch_minutes_mode(self, idx: int) -> None:
        if idx != 1:
            self._apply_card_edits()
        elif self.min_stack.currentIndex() != 1:
            self._populate_cards()
        if idx == 0:
            self.min_preview.setHtml(render_markdown_html(self.min_md_edit.toPlainText()))
        self.min_stack.setCurrentIndex(idx)
        self._sync_minutes_edit_chrome()

    def _mark_minutes_dirty(self) -> None:
        if not self._updating_minutes_ui and self._minutes and not self._minutes_dirty:
            self._minutes_dirty = True
            self._sync_minutes_edit_chrome()
            self._update_flow()

    def _mark_cards_dirty(self) -> None:
        if not self._updating_minutes_ui:
            self._cards_dirty = True
            self._mark_minutes_dirty()

    def _save_minutes_new_version(self) -> None:
        mid = self._meeting_id
        if not mid or not self._minutes or self.busy or self._loading:
            return
        self._apply_card_edits()
        body = self.min_md_edit.toPlainText()
        if not body.strip():
            toast_warning(self, "纪要正文不能为空")
            return
        payload = revision_fields(body, self._minutes)
        payload.update({
            "expected_version": self._minutes["current_version"],
            "status": self.min_status_combo.currentData() or "draft",
            "change_note": self.min_note_edit.text().strip() or "人工修订",
        })

        def saved(updated: dict[str, Any]) -> None:
            self._set_busy()
            self._minutes_dirty = False
            self._select_minutes_page(history=True)
            self._compare_after_save = True
            toast_success(self, f"已保存为版本 v{updated.get('current_version', '')}")
            self.load_meeting(mid)

        def conflict(current):
            self._set_busy()
            if current and confirm_dialog(
                self, "纪要在别处更新了",
                f"这份草稿基于 v{payload['expected_version']}，当前已是 v{current['current_version']}。"
                "可将你的草稿另存为最新版本，保留中间版本。取消会保留本地草稿。",
                yes_text="另存新版本", cancel_text="保留草稿",
            ):
                payload["draft_base_version"] = self._minutes["current_version"]
                payload["expected_version"] = current["current_version"]
                submit()

        def failed(exc: Any) -> None:
            if isinstance(exc, ApiError) and exc.status_code == 409:
                self._workers.run(self._client.get_meeting_minutes, mid, on_ok=conflict,
                                  on_err=lambda e: (self._set_busy(), toast_error(self, "已保留草稿", format_error(e))))
                return
            self._set_busy()
            toast_error(self, "保存失败，已保留草稿", format_error(exc))

        def submit():
            self._set_busy("正在保存新版本…")
            self._workers.run(self._client.update_meeting_minutes, mid, payload, on_ok=saved, on_err=failed)

        submit()

    def _render_versions(self) -> None:
        with freeze_table(self.ver_table):
            self.ver_table.clearSelection()
            self.ver_table.setRowCount(len(self._versions))
            can_compare = len(self._versions) > 1
            self.diff_btn.setEnabled(can_compare)
            self.rollback_btn.setEnabled(can_compare)
            self._last_diff_text = None
            self.diff_browser.setPlainText("选择两个版本，点击“对比”查看具体修改。" if can_compare else
                                           "保存第二版后，可以对比两次修改。")
            self.v1_combo.clear()
            self.v2_combo.clear()
            for i, v in enumerate(self._versions):
                vno = int(v["version_number"])
                self.ver_table.setRowHeight(i, 34)
                it = QTableWidgetItem(f"v{vno}")
                it.setData(Qt.ItemDataRole.UserRole, vno)
                self.ver_table.setItem(i, 0, it)
                note = QTableWidgetItem(str(v.get("change_note") or ""))
                note.setToolTip(note.text())
                self.ver_table.setItem(i, 1, note)
                when = format_datetime(v.get("created_at"))
                stamp = QTableWidgetItem(when[5:16] if len(when) >= 16 else when)
                stamp.setToolTip(when)
                self.ver_table.setItem(i, 2, stamp)
                self.v1_combo.addItem(f"v{vno}", userData=vno)
                self.v2_combo.addItem(f"v{vno}", userData=vno)
        if len(self._versions) >= 2:
            self.v1_combo.setCurrentIndex(1)
            self.v2_combo.setCurrentIndex(0)
            if self._compare_after_save:
                self._run_version_diff()
        self._compare_after_save = False

    def _preview_selected_version(self) -> None:
        rows = self.ver_table.selectionModel().selectedRows()
        if not rows:
            return
        vno = self.ver_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        ver = next((v for v in self._versions if v.get("version_number") == vno), None)
        if not ver:
            return
        note = str(ver.get("change_note") or "版本快照")
        author = str(ver.get("created_by") or "AI Agent")
        md = str(ver.get("markdown_content") or ver.get("summary") or "")
        header_md = f"**版本快照 v{vno}** · 修改人：{author} · 说明：{note}\n\n---\n\n"
        self.diff_browser.setHtml(render_markdown_html(header_md + md))

    def _run_version_diff(self) -> None:
        if not self._meeting_id:
            return
        v1 = self.v1_combo.currentData()
        v2 = self.v2_combo.currentData()
        if v1 is None or v2 is None:
            toast_info(self, "暂无可对比版本")
            return
        if v1 == v2:
            toast_info(self, "请选择两个不同的版本")
            return
        request_id = self._fetch_id
        def display(result):
            if (self._fetch_id == request_id and self.v1_combo.currentData() == v1
                    and self.v2_combo.currentData() == v2):
                diff_text = str(result.get("unified_diff") or "")
                self._last_diff_text = diff_text
                self.diff_browser.setHtml(format_diff_html(diff_text))
        self._workers.run(
            self._client.diff_minutes_versions,
            self._meeting_id,
            int(v1),
            int(v2),
            on_ok=display,
            on_err=lambda e: toast_error(self, "版本对比失败", format_error(e)),
        )

    def _rollback_selected_version(self) -> None:
        if not self._meeting_id or not self._minutes or not self._check_edits():
            return
        rows = self.ver_table.selectionModel().selectedRows()
        if not rows:
            toast_info(self, "请先在版本列表中选择目标版本")
            return
        vno = self.ver_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if vno == self._minutes.get("current_version"):
            toast_info(self, "已是当前版本，请选择较早的版本")
            return
        if not confirm_dialog(self, "确认回滚纪要版本", f"确定将当前纪要回滚至历史版本 v{vno} 吗？（会保留历史并生成新版本号）"):
            return
        mid = self._meeting_id
        expected = self._minutes["current_version"]
        self._write("正在恢复历史版本…", lambda: self._client.rollback_minutes_version(mid, int(vno), expected),
                    lambda r: (toast_success(self, f"已恢复 v{vno}（当前 v{r.get('current_version')}）"), self.load_meeting(mid)))

    def _archive_minutes(self) -> None:
        mid = self._meeting_id
        if not mid or not self._minutes or not self._check_edits():
            return
        if not confirm_dialog(self, "发布并存入知识库？",
                              f"将纪要 v{self._minutes['current_version']} 标记为已发布，更新本场会议的历史纪要，供后续检索。",
                              yes_text="发布入库"):
            return
        self._write("正在更新知识库…", lambda: self._client.archive_minutes_to_knowledge(mid),
                    lambda _: (toast_success(self, "已发布，可在知识库检索这份纪要"), self.load_meeting(mid)))

    def _export_minutes(self, fmt: str) -> None:
        if not self._meeting_id or not self._check_edits():
            return
        ext = "md" if fmt == "md" else "html"
        path, _ = QFileDialog.getSaveFileName(self, f"导出会议纪要 ({ext.upper()})", f"meeting_{self._meeting_id}_minutes.{ext}", f"*.{ext}")
        if not path:
            return
        self._workers.run(
            self._client.export_minutes,
            self._meeting_id,
            fmt,
            on_ok=lambda raw: (Path(path).write_bytes(raw), toast_success(self, "导出成功", Path(path).name)),
            on_err=lambda e: toast_error(self, "导出失败", format_error(e)),
        )

    # =========================================================================
    # Action Items Tab Operations
    # =========================================================================
    def _set_action_filter(self, st: str) -> None:
        self._action_filter = st
        self._render_action_items()
        self._update_flow()

    def _render_action_items(self) -> None:
        items = [a for a in self._action_items if not self._action_filter or a.get("status") == self._action_filter]
        prio_options = [(lbl, code) for code, lbl in PRIORITY_LABELS.items()]
        status_options = [(lbl, code) for code, lbl in ACTION_STATUS_LABELS.items()]
        self._act_checks: list[tuple[int, QCheckBox]] = []
        with freeze_table(self.act_table):
            self.act_table.setRowCount(0)
            self.act_table.setRowCount(len(items))
            for i, a in enumerate(items):
                self.act_table.setRowHeight(i, 44)
                aid = int(a["id"])
                if a.get("status") == "pending_confirm":
                    chk_box = QWidget(self.act_table)
                    chk_box.setObjectName("TableCellWrap")
                    chk = make_cell_checkbox(chk_box, tooltip="只确认勾选的待办")
                    cl = QHBoxLayout(chk_box)
                    cl.setContentsMargins(8, 0, 0, 0)
                    cl.addWidget(chk)
                    self._act_checks.append((aid, chk))
                    self.act_table.setCellWidget(i, 0, chk_box)
                    chk.stateChanged.connect(self._update_flow)

                t_item = QTableWidgetItem(str(a.get("title") or ""))
                if a.get("description"):
                    t_item.setToolTip(str(a["description"]))
                self.act_table.setItem(i, 1, t_item)
                self.act_table.setItem(i, 2, QTableWidgetItem(str(a.get("assignee_name") or "未指派")))

                p_combo = make_cell_combo(prio_options, a.get("priority"), self.act_table)
                p_combo.currentIndexChanged.connect(lambda _idx, x=aid, cb=p_combo: self._quick_update_action(x, {"priority": cb.currentData()}))
                self.act_table.setCellWidget(i, 3, p_combo)

                s_combo = make_cell_combo(status_options, a.get("status"), self.act_table)
                s_combo.currentIndexChanged.connect(lambda _idx, x=aid, cb=s_combo: self._quick_update_action(x, {"status": cb.currentData()}))
                self.act_table.setCellWidget(i, 4, s_combo)

                self.act_table.setItem(i, 5, QTableWidgetItem(str(a.get("due_date") or "—")))

                ts = a.get("source_timestamp")
                row = source_row(self._segments, ts)
                if row is not None:
                    segment = self._segments[row]
                    play = can_seek(self._meeting or {}, segment)
                    ts_btn = make_cell_button(
                        ("▶ " if play else "原句 ") + format_seconds(ts),
                        self.act_table,
                        tooltip=str(segment.get("text") or "查看对应转写"),
                        height=30,
                    )
                    ts_btn.clicked.connect(lambda _=False, sec=float(ts): self._seek_audio_from_action(sec))
                    self.act_table.setCellWidget(i, 6, ts_btn)
                else:
                    self.act_table.setItem(i, 6, QTableWidgetItem(format_seconds(ts) if ts is not None else "—"))

                self.act_table.setCellWidget(
                    i, 7, make_crud_cell(
                        lambda _=False, item=a: self._edit_action_item(item),
                        lambda _=False, x=aid: self._delete_action_item(x),
                        self.act_table,
                    )
                )

        self._table_revs[2] += 1
        self._resize_timer.start(30)

    def _seek_audio_from_action(self, sec: float) -> None:
        row = source_row(self._segments, sec)
        if row is None:
            toast_info(self, "找不到对应的转写，请刷新后再试")
            return
        self.go_to("transcript")
        self.tr_table.selectRow(row)
        self._on_tr_selected()
        seg = self._segments[row]
        if self._selected_seg_id != seg.get("id"):
            return
        self.tr_table.scrollToItem(self.tr_table.item(row, 3), QAbstractItemView.ScrollHint.PositionAtCenter)
        if can_seek(self._meeting or {}, seg) and not self.audio_bar.seek_and_play(sec):
            toast_info(self, "已定位到原句，录音暂时无法播放")

    def _quick_update_action(self, item_id: int, payload: dict[str, Any]) -> None:
        if self.busy or self._loading:
            self._render_action_items()
            return
        self._set_busy("正在更新待办…")

        def done(updated: dict[str, Any]) -> None:
            for item in self._action_items:
                if int(item["id"]) == item_id:
                    item.update(updated)
                    break
            self._render_action_items()
            self._set_busy()

        def failed(error):
            self._render_action_items()
            self._set_busy()
            toast_error(self, "更新待办失败", format_error(error))

        self._workers.run(self._client.update_action_item, item_id, payload, on_ok=done, on_err=failed)

    def _extract_action_items(self) -> None:
        mid = self._meeting_id
        if not mid or not self._check_edits():
            return

        def done(result):
            toast_success(self, f"已新增 {result['newly_created_count']} 项待办", f"跳过重复项 {result['skipped_duplicates']} 条")
            self.act_seg.setCurrentItem("all")
            self._action_filter = ""
            self.load_meeting(mid)

        self._write("正在从转写提取待办…", lambda: self._client.extract_action_items(mid), done)

    def _batch_confirm_actions(self) -> None:
        mid = self._meeting_id
        if not mid or self._action_filter not in ("", "pending_confirm"):
            return
        selected = {aid for aid, chk in self._act_checks if chk.isChecked()}
        items = [a for a in self._action_items if a.get("status") == "pending_confirm"
                 and (not selected or a["id"] in selected)]
        if not items:
            return
        lines = [f"• {a.get('assignee_name') or '未指派'}　{a['title'][:40]}" for a in items[:5]]
        if len(items) > 5:
            lines.append(f"另有 {len(items) - 5} 项")
        if not confirm_dialog(self, f"确认这 {len(items)} 项待办？", "\n".join(lines), yes_text="确认待办"):
            return
        ids = [a["id"] for a in items]

        def done(result):
            toast_success(self, f"已确认 {result['updated_count']} 项待办")
            self.act_seg.setCurrentItem("all")
            self._action_filter = ""
            self.load_meeting(mid)

        self._write("正在确认待办…", lambda: self._client.batch_confirm_action_items(ids, pending_only=True), done)

    def _edit_action_item(self, item: dict[str, Any] | None) -> None:
        if not self._meeting_id:
            return
        dlg = _ActionItemEditDialog(self._meeting_id, item=item, parent=self.window())
        if not dlg.exec():
            return
        payload = dlg.get_payload()
        mid = self._meeting_id
        def save():
            if item:
                return self._client.update_action_item(int(item["id"]), payload)
            return self._client.create_action_item(payload)
        self._write("正在保存待办…", save,
                    lambda _: (toast_success(self, "待办已更新" if item else "已新增待办"), self.load_meeting(mid)))

    def _delete_action_item(self, item_id: int) -> None:
        mid = self._meeting_id
        if not mid or not confirm_dialog(self, "删除待办事项", "确定删除该待办事项吗？", yes_text="删除"):
            return
        self._write("正在删除…", lambda: self._client.delete_action_item(item_id),
                    lambda _: (toast_success(self, "已删除待办"), self.load_meeting(mid)))

    # =========================================================================
    # Header Popups & Quick Meeting Update
    # =========================================================================
    def _on_quick_status_changed(self) -> None:
        if not self._meeting_id or not self._meeting:
            return
        st = self.status_combo.currentData()
        if st and st != self._meeting.get("status"):
            mid = self._meeting_id
            def _ok(result: Any) -> None:
                if self._meeting is not None:
                    self._meeting["status"] = st
                    self._meeting["updated_at"] = result.get("updated_at", self._meeting.get("updated_at"))
                toast_success(self, "会议状态已更新")
            self._write("正在更新会议状态…", lambda: self._client.update_meeting(mid, {"status": st}), _ok)

    def _edit_meeting_info(self) -> None:
        mid = self._meeting_id
        if not mid or not self._check_edits():
            return

        def _fetch():
            return (
                self._client.list_organizations(),
                self._client.list_rooms(),
                self._client.list_participants(),
                self._client.list_templates(),
                self._client.get_settings(),
                self._client.get_meeting(mid),
            )

        def _ok(data) -> None:
            orgs, rooms, parts, tpls, settings, meeting = data
            dlg = MeetingEditDialog(
                self._client,
                orgs=orgs,
                rooms=rooms,
                participants=parts,
                templates=tpls,
                settings=settings,
                meeting=meeting,
                parent=self.window(),
            )
            if dlg.exec():
                payload, _ = dlg.get_payload()
                self._submit_meeting_info_update(mid, payload)

        self._write("正在加载会议信息…", _fetch, _ok)

    def _submit_meeting_info_update(self, meeting_id: int, payload: dict[str, Any]) -> None:
        self._set_busy("正在保存会议信息…")
        def _err(exc: Any) -> None:
            self._set_busy()
            if isinstance(exc, ApiError) and exc.status_code == 409 and not payload.get("force_schedule"):
                if confirm_dialog(self, "会议室排期冲突", f"{exc}\n\n是否强制覆盖冲突并保存修改？", yes_text="强制保存"):
                    retry = dict(payload)
                    retry["force_schedule"] = True
                    self._submit_meeting_info_update(meeting_id, retry)
                    return
            toast_error(self, "更新失败", format_error(exc))

        self._workers.run(
            self._client.update_meeting,
            meeting_id,
            payload,
            on_ok=lambda _: (self._set_busy(), toast_success(self, "会议信息与参会人已更新"), self.load_meeting(meeting_id)),
            on_err=_err,
        )

    def open_floating_caption(self) -> None:
        if not self._meeting:
            toast_info(self, "请先选择一场会议")
            return
        if self._floating_win is not None:
            try:
                self._floating_win.close()
            except Exception:
                pass
        win = FloatingCaptionWindow(self._client, self._meeting, initial_segments=self._segments)
        win.segment_captured.connect(lambda seg: self._on_ws_segment(seg, False))
        win.live_toggle_requested.connect(self._toggle_live_interpretation)
        self._floating_win = win
        self._update_flow()
        win.show()
        win.raise_()

    def open_voice_qa(self) -> None:
        if not self._meeting:
            return
        if self._qa_dialog is not None:
            try:
                self._qa_dialog.close()
            except Exception:
                pass
        dlg = VoiceQADialog(self._client, self._meeting, parent=self.window(), settings=self._settings)
        self._qa_dialog = dlg
        dlg.show()
        dlg.raise_()

    def open_autonomous_agent(self) -> None:
        if not self._meeting or not self._meeting_id:
            return
        if not self._check_edits():
            return
        mid = self._meeting_id
        dlg = _AutonomousAgentDialog(self._client, self._meeting, parent=self.window())
        dlg.exec()
        if dlg.mutated and self._meeting_id:
            self.load_meeting(self._meeting_id)
        if getattr(dlg, "open_in_hub", False):
            self.open_agent_requested.emit(mid)

    def open_email_draft(self, _checked=False, *, generate: bool = False) -> None:
        if not self._meeting:
            return
        if not self._check_edits():
            return
        dlg = EmailDraftDialog(self._client, self._meeting, parent=self.window(), auto_generate=generate)
        dlg.exec()

    def reapply_theme(self) -> None:
        if self._minutes:
            self._render_evidence((self._meeting or {}).get("agent_runs") or [])
            self.min_preview.setHtml(render_markdown_html(self.min_md_edit.toPlainText()))
            self.bi_min_src.setHtml(render_markdown_html(str(self._minutes.get("markdown_content") or "")))
        if self._action_items:
            self._render_action_items()
        if self._last_diff_text is not None:
            self.diff_browser.setHtml(format_diff_html(self._last_diff_text))
        if self._qa_dialog is not None and self._qa_dialog.isVisible():
            apply_surface_qss(self._qa_dialog)

    def shutdown(self) -> None:
        self._closing = True
        self._fetch_id += 1
        self._resize_timer.stop()
        self.audio_bar.stop()
        self._full_recorder.stop_full_recording()
        self._live_recorder.stop_chunk_stream()
        self._stop_ws()
        if self._floating_win is not None:
            try:
                self._floating_win.close()
            except Exception:
                pass
            self._floating_win = None
        if self._qa_dialog is not None:
            try:
                self._qa_dialog.close()
            except Exception:
                pass
            self._qa_dialog = None
        if self._minutes_worker and self._minutes_worker.isRunning():
            self._minutes_worker.wait(1500)
        self._workers.wait_all(1200)
        for worker in self.findChildren(TranscriptWsWorker):
            if worker.isRunning():
                worker.stop()
                worker.wait(6000)

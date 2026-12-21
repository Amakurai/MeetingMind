"""Meeting Workbench (会议工作台) — Audio/Transcript, Bilingual Simultaneous, Minutes/Versions & Action Items."""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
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
    FluentIcon as FIF,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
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
)
from qt_frontend.audio_helper import AudioPlayerBar, WavMicRecorder
from qt_frontend.dialogs.email_draft_dialog import EmailDraftDialog
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.dialogs.voice_qa_dialog import VoiceQADialog
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    LANG_LABELS,
    MEETING_STATUS_LABELS,
    MINUTES_STATUS_LABELS,
    PRIORITY_LABELS,
    SCENE_LABELS,
    apply_dialog_qss,
    format_datetime,
    format_diff_html,
    format_seconds,
    make_tag,
    render_markdown_html,
    safe_json_list,
    ui_font,
)
from qt_frontend.ui_utils import (
    WorkerPool,
    confirm_dialog,
    format_error,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)
from qt_frontend.widgets.charts import SpeakerDistributionBar
from qt_frontend.widgets.floating_caption import FloatingCaptionWindow


class _ImportTextDialog(MessageBoxBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("批量导入会议对话文本", self))
        self.viewLayout.addWidget(CaptionLabel("支持每行“说话人: 内容”或纯文本，自动切分时间戳并入库。", self))
        form = QFormLayout()
        self.speaker_edit = LineEdit(self)
        self.speaker_edit.setText("发言人")
        self.raw_edit = PlainTextEdit(self)
        self.raw_edit.setPlaceholderText("例如：\n张敏: 欢迎参加本次架构评审会。\n李明: 我们先同步检索延迟优化进展。")
        self.raw_edit.setMinimumHeight(200)
        self.replace_chk = CheckBox("清空当前已有转写后再导入", self)
        self.translate_chk = CheckBox("导入时自动生成双语译文", self)
        form.addRow("默认说话人", self.speaker_edit)
        form.addRow("对话正文 *", self.raw_edit)
        form.addRow("", self.replace_chk)
        form.addRow("", self.translate_chk)
        self.viewLayout.addLayout(form)
        self.yesButton.setText("开始导入")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.raw_edit.toPlainText().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_edit.toPlainText().strip(),
            "default_speaker": self.speaker_edit.text().strip() or "发言人",
            "replace_existing": bool(self.replace_chk.isChecked()),
            "auto_translate": bool(self.translate_chk.isChecked()),
        }


class _BatchSpeakerDialog(MessageBoxBase):
    def __init__(self, speakers: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("批量替换说话人名称", self))
        form = QFormLayout()
        self.from_combo = ComboBox(self)
        self.from_combo.addItem("全部句段（不限原说话人）", userData=None)
        for sp in sorted({s for s in speakers if s}):
            self.from_combo.addItem(sp, userData=sp)
        self.to_edit = LineEdit(self)
        self.to_edit.setPlaceholderText("目标标准姓名，如：林教授 / 陈博士")
        form.addRow("原说话人", self.from_combo)
        form.addRow("替换为 *", self.to_edit)
        self.viewLayout.addLayout(form)
        self.yesButton.setText("批量替换")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(440)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.to_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "from_speaker": self.from_combo.currentData(),
            "to_speaker": self.to_edit.text().strip(),
        }


class _ActionItemEditDialog(MessageBoxBase):
    def __init__(self, meeting_id: int, item: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._meeting_id = meeting_id
        self.viewLayout.addWidget(SubtitleLabel("编辑待办事项" if item else "新增待办事项", self))
        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = LineEdit(self)
        self.title_edit.setPlaceholderText("清晰的行动项标题")
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(78)
        self.assignee_edit = LineEdit(self)
        self.assignee_edit.setPlaceholderText("负责人姓名")
        self.due_edit = LineEdit(self)
        self.due_edit.setPlaceholderText("YYYY-MM-DD（可选）")
        self.prio_combo = ComboBox(self)
        for code, lbl in PRIORITY_LABELS.items():
            self.prio_combo.addItem(lbl, userData=code)
        self.status_combo = ComboBox(self)
        for code, lbl in ACTION_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)

        form.addRow("事项标题 *", self.title_edit)
        form.addRow("详细说明", self.desc_edit)
        form.addRow("负责人", self.assignee_edit)
        form.addRow("截止日期", self.due_edit)
        form.addRow("优先级", self.prio_combo)
        form.addRow("流转状态", self.status_combo)
        self.viewLayout.addLayout(form)

        if item:
            self.title_edit.setText(str(item.get("title") or ""))
            self.desc_edit.setPlainText(str(item.get("description") or ""))
            self.assignee_edit.setText(str(item.get("assignee_name") or ""))
            self.due_edit.setText(str(item.get("due_date") or ""))
            self._sel(self.prio_combo, item.get("priority") or "medium")
            self._sel(self.status_combo, item.get("status") or "pending_confirm")
        else:
            self._sel(self.prio_combo, "medium")
            self._sel(self.status_combo, "pending_confirm")

        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)
        apply_dialog_qss(self.widget)

    @staticmethod
    def _sel(combo: ComboBox, val: Any) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == val:
                combo.setCurrentIndex(i)
                return

    def validate(self) -> bool:
        return bool(self.title_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "meeting_id": self._meeting_id,
            "title": self.title_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
            "assignee_name": self.assignee_edit.text().strip(),
            "due_date": self.due_edit.text().strip() or None,
            "priority": self.prio_combo.currentData() or "medium",
            "status": self.status_combo.currentData() or "pending_confirm",
        }


class WorkbenchInterface(QWidget):
    """Full-featured 4-tab Meeting Workbench with live WebSocket, Audio, SSE Minutes, Diff/Rollback & Floating Caption."""

    back_requested = pyqtSignal()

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
        self._minutes_dirty = False
        self._cards_dirty = False
        self._updating_minutes_ui = False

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

        self.title_label = SubtitleLabel("请从会议大厅选择一场会议", self)
        self.meta_label = CaptionLabel("支持原生录音转写、实时双语同传、5步 SSE 纪要生成与版本回滚", self)

        self.status_combo = ComboBox(self)
        for code, lbl in MEETING_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)
        self.status_combo.setFixedWidth(96)
        self.status_combo.currentIndexChanged.connect(self._on_quick_status_changed)

        self.info_btn = PushButton(FIF.PEOPLE, "会议信息", self)
        self.info_btn.clicked.connect(self._edit_meeting_info)
        self.caption_btn = PushButton(FIF.PIN, "悬浮同传窗", self)
        self.caption_btn.clicked.connect(self.open_floating_caption)
        self.qa_btn = PushButton(FIF.CHAT, "语音问答", self)
        self.qa_btn.clicked.connect(self.open_voice_qa)
        self.email_btn = PushButton(FIF.MAIL, "邮件草稿", self)
        self.email_btn.clicked.connect(self.open_email_draft)
        self.gen_minutes_btn = PrimaryPushButton(FIF.ROBOT, "生成纪要", self)
        self.gen_minutes_btn.clicked.connect(self.run_generate_minutes)

        hdr.addWidget(self.back_btn)
        hdr.addWidget(self.title_label, 1)
        hdr.addWidget(self.status_combo)
        hdr.addWidget(self.info_btn)
        hdr.addWidget(self.caption_btn)
        hdr.addWidget(self.qa_btn)
        hdr.addWidget(self.email_btn)
        hdr.addWidget(self.gen_minutes_btn)
        root.addLayout(hdr)
        root.addWidget(self.meta_label)

        # ---- SSE 5-Step Progress Strip (visible during minutes generation) ----
        self.sse_banner = QFrame(self)
        self.sse_banner.setObjectName("SubtleBanner")
        sse_lay = QVBoxLayout(self.sse_banner)
        sse_lay.setContentsMargins(12, 8, 12, 8)
        sse_lay.setSpacing(6)
        sse_top = QHBoxLayout()
        self.sse_step_lbl = StrongBodyLabel("正在启动 5 阶段纪要 Agent 流水线…", self.sse_banner)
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
        self.tabs.addItem("transcript", "录音与转写校对", lambda: self.stack.setCurrentIndex(0))
        self.tabs.addItem("bilingual", "双语同传与译文", lambda: self.stack.setCurrentIndex(1))
        self.tabs.addItem("minutes", "纪要与版本历史", lambda: self.stack.setCurrentIndex(2))
        self.tabs.addItem("actions", "待办事项确认", lambda: self.stack.setCurrentIndex(3))
        self.tabs.setCurrentItem("transcript")

        self.ws_status_lbl = CaptionLabel("实时流未连接", self)
        self.refresh_btn = TransparentToolButton(FIF.SYNC, self)
        self.refresh_btn.setToolTip("刷新当前会议数据")
        self.refresh_btn.clicked.connect(lambda: self.load_meeting(self._meeting_id) if self._meeting_id else None)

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
        root.addWidget(self.stack, 1)

        self._set_loaded_state(False)

    @property
    def has_unsaved_or_recording(self) -> bool:
        return bool(self._minutes_dirty or self._full_recorder.is_recording or self._live_recorder.is_recording)

    def _set_loaded_state(self, loaded: bool) -> None:
        for w in (self.status_combo, self.info_btn, self.caption_btn, self.qa_btn, self.email_btn, self.gen_minutes_btn):
            w.setEnabled(loaded)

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
        self.upload_audio_btn = PrimaryPushButton(FIF.MUSIC_FOLDER, "上传录音", page)
        self.upload_audio_btn.clicked.connect(self._upload_audio_file)

        self.rec_full_btn = TogglePushButton(FIF.MICROPHONE, "本地录音", page)
        self.rec_full_btn.setFixedHeight(32)
        self.rec_full_btn.clicked.connect(self._toggle_full_recording)

        self.rec_live_btn = TogglePushButton(FIF.SPEAKERS, "实时同传", page)
        self.rec_live_btn.setFixedHeight(32)
        self.rec_live_btn.clicked.connect(self._toggle_live_interpretation)

        self.retrans_btn = PushButton(FIF.SYNC, "重新转写", page)
        self.retrans_btn.clicked.connect(self._retranscribe_audio)

        self.import_txt_btn = PushButton(FIF.DOCUMENT, "导入文本", page)
        self.import_txt_btn.clicked.connect(self._import_dialogue_text)

        self.organize_btn = PushButton(FIF.ALIGNMENT, "口语整理", page)
        self.organize_btn.clicked.connect(self._organize_transcript)

        self.term_btn = PushButton(FIF.DICTIONARY, "术语纠偏", page)
        self.term_btn.clicked.connect(self._correct_terminology)

        self.speaker_btn = PushButton(FIF.PEOPLE, "批量换人", page)
        self.speaker_btn.clicked.connect(self._batch_replace_speaker)

        self.export_tr_combo = ComboBox(page)
        self.export_tr_combo.addItem("导出 SRT", userData="srt")
        self.export_tr_combo.addItem("导出 TXT", userData="txt")
        self.export_tr_combo.addItem("导出 JSON", userData="json")
        self.export_tr_combo.setFixedWidth(106)
        self.export_tr_btn = PushButton(FIF.DOWNLOAD, "导出", page)
        self.export_tr_btn.clicked.connect(self._export_transcript)

        for b in (
            self.upload_audio_btn,
            self.rec_full_btn,
            self.rec_live_btn,
            self.retrans_btn,
            self.import_txt_btn,
            self.organize_btn,
            self.term_btn,
            self.speaker_btn,
        ):
            tools.addWidget(b)
        tools.addStretch(1)
        tools.addWidget(self.export_tr_combo)
        tools.addWidget(self.export_tr_btn)
        lay.addLayout(tools)

        self.speaker_bar = SpeakerDistributionBar(page)
        lay.addWidget(self.speaker_bar)

        # Split: Left table | Right inline editor + quick push
        splitter = QSplitter(Qt.Orientation.Horizontal, page)
        self.tr_table = TableWidget(splitter)
        self.tr_table.setColumnCount(5)
        self.tr_table.setHorizontalHeaderLabels(["#", "时间", "说话人", "转写内容（校对后优先）", "双语译文"])
        self.tr_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tr_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tr_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tr_table.verticalHeader().setVisible(False)
        self.tr_table.setBorderVisible(True)
        self.tr_table.setBorderRadius(8)
        self.tr_table.itemSelectionChanged.connect(self._on_tr_selected)
        self.tr_table.cellClicked.connect(self._on_tr_cell_clicked)
        hdr = self.tr_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)

        # Right inspector panel
        right = QFrame(splitter)
        right.setObjectName("SectionPanel")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(16, 14, 16, 14)
        r_lay.setSpacing(6)
        r_lay.addWidget(StrongBodyLabel("句段校对面板", right))
        self.seg_meta_lbl = CaptionLabel("点击左侧任意句段进行校对；点击时间戳列可直接定位播放录音。", right)
        self.seg_meta_lbl.setWordWrap(True)
        r_lay.addWidget(self.seg_meta_lbl)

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
        r_lay.addWidget(CaptionLabel("校对文本 (Cleaned)", right))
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
        r_lay.addLayout(seg_btns)

        r_lay.addStretch(1)
        r_lay.addWidget(StrongBodyLabel("快捷追加实时发言", right))
        push_row = QHBoxLayout()
        push_row.setSpacing(6)
        self.push_sp_edit = LineEdit(right)
        self.push_sp_edit.setPlaceholderText("发言人")
        self.push_sp_edit.setFixedWidth(84)
        self.push_txt_edit = LineEdit(right)
        self.push_txt_edit.setPlaceholderText("输入发言内容回车推流…")
        self.push_txt_edit.returnPressed.connect(self._push_realtime_line)
        self.push_btn = PrimaryPushButton(FIF.SEND, "推流", right)
        self.push_btn.clicked.connect(self._push_realtime_line)
        push_row.addWidget(self.push_sp_edit)
        push_row.addWidget(self.push_txt_edit, 1)
        push_row.addWidget(self.push_btn)
        r_lay.addLayout(push_row)

        splitter.addWidget(self.tr_table)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 64)
        splitter.setStretchFactor(1, 36)
        lay.addWidget(splitter, 1)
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

        self.translate_btn = PrimaryPushButton(FIF.LANGUAGE, "AI 双语翻译与润色", page)
        self.translate_btn.clicked.connect(self._run_bilingual_translate)
        self.bi_float_btn = PushButton(FIF.PIN, "桌面悬浮字幕窗", page)
        self.bi_float_btn.clicked.connect(self.open_floating_caption)

        self.bi_mode_seg = SegmentedWidget(page)
        self.bi_mode_seg.addItem("segs", "转写双语对照", lambda: self.bi_stack.setCurrentIndex(0))
        self.bi_mode_seg.addItem("mins", "纪要双语对照", lambda: self.bi_stack.setCurrentIndex(1))
        self.bi_mode_seg.setCurrentItem("segs")

        bar.addWidget(CaptionLabel("源语:", page))
        bar.addWidget(self.bi_src_combo)
        bar.addWidget(CaptionLabel("→ 目标语:", page))
        bar.addWidget(self.bi_tgt_combo)
        bar.addWidget(self.translate_btn)
        bar.addWidget(self.bi_float_btn)
        bar.addStretch(1)
        bar.addWidget(self.bi_mode_seg)
        lay.addLayout(bar)

        self.bi_stack = QStackedWidget(page)

        # Sub 0: Transcript bilingual side-by-side table
        self.bi_table = TableWidget(page)
        self.bi_table.setColumnCount(4)
        self.bi_table.setHorizontalHeaderLabels(["时间 · 说话人", "源语原文", "目标语译文（双击可编辑）", "保存"])
        self.bi_table.verticalHeader().setVisible(False)
        self.bi_table.setBorderVisible(True)
        self.bi_table.setBorderRadius(8)
        bh = self.bi_table.horizontalHeader()
        bh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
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
        self.bi_min_tgt.setPlaceholderText("点击上方“AI 双语翻译与润色”自动生成双语纪要译文，或在此手工校对…")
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
        self.min_tpl_combo.setMinimumWidth(138)
        self.min_status_combo = ComboBox(page)
        for code, lbl in MINUTES_STATUS_LABELS.items():
            self.min_status_combo.addItem(lbl, userData=code)
        self.min_status_combo.setFixedWidth(90)

        self.min_regen_btn = PrimaryPushButton(FIF.ROBOT, "重新生成", page)
        self.min_regen_btn.setToolTip("按所选模板重新运行 5 阶段 AI 纪要流水线")
        self.min_regen_btn.clicked.connect(self.run_generate_minutes)
        self.min_archive_btn = PushButton(FIF.LIBRARY, "归档入库", page)
        self.min_archive_btn.setToolTip("归档当前会议纪要至知识库并更新 RAG 索引")
        self.min_archive_btn.clicked.connect(self._archive_minutes)
        self.min_exp_md_btn = PushButton(FIF.DOWNLOAD, "MD", page)
        self.min_exp_md_btn.setToolTip("导出会议纪要为 Markdown (.md)")
        self.min_exp_md_btn.clicked.connect(lambda: self._export_minutes("md"))
        self.min_exp_html_btn = PushButton(FIF.GLOBE, "HTML", page)
        self.min_exp_html_btn.setToolTip("导出会议纪要为独立网页 (.html)")
        self.min_exp_html_btn.clicked.connect(lambda: self._export_minutes("html"))

        self.min_mode_seg = SegmentedWidget(page)
        self.min_mode_seg.addItem("preview", "预览", lambda: self._switch_minutes_mode(0))
        self.min_mode_seg.addItem("cards", "卡片编辑", lambda: self._switch_minutes_mode(1))
        self.min_mode_seg.addItem("markdown", "Markdown", lambda: self._switch_minutes_mode(2))
        self.min_mode_seg.setCurrentItem("preview")

        bar.addWidget(self.min_tpl_combo)
        bar.addWidget(self.min_status_combo)
        bar.addWidget(self.min_regen_btn)
        bar.addWidget(self.min_archive_btn)
        bar.addWidget(self.min_exp_md_btn)
        bar.addWidget(self.min_exp_html_btn)
        bar.addStretch(1)
        bar.addWidget(self.min_mode_seg)
        lay.addLayout(bar)

        # Latest Agent Traces strip
        self.trace_strip = QWidget(page)
        self.trace_strip_lay = QHBoxLayout(self.trace_strip)
        self.trace_strip_lay.setContentsMargins(0, 0, 0, 0)
        self.trace_strip_lay.setSpacing(6)
        self.trace_strip.setVisible(False)
        lay.addWidget(self.trace_strip)

        # Main Splitter: Left Editor (68%) | Right Version History & Diff (32%)
        split = QSplitter(Qt.Orientation.Horizontal, page)

        left = QWidget(split)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(8)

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
        self.card_sections_edit.setPlaceholderText("按“## 章节标题”分段编写核心议题内容")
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

        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        self.min_note_edit = LineEdit(left)
        self.min_note_edit.setPlaceholderText("版本变更说明（例如：补充测试验收结论并审核通过）")
        self.min_save_btn = PrimaryPushButton(FIF.SAVE, "保存为新版本", left)
        self.min_save_btn.clicked.connect(self._save_minutes_new_version)
        save_row.addWidget(self.min_note_edit, 1)
        save_row.addWidget(self.min_save_btn)
        l_lay.addLayout(save_row)

        # Right: Version History + Diff + Rollback
        right = QFrame(split)
        right.setObjectName("SectionPanel")
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(12, 10, 12, 10)
        r_lay.setSpacing(8)
        r_lay.addWidget(StrongBodyLabel("版本历史与差异对比", right))

        self.ver_table = TableWidget(right)
        self.ver_table.setColumnCount(3)
        self.ver_table.setHorizontalHeaderLabels(["版本", "变更说明", "时间"])
        self.ver_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ver_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ver_table.verticalHeader().setVisible(False)
        self.ver_table.setMaximumHeight(180)
        vh = self.ver_table.horizontalHeader()
        vh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        vh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        vh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        r_lay.addWidget(self.ver_table)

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
        r_lay.addLayout(diff_ctl)

        self.diff_browser = QTextBrowser(right)
        self.diff_browser.setObjectName("MarkdownViewer")
        self.diff_browser.setHtml("<p style='color:#71717A;'>选择两个历史版本点击“对比”查看逐行差异。</p>")
        r_lay.addWidget(self.diff_browser, 1)

        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 68)
        split.setStretchFactor(1, 32)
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

        self.act_extract_btn = PrimaryPushButton(FIF.ROBOT, "AI 抽取待办", page)
        self.act_extract_btn.clicked.connect(self._extract_action_items)
        self.act_batch_btn = PushButton(FIF.ACCEPT, "批量确认勾选", page)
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
        self.act_table.setColumnCount(8)
        self.act_table.setHorizontalHeaderLabels(["选", "待办事项", "负责人", "优先级", "状态", "截止日期", "来源音频", "操作"])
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
    def _clear_editor_transient_state(self) -> None:
        self._selected_seg_id = None
        self.seg_meta_lbl.setText("点击左侧任意句段进行校对；点击时间戳列可直接定位播放录音。")
        self.seg_speaker_edit.clear()
        self.seg_text_edit.clear()
        self.seg_clean_edit.clear()
        self.seg_trans_edit.clear()
        self.min_note_edit.clear()
        self.diff_browser.setHtml("<p style='color:#71717A;'>选择两个历史版本点击“对比”查看逐行差异。</p>")

    def load_meeting(self, meeting_id: int) -> None:
        self._stop_ws()
        self._meeting_id = int(meeting_id)
        self._clear_editor_transient_state()
        self._minutes_dirty = False
        self._cards_dirty = False

        def _fetch():
            meeting = self._client.get_meeting(meeting_id)
            stats = self._client.get_transcript_stats(meeting_id)
            versions = self._client.list_minutes_versions(meeting_id)
            templates = self._client.list_templates()
            return meeting, stats, versions, templates

        def _ok(res) -> None:
            meeting, stats, versions, templates = res
            self._meeting = meeting
            self._segments = list(meeting.get("transcripts") or [])
            self._minutes = meeting.get("minutes")
            self._action_items = list(meeting.get("action_items") or [])
            self._versions = versions
            self._templates = templates
            self._render_meeting_header(meeting)
            self._render_transcripts()
            self.speaker_bar.set_speakers(stats.get("speakers") or [])
            self._render_bilingual()
            self._render_minutes(meeting.get("agent_runs") or [])
            self._render_versions()
            self._render_action_items()
            self._set_loaded_state(True)
            self._start_ws(meeting_id)

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "加载会议工作台失败", format_error(e)),
        )

    def _render_meeting_header(self, m: dict[str, Any]) -> None:
        self.title_label.setText(str(m.get("title") or ""))
        scene = SCENE_LABELS.get(str(m.get("scene_type") or ""), "")
        room = m.get("room_name") or "未指定会议室"
        org = m.get("organization_name") or "未指定组织"
        parts = len(m.get("participants") or [])
        self.meta_label.setText(f"{scene} · {org} / {room} · 参会 {parts} 人 · 转写 {len(self._segments)} 句 · 待办 {len(self._action_items)} 项")

        self.status_combo.blockSignals(True)
        for i in range(self.status_combo.count()):
            if self.status_combo.itemData(i) == m.get("status"):
                self.status_combo.setCurrentIndex(i)
                break
        self.status_combo.blockSignals(False)

        for combo, key in ((self.bi_src_combo, "language"), (self.bi_tgt_combo, "target_language")):
            for i in range(combo.count()):
                if combo.itemData(i) == m.get(key):
                    combo.setCurrentIndex(i)
                    break

        if m.get("audio_file_path"):
            self.audio_bar.load_audio(
                self._client.get_meeting_audio_url(int(m["id"])),
                duration_sec=float(m.get("audio_duration_sec") or 0.0),
                label="点击转写时间戳即可定位播放",
            )
            self.retrans_btn.setEnabled(True)
        else:
            self.audio_bar.load_audio(None)
            self.retrans_btn.setEnabled(False)

        self.min_tpl_combo.blockSignals(True)
        self.min_tpl_combo.clear()
        self.min_tpl_combo.addItem("默认场景模板", userData=None)
        for t in self._templates:
            self.min_tpl_combo.addItem(str(t.get("name") or ""), userData=int(t["id"]))
        for i in range(self.min_tpl_combo.count()):
            if self.min_tpl_combo.itemData(i) == m.get("template_id"):
                self.min_tpl_combo.setCurrentIndex(i)
                break
        self.min_tpl_combo.blockSignals(False)

    def _start_ws(self, meeting_id: int) -> None:
        self._stop_ws()
        ws = TranscriptWsWorker(self._client.get_transcript_ws_url(meeting_id))
        ws.connection_changed.connect(
            lambda ok: self.ws_status_lbl.setText("实时流已同步" if ok else "实时流重连中…")
        )
        ws.segment_received.connect(self._on_ws_segment)
        self._ws_worker = ws
        ws.start()

    def _stop_ws(self) -> None:
        if self._ws_worker is not None:
            self._ws_worker.stop()
            self._ws_worker.wait(1200)
            self._ws_worker = None

    def _on_ws_segment(self, seg: dict[str, Any], replace_existing: bool) -> None:
        if replace_existing and self._meeting_id:
            self.load_meeting(self._meeting_id)
            return
        sid = seg.get("id")
        replaced = False
        for i, old in enumerate(self._segments):
            if sid is not None and old.get("id") == sid:
                self._segments[i] = seg
                replaced = True
                break
        if not replaced:
            self._segments.append(seg)
        self._render_transcripts()
        self._render_bilingual()

    # =========================================================================
    # Transcript Operations
    # =========================================================================
    def _render_transcripts(self) -> None:
        self.tr_table.setRowCount(len(self._segments))
        for i, s in enumerate(self._segments):
            self.tr_table.setRowHeight(i, 40)
            it_no = QTableWidgetItem(str(s.get("seq_no") or i + 1))
            it_no.setData(Qt.ItemDataRole.UserRole, int(s["id"]))
            self.tr_table.setItem(i, 0, it_no)

            ts_txt = format_seconds(s.get("start_time"))
            it_ts = QTableWidgetItem(f"▶ {ts_txt}")
            it_ts.setFont(ui_font(9, mono=True))
            it_ts.setToolTip("点击定位播放对应录音片段")
            self.tr_table.setItem(i, 1, it_ts)

            self.tr_table.setItem(i, 2, QTableWidgetItem(str(s.get("speaker_name") or "发言人")))
            disp = str(s.get("cleaned_text") or s.get("text") or "")
            self.tr_table.setItem(i, 3, QTableWidgetItem(disp))
            self.tr_table.setItem(i, 4, QTableWidgetItem(str(s.get("translated_text") or "")))

    def _on_tr_cell_clicked(self, row: int, col: int) -> None:
        if col == 1 and 0 <= row < len(self._segments):
            sec = float(self._segments[row].get("start_time") or 0.0)
            if not self.audio_bar.seek_and_play(sec):
                toast_info(self, "暂无关联音频", "请先上传录音或使用本地录音功能。")

    def _on_tr_selected(self) -> None:
        rows = self.tr_table.selectionModel().selectedRows()
        if not rows:
            return
        idx = rows[0].row()
        if 0 <= idx < len(self._segments):
            s = self._segments[idx]
            self._selected_seg_id = int(s["id"])
            self.seg_meta_lbl.setText(
                f"第 #{s.get('seq_no', idx + 1)} 句 · {format_seconds(s.get('start_time'))} - {format_seconds(s.get('end_time'))} · 置信度 {float(s.get('confidence') or 0.95):.0%}"
            )
            self.seg_speaker_edit.setText(str(s.get("speaker_name") or ""))
            self.seg_text_edit.setPlainText(str(s.get("text") or ""))
            self.seg_clean_edit.setPlainText(str(s.get("cleaned_text") or ""))
            self.seg_trans_edit.setPlainText(str(s.get("translated_text") or ""))

    def _save_selected_segment(self) -> None:
        if not self._meeting_id or not self._selected_seg_id:
            toast_info(self, "请先选择一句转写")
            return
        payload = {
            "speaker_name": self.seg_speaker_edit.text().strip() or "发言人",
            "text": self.seg_text_edit.toPlainText().strip(),
            "cleaned_text": self.seg_clean_edit.toPlainText().strip() or None,
            "translated_text": self.seg_trans_edit.toPlainText().strip() or None,
        }
        self._workers.run(
            self._client.update_transcript,
            self._meeting_id,
            self._selected_seg_id,
            payload,
            on_ok=lambda _: (toast_success(self, "句段校对已保存"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _merge_selected_segment(self) -> None:
        if not self._meeting_id or not self._selected_seg_id:
            return
        self._workers.run(
            self._client.merge_transcript_next,
            self._meeting_id,
            self._selected_seg_id,
            on_ok=lambda _: (toast_success(self, "已与下一句合并"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "合并失败", format_error(e)),
        )

    def _delete_selected_segment(self) -> None:
        if not self._meeting_id or not self._selected_seg_id:
            return
        if not confirm_dialog(self, "删除转写句段", "确定删除当前选中的转写句段吗？", yes_text="删除"):
            return
        self._workers.run(
            self._client.delete_transcript,
            self._meeting_id,
            self._selected_seg_id,
            on_ok=lambda _: (toast_success(self, "已删除句段"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def _push_realtime_line(self) -> None:
        if not self._meeting_id:
            return
        txt = self.push_txt_edit.text().strip()
        if not txt:
            return
        sp = self.push_sp_edit.text().strip() or "发言人"
        self.push_txt_edit.clear()
        payload = {
            "speaker_name": sp,
            "text": txt,
            "language": (self._meeting or {}).get("language") or "zh",
            "auto_translate": True,
        }
        self._workers.run(
            self._client.push_realtime_transcript,
            self._meeting_id,
            payload,
            on_ok=lambda _: self.load_meeting(self._meeting_id),
            on_err=lambda e: toast_error(self, "推流失败", format_error(e)),
        )

    def _upload_audio_file(self) -> None:
        if not self._meeting_id:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择会议录音文件",
            "",
            "音频文件 (*.wav *.mp3 *.m4a *.flac *.ogg *.webm);;所有文件 (*.*)",
        )
        if not path:
            return
        fp = Path(path)
        ctype = mimetypes.guess_type(fp.name)[0] or "audio/wav"
        mid = self._meeting_id
        lang = (self._meeting or {}).get("language")
        expected_audio = (self._meeting or {}).get("audio_file_path")
        self.upload_audio_btn.setEnabled(False)
        self.upload_audio_btn.setText("上传转写中…")

        def _do_upload() -> dict[str, Any]:
            raw = fp.read_bytes()
            return self._client.upload_audio_bytes(
                mid,
                fp.name,
                raw,
                content_type=ctype,
                language=lang,
                expected_audio=expected_audio,
            )

        def _ok(res: dict[str, Any]) -> None:
            if res.get("status") in ("audio_only", "unavailable"):
                toast_warning(self, "录音已保存（未执行转写）", str(res.get("message") or "未配置可用 ASR 引擎"))
            else:
                toast_success(self, "录音已上传", str(res.get("message") or f"共生成 {res.get('segment_count', 0)} 条转写"))
            self.load_meeting(mid)

        self._workers.run(
            _do_upload,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "音频上传失败", format_error(e)),
            on_finally=lambda: (self.upload_audio_btn.setEnabled(True), self.upload_audio_btn.setText("上传录音")),
        )

    def _toggle_full_recording(self) -> None:
        if not self._meeting_id:
            self.rec_full_btn.setChecked(False)
            return
        if self._full_recorder.is_recording:
            wav = self._full_recorder.stop_full_recording()
            self.rec_full_btn.setChecked(False)
            self.rec_full_btn.setText("本地录音")
            if not wav:
                toast_warning(self, "录音过短", "未采集到有效音频。")
                return
            toast_info(self, "正在上传并转写录音…")
            mid = self._meeting_id

            def _ok_rec(r: dict[str, Any]) -> None:
                if r.get("status") in ("audio_only", "unavailable"):
                    toast_warning(self, "录音已保存（未执行转写）", str(r.get("message") or "未配置可用 ASR 引擎"))
                else:
                    toast_success(self, "录音转写完成", str(r.get("message") or ""))
                self.load_meeting(mid)

            self._workers.run(
                self._client.upload_audio_bytes,
                mid,
                f"recording_{mid}.wav",
                wav,
                language=(self._meeting or {}).get("language"),
                expected_audio=(self._meeting or {}).get("audio_file_path"),
                on_ok=_ok_rec,
                on_err=lambda e: toast_error(self, "录音上传失败", format_error(e)),
            )
            return
        if self._live_recorder.is_recording:
            self.rec_full_btn.setChecked(False)
            toast_warning(self, "请先停止实时同传", "麦克风正在用于实时同传收音，请先停止后再开始本地录音。")
            return
        if self._full_recorder.start_full_recording():
            self.rec_full_btn.setChecked(True)
            self.rec_full_btn.setText("停止 0s")
        else:
            self.rec_full_btn.setChecked(False)

    def _on_full_rec_tick(self, sec: int) -> None:
        if self._full_recorder.is_recording:
            self.rec_full_btn.setText(f"停止 {sec}s")

    def _toggle_live_interpretation(self) -> None:
        if not self._meeting_id:
            self.rec_live_btn.setChecked(False)
            return
        if self._live_recorder.is_recording:
            self._live_recorder.stop_chunk_stream()
            self.rec_live_btn.setChecked(False)
            self.rec_live_btn.setText("实时同传")
            toast_info(self, "已停止实时同传收音")
            return
        if self._full_recorder.is_recording:
            self.rec_live_btn.setChecked(False)
            toast_warning(self, "请先停止本地录音", "麦克风正在进行本地录音，请先停止后再启动实时同传。")
            return
        if self._live_recorder.start_chunk_stream(chunk_sec=4.0):
            self.rec_live_btn.setChecked(True)
            self.rec_live_btn.setText("停止实时同传")
            toast_info(self, "已启动 4 秒切片实时同传", "语音识别并翻译后将同步推送至工作台与悬浮字幕窗。")
        else:
            self.rec_live_btn.setChecked(False)

    def _on_live_chunk(self, wav: bytes, offset_sec: float) -> None:
        if not self._meeting_id:
            return
        self._workers.run(
            self._client.upload_live_audio_chunk,
            self._meeting_id,
            wav,
            speaker_name="现场发言",
            language=(self._meeting or {}).get("language"),
            auto_translate=True,
            offset_sec=offset_sec,
            on_ok=lambda r: self._handle_live_chunk_res(r),
            on_err=lambda e: toast_warning(self, "实时分片转写异常", format_error(e)),
        )

    def _handle_live_chunk_res(self, res: dict[str, Any]) -> None:
        if res.get("status") in ("audio_only", "unavailable"):
            if self._live_recorder.is_recording:
                self._toggle_live_interpretation()
            toast_warning(self, "未配置可用实时 ASR 引擎", str(res.get("message") or ""))

    def _retranscribe_audio(self) -> None:
        if not self._meeting_id:
            return
        self.retrans_btn.setEnabled(False)
        self._workers.run(
            self._client.retranscribe_audio,
            self._meeting_id,
            expected_audio=(self._meeting or {}).get("audio_file_path"),
            on_ok=lambda r: (toast_success(self, "重新转写完成", str(r.get("message") or "")), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "重新转写失败", format_error(e)),
            on_finally=lambda: self.retrans_btn.setEnabled(True),
        )

    def _import_dialogue_text(self) -> None:
        if not self._meeting_id:
            return
        dlg = _ImportTextDialog(self.window())
        if dlg.exec():
            self._workers.run(
                self._client.import_transcript_text,
                self._meeting_id,
                dlg.get_payload(),
                on_ok=lambda segs: (toast_success(self, f"已导入 {len(segs)} 条转写句段"), self.load_meeting(self._meeting_id)),
                on_err=lambda e: toast_error(self, "导入失败", format_error(e)),
            )

    def _organize_transcript(self) -> None:
        if not self._meeting_id:
            return
        self.organize_btn.setEnabled(False)
        self._workers.run(
            self._client.organize_transcript,
            self._meeting_id,
            on_ok=lambda r: (toast_success(self, "口语整理完成", str(r.get("summary") or "")), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "口语整理失败", format_error(e)),
            on_finally=lambda: self.organize_btn.setEnabled(True),
        )

    def _correct_terminology(self) -> None:
        if not self._meeting_id:
            return
        self.term_btn.setEnabled(False)
        self._workers.run(
            self._client.correct_terminology,
            self._meeting_id,
            on_ok=lambda r: (
                toast_success(self, "专业术语纠偏完成", f"共修正 {r.get('corrected_count', 0)} 处术语表达"),
                self.load_meeting(self._meeting_id),
            ),
            on_err=lambda e: toast_error(self, "术语纠偏失败", format_error(e)),
            on_finally=lambda: self.term_btn.setEnabled(True),
        )

    def _batch_replace_speaker(self) -> None:
        if not self._meeting_id:
            return
        dlg = _BatchSpeakerDialog([str(s.get("speaker_name") or "") for s in self._segments], self.window())
        if dlg.exec():
            self._workers.run(
                self._client.batch_replace_speaker,
                self._meeting_id,
                dlg.get_payload(),
                on_ok=lambda r: (toast_success(self, f"已更新 {r.get('updated_count', 0)} 条发言人署名"), self.load_meeting(self._meeting_id)),
                on_err=lambda e: toast_error(self, "替换失败", format_error(e)),
            )

    def _export_transcript(self) -> None:
        if not self._meeting_id:
            return
        fmt = str(self.export_tr_combo.currentData() or "srt")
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
    def _render_bilingual(self) -> None:
        self.bi_table.setRowCount(0)
        self.bi_table.setRowCount(len(self._segments))
        for i, s in enumerate(self._segments):
            self.bi_table.setRowHeight(i, 44)
            sid = int(s["id"])
            meta = QTableWidgetItem(f"{format_seconds(s.get('start_time'))} · {s.get('speaker_name') or '发言人'}")
            meta.setFlags(meta.flags() & ~Qt.ItemFlag.ItemIsEditable)
            src = QTableWidgetItem(str(s.get("cleaned_text") or s.get("text") or ""))
            src.setFlags(src.flags() & ~Qt.ItemFlag.ItemIsEditable)
            tgt = QTableWidgetItem(str(s.get("translated_text") or ""))
            self.bi_table.setItem(i, 0, meta)
            self.bi_table.setItem(i, 1, src)
            self.bi_table.setItem(i, 2, tgt)

            btn = PushButton("保存", self.bi_table)
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _=False, row=i, x=sid: self._save_bilingual_row(row, x))
            self.bi_table.setCellWidget(i, 3, btn)

        if self._minutes:
            self.bi_min_src.setHtml(render_markdown_html(str(self._minutes.get("markdown_content") or "")))
            self.bi_min_tgt.setPlainText(str(self._minutes.get("translated_markdown") or ""))
        else:
            self.bi_min_src.setHtml("<p style='color:#71717A;'>尚未生成纪要，请先点击右上角“生成纪要”。</p>")
            self.bi_min_tgt.clear()

    def _save_bilingual_row(self, row: int, seg_id: int) -> None:
        if not self._meeting_id:
            return
        item = self.bi_table.item(row, 2)
        text = item.text().strip() if item else ""
        self._workers.run(
            self._client.update_transcript,
            self._meeting_id,
            seg_id,
            {"translated_text": text},
            on_ok=lambda _: toast_success(self, "译文校对已保存"),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _run_bilingual_translate(self) -> None:
        if not self._meeting_id:
            return
        self.translate_btn.setEnabled(False)
        self.translate_btn.setText("翻译润色中…")
        payload = {
            "source_language": self.bi_src_combo.currentData() or "zh",
            "target_language": self.bi_tgt_combo.currentData() or "en",
            "include_minutes": True,
            "include_transcripts": True,
            "polish": True,
        }
        self._workers.run(
            self._client.translate_meeting,
            self._meeting_id,
            payload,
            on_ok=lambda _: (toast_success(self, "双语翻译与润色已完成"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "双语翻译失败", format_error(e)),
            on_finally=lambda: (self.translate_btn.setEnabled(True), self.translate_btn.setText("AI 双语翻译与润色")),
        )

    def _save_translated_minutes(self) -> None:
        if not self._meeting_id or not self._minutes:
            toast_warning(self, "暂无可保存纪要")
            return
        payload = {
            "expected_version": self._minutes.get("current_version"),
            "translated_markdown": self.bi_min_tgt.toPlainText(),
            "change_note": "校对双语纪要译文",
        }
        self._workers.run(
            self._client.update_meeting_minutes,
            self._meeting_id,
            payload,
            on_ok=lambda _: (toast_success(self, "双语纪要译文已保存"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    # =========================================================================
    # Minutes SSE Generation, Bidirectional Cards, Versioning & Diff/Rollback
    # =========================================================================
    def run_generate_minutes(self) -> None:
        if not self._meeting_id:
            return
        if self._minutes_worker and self._minutes_worker.isRunning():
            return
        self.gen_minutes_btn.setEnabled(False)
        self.min_regen_btn.setEnabled(False)
        self.sse_banner.setVisible(True)
        self.sse_progress.setValue(8)
        self.sse_pct_lbl.setText("8%")
        self.sse_step_lbl.setText("步骤 1/5：准备上下文并启动纪要生成流水线…")

        payload = {
            "expected_version": self._minutes.get("current_version") if self._minutes else None,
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
        pct = min(96, max(15, int(step_idx * 19)))
        self.sse_progress.setValue(pct)
        self.sse_pct_lbl.setText(f"{pct}%")
        tool = trace.get("tool") or trace.get("step") or f"阶段 {step_idx}"
        summary = trace.get("summary") or trace.get("detail") or ""
        self.sse_step_lbl.setText(f"步骤 {step_idx}/5：{tool}" + (f" — {summary}" if summary else ""))

    def _on_minutes_sse_done(self, _res: dict[str, Any]) -> None:
        self.sse_progress.setValue(100)
        self.sse_pct_lbl.setText("100%")
        self.sse_banner.setVisible(False)
        self.gen_minutes_btn.setEnabled(True)
        self.min_regen_btn.setEnabled(True)
        toast_success(self, "会议纪要与待办已生成", "已自动归档新版本并切换至纪要视图。")
        self.tabs.setCurrentItem("minutes")
        self.stack.setCurrentIndex(2)
        if self._meeting_id:
            self.load_meeting(self._meeting_id)

    def _on_minutes_sse_failed(self, code: int, msg: str) -> None:
        self.sse_banner.setVisible(False)
        self.gen_minutes_btn.setEnabled(True)
        self.min_regen_btn.setEnabled(True)
        if code == 409:
            toast_warning(self, "版本已更新，请重试", msg)
            if self._meeting_id:
                self.load_meeting(self._meeting_id)
        else:
            toast_error(self, "纪要生成失败", msg)

    def _render_minutes(self, agent_runs: list[dict[str, Any]]) -> None:
        # Agent traces strip
        while self.trace_strip_lay.count():
            it = self.trace_strip_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        latest_traces: list[dict[str, Any]] = []
        for run in agent_runs:
            if run.get("task_type") == "minutes_pipeline":
                latest_traces = run.get("tool_traces") or safe_json_list(run.get("tool_traces_json"))
                break
        if latest_traces:
            self.trace_strip_lay.addWidget(CaptionLabel("Agent 执行轨迹：", self.trace_strip))
            for tr in latest_traces[:6]:
                name = str(tr.get("tool") or tr.get("step") or "tool")
                ms = tr.get("elapsed_ms")
                self.trace_strip_lay.addWidget(make_tag(f"{name}" + (f" {ms}ms" if ms is not None else ""), "neutral"))
            self.trace_strip_lay.addStretch(1)
            self.trace_strip.setVisible(True)
        else:
            self.trace_strip.setVisible(False)

        m = self._minutes
        if not m:
            self._updating_minutes_ui = True
            try:
                self.min_preview.setHtml("<p style='color:#71717A;'>当前会议尚未生成纪要。请点击右上角“生成纪要”运行 5 阶段 AI 纪要流水线。</p>")
                self.min_md_edit.blockSignals(True)
                self.min_md_edit.clear()
                self.min_md_edit.blockSignals(False)
                self.card_title_edit.clear()
                self.card_summary_edit.clear()
                self.card_sections_edit.clear()
                self.card_decisions_edit.clear()
                self.card_risks_edit.clear()
            finally:
                self._updating_minutes_ui = False
            self._minutes_dirty = False
            self._cards_dirty = False
            return

        for i in range(self.min_status_combo.count()):
            if self.min_status_combo.itemData(i) == m.get("status"):
                self.min_status_combo.setCurrentIndex(i)
                break

        self._updating_minutes_ui = True
        try:
            md = str(m.get("markdown_content") or "")
            self.min_preview.setHtml(render_markdown_html(md))
            self.min_md_edit.blockSignals(True)
            self.min_md_edit.setPlainText(md)
            self.min_md_edit.blockSignals(False)

            # Populate Visual Card fields
            self.card_title_edit.setText(str(m.get("title") or ""))
            self.card_summary_edit.setPlainText(str(m.get("summary") or ""))
            secs = m.get("sections") or safe_json_list(m.get("sections_json"))
            sec_blocks: list[str] = []
            for s in secs:
                if isinstance(s, dict):
                    t = s.get("title") or s.get("heading") or "章节"
                    c = s.get("content") or s.get("summary") or ""
                    pts = s.get("points") or s.get("bullets") or []
                    body = c + ("\n" + "\n".join(f"- {p}" for p in pts) if pts else "")
                    sec_blocks.append(f"## {t}\n{body.strip()}")
                else:
                    sec_blocks.append(str(s))
            self.card_sections_edit.setPlainText("\n\n".join(sec_blocks))

            decs = m.get("decisions") or safe_json_list(m.get("decisions_json"))
            self.card_decisions_edit.setPlainText(
                "\n".join(d.get("content") or d.get("title") or str(d) if isinstance(d, dict) else str(d) for d in decs)
            )
            risks = m.get("risks") or safe_json_list(m.get("risks_json"))
            self.card_risks_edit.setPlainText(
                "\n".join(r.get("content") or r.get("title") or str(r) if isinstance(r, dict) else str(r) for r in risks)
            )
        finally:
            self._updating_minutes_ui = False
        self._minutes_dirty = False
        self._cards_dirty = False

    def _switch_minutes_mode(self, idx: int) -> None:
        if self.min_stack.currentIndex() == 1 and idx != 1 and self._cards_dirty:
            md, _, _, _ = self._compose_markdown_from_cards()
            self.min_md_edit.blockSignals(True)
            self.min_md_edit.setPlainText(md)
            self.min_md_edit.blockSignals(False)
            self._cards_dirty = False
        if idx == 0:
            self.min_preview.setHtml(render_markdown_html(self.min_md_edit.toPlainText()))
        self.min_stack.setCurrentIndex(idx)

    def _mark_minutes_dirty(self) -> None:
        if not self._updating_minutes_ui:
            self._minutes_dirty = True

    def _mark_cards_dirty(self) -> None:
        if not self._updating_minutes_ui:
            self._cards_dirty = True
            self._minutes_dirty = True

    def _compose_markdown_from_cards(self) -> tuple[str, list[dict[str, Any]], list[str], list[str]]:
        title = self.card_title_edit.text().strip() or (self._meeting or {}).get("title") or "会议纪要"
        summary = self.card_summary_edit.toPlainText().strip()
        raw_secs = self.card_sections_edit.toPlainText().strip()
        sections: list[dict[str, Any]] = []
        if raw_secs:
            chunks = raw_secs.split("\n## ")
            for i, ch in enumerate(chunks):
                clean = ch[3:] if (i == 0 and ch.startswith("## ")) else ch
                lines = clean.splitlines()
                if lines:
                    sections.append({"title": lines[0].strip(), "content": "\n".join(lines[1:]).strip()})
        decisions = [x.strip() for x in self.card_decisions_edit.toPlainText().splitlines() if x.strip()]
        risks = [x.strip() for x in self.card_risks_edit.toPlainText().splitlines() if x.strip()]

        md_parts = [f"# {title}"]
        if summary:
            md_parts.append(f"## 执行摘要\n\n{summary}")
        for sec in sections:
            md_parts.append(f"## {sec['title']}\n\n{sec['content']}")
        if decisions:
            md_parts.append("## 关键决议\n\n" + "\n".join(f"- {d}" for d in decisions))
        if risks:
            md_parts.append("## 风险与待跟进问题\n\n" + "\n".join(f"- {r}" for r in risks))
        return "\n\n".join(md_parts), sections, decisions, risks

    def _save_minutes_new_version(self) -> None:
        if not self._meeting_id or not self._minutes:
            toast_warning(self, "请先生成会议纪要")
            return
        note = self.min_note_edit.text().strip() or "桌面端人工编辑更新"
        status_val = str(self.min_status_combo.currentData() or "draft")
        if self.min_stack.currentIndex() == 1:
            md, sections, decisions, risks = self._compose_markdown_from_cards()
            payload: dict[str, Any] = {
                "expected_version": self._minutes.get("current_version"),
                "title": self.card_title_edit.text().strip() or self._minutes.get("title"),
                "summary": self.card_summary_edit.toPlainText().strip(),
                "sections_json": json.dumps(sections, ensure_ascii=False),
                "decisions_json": json.dumps(decisions, ensure_ascii=False),
                "risks_json": json.dumps(risks, ensure_ascii=False),
                "markdown_content": md,
                "status": status_val,
                "change_note": note,
            }
        else:
            payload = {
                "expected_version": self._minutes.get("current_version"),
                "markdown_content": self.min_md_edit.toPlainText(),
                "status": status_val,
                "change_note": note,
            }

        def _ok(updated: dict[str, Any]) -> None:
            self._minutes_dirty = False
            self.min_note_edit.clear()
            toast_success(self, f"已保存为版本 v{updated.get('current_version', '')}")
            self.load_meeting(self._meeting_id)

        def _err(exc: Any) -> None:
            if isinstance(exc, ApiError) and exc.status_code == 409:
                toast_warning(self, "检测到并发版本冲突", "已为您刷新最新纪要版本，请确认后再次保存。")
                self.load_meeting(self._meeting_id)
                return
            toast_error(self, "保存纪要失败", format_error(exc))

        self._workers.run(self._client.update_meeting_minutes, self._meeting_id, payload, on_ok=_ok, on_err=_err)

    def _render_versions(self) -> None:
        self.ver_table.setRowCount(len(self._versions))
        self.v1_combo.clear()
        self.v2_combo.clear()
        for i, v in enumerate(self._versions):
            vno = int(v["version_number"])
            self.ver_table.setRowHeight(i, 34)
            it = QTableWidgetItem(f"v{vno}")
            it.setData(Qt.ItemDataRole.UserRole, vno)
            self.ver_table.setItem(i, 0, it)
            self.ver_table.setItem(i, 1, QTableWidgetItem(str(v.get("change_note") or "")))
            self.ver_table.setItem(i, 2, QTableWidgetItem(format_datetime(v.get("created_at"))))
            self.v1_combo.addItem(f"v{vno}", userData=vno)
            self.v2_combo.addItem(f"v{vno}", userData=vno)
        if len(self._versions) >= 2:
            self.v1_combo.setCurrentIndex(1)
            self.v2_combo.setCurrentIndex(0)

    def _run_version_diff(self) -> None:
        if not self._meeting_id:
            return
        v1 = self.v1_combo.currentData()
        v2 = self.v2_combo.currentData()
        if v1 is None or v2 is None:
            toast_info(self, "暂无可对比版本")
            return
        self._workers.run(
            self._client.diff_minutes_versions,
            self._meeting_id,
            int(v1),
            int(v2),
            on_ok=lambda r: self.diff_browser.setHtml(format_diff_html(str(r.get("unified_diff") or ""))),
            on_err=lambda e: toast_error(self, "版本对比失败", format_error(e)),
        )

    def _rollback_selected_version(self) -> None:
        if not self._meeting_id or not self._minutes:
            return
        rows = self.ver_table.selectionModel().selectedRows()
        if not rows:
            toast_info(self, "请先在版本列表中选择目标版本")
            return
        vno = self.ver_table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        if not confirm_dialog(self, "确认回滚纪要版本", f"确定将当前纪要回滚至历史版本 v{vno} 吗？（会保留历史并生成新版本号）"):
            return
        self._workers.run(
            self._client.rollback_minutes_version,
            self._meeting_id,
            int(vno),
            self._minutes.get("current_version"),
            on_ok=lambda r: (toast_success(self, f"已回滚至 v{vno}（当前 v{r.get('current_version')}）"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "回滚失败", format_error(e)),
        )

    def _archive_minutes(self) -> None:
        if not self._meeting_id:
            return
        self._workers.run(
            self._client.archive_minutes_to_knowledge,
            self._meeting_id,
            on_ok=lambda _: toast_success(self, "纪要已归档至知识库并重建 RAG 索引"),
            on_err=lambda e: toast_error(self, "归档失败", format_error(e)),
        )

    def _export_minutes(self, fmt: str) -> None:
        if not self._meeting_id:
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

    def _render_action_items(self) -> None:
        items = [a for a in self._action_items if not self._action_filter or a.get("status") == self._action_filter]
        self._act_checks: list[tuple[int, CheckBox]] = []
        self.act_table.setRowCount(0)
        self.act_table.setRowCount(len(items))
        for i, a in enumerate(items):
            self.act_table.setRowHeight(i, 44)
            aid = int(a["id"])
            chk = CheckBox("", self.act_table)
            chk_box = QWidget(self.act_table)
            chk_box.setObjectName("TableCellWrap")
            cl = QHBoxLayout(chk_box)
            cl.setContentsMargins(8, 0, 0, 0)
            cl.addWidget(chk)
            self._act_checks.append((aid, chk))
            self.act_table.setCellWidget(i, 0, chk_box)

            t_item = QTableWidgetItem(str(a.get("title") or ""))
            if a.get("description"):
                t_item.setToolTip(str(a["description"]))
            self.act_table.setItem(i, 1, t_item)
            self.act_table.setItem(i, 2, QTableWidgetItem(str(a.get("assignee_name") or "未指派")))

            p_combo = ComboBox(self.act_table)
            for code, lbl in PRIORITY_LABELS.items():
                p_combo.addItem(lbl, userData=code)
            for k in range(p_combo.count()):
                if p_combo.itemData(k) == a.get("priority"):
                    p_combo.setCurrentIndex(k)
                    break
            p_combo.currentIndexChanged.connect(lambda _idx, x=aid, cb=p_combo: self._quick_update_action(x, {"priority": cb.currentData()}))
            self.act_table.setCellWidget(i, 3, p_combo)

            s_combo = ComboBox(self.act_table)
            for code, lbl in ACTION_STATUS_LABELS.items():
                s_combo.addItem(lbl, userData=code)
            for k in range(s_combo.count()):
                if s_combo.itemData(k) == a.get("status"):
                    s_combo.setCurrentIndex(k)
                    break
            s_combo.currentIndexChanged.connect(lambda _idx, x=aid, cb=s_combo: self._quick_update_action(x, {"status": cb.currentData()}))
            self.act_table.setCellWidget(i, 4, s_combo)

            self.act_table.setItem(i, 5, QTableWidgetItem(str(a.get("due_date") or "—")))

            ts = a.get("source_timestamp")
            if ts is not None:
                ts_btn = PushButton(f"▶ {format_seconds(ts)}", self.act_table)
                ts_btn.setFixedHeight(26)
                ts_btn.clicked.connect(lambda _=False, sec=float(ts): self._seek_audio_from_action(sec))
                self.act_table.setCellWidget(i, 6, ts_btn)
            else:
                self.act_table.setItem(i, 6, QTableWidgetItem("—"))

            ops = QWidget(self.act_table)
            ops.setObjectName("TableCellWrap")
            ol = QHBoxLayout(ops)
            ol.setContentsMargins(4, 2, 4, 2)
            ol.setSpacing(4)
            be = TransparentToolButton(FIF.EDIT, ops)
            be.clicked.connect(lambda _=False, item=a: self._edit_action_item(item))
            bd = TransparentToolButton(FIF.DELETE, ops)
            bd.clicked.connect(lambda _=False, x=aid: self._delete_action_item(x))
            ol.addWidget(be)
            ol.addWidget(bd)
            self.act_table.setCellWidget(i, 7, ops)

    def _seek_audio_from_action(self, sec: float) -> None:
        self.tabs.setCurrentItem("transcript")
        self.stack.setCurrentIndex(0)
        if not self.audio_bar.seek_and_play(sec):
            toast_info(self, "当前会议暂无录音")

    def _quick_update_action(self, item_id: int, payload: dict[str, Any]) -> None:
        def _ok(updated: dict[str, Any]) -> None:
            for item in self._action_items:
                if int(item.get("id") or 0) == item_id:
                    item.update(payload)
                    if isinstance(updated, dict):
                        item.update(updated)
                    break

        self._workers.run(
            self._client.update_action_item,
            item_id,
            payload,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "更新待办失败", format_error(e)),
        )

    def _extract_action_items(self) -> None:
        if not self._meeting_id:
            return
        self.act_extract_btn.setEnabled(False)
        self._workers.run(
            self._client.extract_action_items,
            self._meeting_id,
            on_ok=lambda r: (toast_success(self, f"已抽取 {len(r.get('action_items') or r.get('items') or [])} 项待办"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "抽取待办失败", format_error(e)),
            on_finally=lambda: self.act_extract_btn.setEnabled(True),
        )

    def _batch_confirm_actions(self) -> None:
        ids = [aid for aid, chk in getattr(self, "_act_checks", []) if chk.isChecked()]
        if not ids:
            toast_info(self, "请先勾选需要确认的待办事项")
            return
        self._workers.run(
            self._client.batch_confirm_action_items,
            ids,
            "confirmed",
            on_ok=lambda r: (toast_success(self, f"已批量确认 {r.get('updated_count', len(ids))} 项待办"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "批量确认失败", format_error(e)),
        )

    def _edit_action_item(self, item: dict[str, Any] | None) -> None:
        if not self._meeting_id:
            return
        dlg = _ActionItemEditDialog(self._meeting_id, item=item, parent=self.window())
        if not dlg.exec():
            return
        payload = dlg.get_payload()
        if item:
            self._workers.run(
                self._client.update_action_item,
                int(item["id"]),
                payload,
                on_ok=lambda _: (toast_success(self, "待办已更新"), self.load_meeting(self._meeting_id)),
                on_err=lambda e: toast_error(self, "更新失败", format_error(e)),
            )
        else:
            self._workers.run(
                self._client.create_action_item,
                payload,
                on_ok=lambda _: (toast_success(self, "待办已创建"), self.load_meeting(self._meeting_id)),
                on_err=lambda e: toast_error(self, "创建失败", format_error(e)),
            )

    def _delete_action_item(self, item_id: int) -> None:
        if not confirm_dialog(self, "删除待办事项", "确定删除该待办事项吗？", yes_text="删除"):
            return
        self._workers.run(
            self._client.delete_action_item,
            item_id,
            on_ok=lambda _: (toast_success(self, "已删除待办"), self.load_meeting(self._meeting_id)),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    # =========================================================================
    # Header Popups & Quick Meeting Update
    # =========================================================================
    def _on_quick_status_changed(self) -> None:
        if not self._meeting_id or not self._meeting:
            return
        st = self.status_combo.currentData()
        if st and st != self._meeting.get("status"):
            def _ok(_res: Any) -> None:
                if self._meeting is not None:
                    self._meeting["status"] = st
                toast_success(self, "会议状态已更新")

            self._workers.run(
                self._client.update_meeting,
                self._meeting_id,
                {"status": st},
                on_ok=_ok,
                on_err=lambda e: toast_error(self, "状态更新失败", format_error(e)),
            )

    def _edit_meeting_info(self) -> None:
        if not self._meeting_id:
            return

        def _fetch():
            return (
                self._client.list_organizations(),
                self._client.list_rooms(),
                self._client.list_participants(),
                self._client.list_templates(),
                self._client.get_settings(),
                self._client.get_meeting(self._meeting_id),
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
                self._submit_meeting_info_update(self._meeting_id, payload)

        self._workers.run(_fetch, on_ok=_ok)

    def _submit_meeting_info_update(self, meeting_id: int, payload: dict[str, Any]) -> None:
        def _err(exc: Any) -> None:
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
            on_ok=lambda _: (toast_success(self, "会议信息与参会人已更新"), self.load_meeting(meeting_id)),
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
        self._floating_win = win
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
        dlg = VoiceQADialog(self._client, self._meeting, parent=self.window())
        self._qa_dialog = dlg
        dlg.show()
        dlg.raise_()

    def open_email_draft(self) -> None:
        if not self._meeting:
            return
        dlg = EmailDraftDialog(self._client, self._meeting, parent=self.window())
        dlg.exec()

    def reapply_theme(self) -> None:
        self.speaker_bar.update()
        if self._minutes:
            self.min_preview.setHtml(render_markdown_html(self.min_md_edit.toPlainText()))
            self.bi_min_src.setHtml(render_markdown_html(str(self._minutes.get("markdown_content") or "")))

    def shutdown(self) -> None:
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

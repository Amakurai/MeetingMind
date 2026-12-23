"""Standalone AI Agent Workspace (AI Agent 助手) — Multi-turn Chat & Autonomous Tool Execution."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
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
    IndeterminateProgressBar,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    TitleLabel,
    TogglePushButton,
    TransparentToolButton,
)

from qt_frontend.api_client import AgentChatStreamWorker, BackendClient, run_parallel
from qt_frontend.audio_helper import WavMicRecorder
from qt_frontend.meeting_flow import asr_available
from qt_frontend.theme import (
    AGENT_TASK_LABELS,
    MEETING_STATUS_LABELS,
    format_datetime,
    make_hline,
    make_tag,
    palette_tokens,
    render_markdown_html,
    ui_font,
)
from qt_frontend.ui_utils import (
    WorkerPool,
    format_error,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)

_GLOBAL_PRESETS: tuple[tuple[str, str], ...] = (
    ("汇总最近会议进展", "列出最近的会议清单，并汇总每场会议的纪要和待办进展"),
    ("统计待确认待办", "统计全部会议中尚未确认和高优先级的待办事项清单"),
    ("检索知识库资料", "检索知识库中与当前核心项目相关的方案资料和专业术语"),
    ("会议室使用分析", "统计各会议室的使用次数和会议场景分布"),
)

_MEETING_PRESETS: tuple[tuple[str, str], ...] = (
    ("一键全流程闭环", "全链路处理本次会议：整理转写、术语纠偏、生成纪要并抽取待办、双语翻译润色，最后起草跟进邮件"),
    ("生成纪要与待办", "整理当前会议转写并修正专业术语，然后生成结构化会议纪要并提取待办事项"),
    ("总结核心决议与风险", "结合本次会议转写与纪要，帮我总结核心决议、关键风险点以及需要重点跟进的负责人"),
    ("起草中英跟进邮件", "将会议转写和纪要翻译润色为双语，并基于决议和待办起草一封跟进邮件草稿"),
)

_TOOL_CATALOG: tuple[tuple[str, str, bool], ...] = (
    ("会议列表检索", "全局查看各会议状态与进度", False),
    ("混合 RAG 检索", "跨 5 类知识源检索方案与术语", False),
    ("只读 SQL 分析", "跨会议统计待办、参会人与会议室", False),
    ("转写原话溯源", "按时间戳检索单场会议发言原句", True),
    ("转写口语整理", "去除口水词并顺滑标点断句", True),
    ("专业术语纠偏", "基于术语表自动修正同音错字", True),
    ("结构化纪要生成", "自动生成带版本号的会议纪要", True),
    ("行动待办抽取", "提取责任人、截止日期与优先级", True),
    ("双语翻译润色", "术语感知翻译转写与纪要全文", True),
    ("跟进邮件草稿", "生成可发送/导出 .eml 的邮件", True),
)


class _ChatInputEdit(PlainTextEdit):
    """Multi-line chat composer: Enter sends, Shift+Enter inserts newline."""

    submit_requested = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ):
            event.accept()
            self.submit_requested.emit()
            return
        super().keyPressEvent(event)


class _AutoHeightMarkdownBrowser(QTextBrowser):
    """Frameless Markdown viewer that sizes vertically to its document so outer scroll stays smooth."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ChatMarkdownBody")
        self.setOpenExternalLinks(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(2)
        self._raw_markdown = ""
        self.document().contentsChanged.connect(self._sync_height)

    def set_markdown(self, md_text: str) -> None:
        self._raw_markdown = md_text
        self.setHtml(render_markdown_html(md_text))
        QTimer.singleShot(0, self._sync_height)

    def reapply_theme(self) -> None:
        self.setHtml(render_markdown_html(self._raw_markdown))
        QTimer.singleShot(0, self._sync_height)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._sync_height()

    def _sync_height(self) -> None:
        width = max(180, self.viewport().width() or self.width() - 4)
        self.document().setTextWidth(width)
        doc_h = int(self.document().size().height()) + 8
        self.setFixedHeight(max(34, doc_h))


class _AgentTurnCard(QFrame):
    """Rendered Agent reply card with live SSE tool trace panel, Markdown reply & quick workbench jump."""

    open_meeting_clicked = pyqtSignal(int)

    def __init__(
        self,
        scope_label: str,
        timestamp: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ChatAgentCard")
        self._raw_text = ""
        self._resolved_meeting_id: int | None = None
        self._step_lines: dict[int, str] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        # Header row
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self.role_tag = make_tag("AI Agent", "accent")
        self.scope_lbl = CaptionLabel(scope_label, self)
        self.mode_tag = make_tag("思考中…", "neutral")
        self.time_lbl = CaptionLabel(timestamp, self)
        self.copy_btn = TransparentToolButton(FIF.COPY, self)
        self.copy_btn.setToolTip("复制回复内容")
        self.copy_btn.clicked.connect(self._copy_reply)
        self.copy_btn.setVisible(False)

        self.jump_btn = PushButton(FIF.DOCUMENT, "前往工作台查看", self)
        self.jump_btn.setFixedHeight(26)
        self.jump_btn.clicked.connect(self._emit_jump)
        self.jump_btn.setVisible(False)

        hdr.addWidget(self.role_tag)
        hdr.addWidget(self.scope_lbl)
        hdr.addWidget(self.mode_tag)
        hdr.addStretch(1)
        hdr.addWidget(self.time_lbl)
        hdr.addWidget(self.jump_btn)
        hdr.addWidget(self.copy_btn)
        lay.addLayout(hdr)

        # Live tool traces box (hidden until at least one tool runs)
        self.trace_box = QFrame(self)
        self.trace_box.setObjectName("AgentTraceBox")
        trace_lay = QVBoxLayout(self.trace_box)
        trace_lay.setContentsMargins(10, 8, 10, 8)
        trace_lay.setSpacing(4)
        self.trace_title = CaptionLabel("工具执行轨迹", self.trace_box)
        self.trace_body = QLabel("", self.trace_box)
        self.trace_body.setWordWrap(True)
        self.trace_body.setFont(ui_font(9))
        self.trace_body.setTextFormat(Qt.TextFormat.PlainText)
        trace_lay.addWidget(self.trace_title)
        trace_lay.addWidget(self.trace_body)
        self.trace_box.setVisible(False)
        lay.addWidget(self.trace_box)

        # Markdown body
        self.body = _AutoHeightMarkdownBrowser(self)
        self.body.set_markdown("*正在理解你的需求并规划执行步骤…*")
        lay.addWidget(self.body)

        # Artifacts badge row (optional)
        self.artifact_row = QHBoxLayout()
        self.artifact_row.setSpacing(6)
        self.artifact_wrap = QWidget(self)
        self.artifact_wrap.setLayout(self.artifact_row)
        self.artifact_wrap.setVisible(False)
        lay.addWidget(self.artifact_wrap)

    def update_step(self, step_index: int, trace: dict[str, Any]) -> None:
        status = str(trace.get("status") or "completed")
        icon = "⏳" if status == "running" else ("❌" if status == "error" else "✅")
        tool_key = str(trace.get("tool") or "agent")
        label = str(trace.get("label") or AGENT_TASK_LABELS.get(tool_key, tool_key))
        summary = str(trace.get("summary") or "").strip()
        dur = int(trace.get("duration_ms") or 0)
        suffix = f" ({dur}ms)" if dur > 0 and status != "running" else ""
        self._step_lines[step_index] = f"{icon} {label}：{summary}{suffix}"
        ordered = [self._step_lines[k] for k in sorted(self._step_lines)]
        self.trace_body.setText("\n".join(ordered))
        self.trace_box.setVisible(True)
        self.mode_tag.setText("正在调度工具…")

    def set_result(self, result: dict[str, Any]) -> None:
        answer = str(result.get("answer") or "已完成处理。").strip()
        self._raw_text = answer
        self.body.set_markdown(answer)
        self.copy_btn.setVisible(True)

        mode = str(result.get("mode") or "")
        mode_text = "大模型自主规划" if mode == "llm_function_calling" else "本地规则引擎"
        self.mode_tag.setText(mode_text)

        traces = result.get("tool_traces") or []
        if traces and not self._step_lines:
            for idx, tr in enumerate(traces):
                self.update_step(idx, tr)
        elif traces:
            self.trace_title.setText(f"工具执行轨迹（共 {len(traces)} 步）")

        resolved_mid = result.get("resolved_meeting_id")
        resolved_title = str(result.get("resolved_meeting_title") or "").strip()
        if resolved_mid:
            self._resolved_meeting_id = int(resolved_mid)
            if resolved_title:
                self.scope_lbl.setText(f"会议 #{resolved_mid} · {resolved_title}")
            self.jump_btn.setVisible(True)
            if result.get("mutated"):
                self.jump_btn.setText("查看更新后的工作台")

        # Build concise artifact summary badges
        artifacts = result.get("artifacts") or {}
        tags: list[tuple[str, str]] = []
        if isinstance(artifacts.get("minutes"), dict):
            ver = artifacts["minutes"].get("version", 1)
            tags.append((f"纪要 v{ver} 已更新", "success"))
        if artifacts.get("action_items_count") is not None:
            tags.append((f"待办 {artifacts['action_items_count']} 条", "accent"))
        if isinstance(artifacts.get("translation"), dict):
            tr_art = artifacts["translation"]
            tags.append((f"已翻译 {tr_art.get('translated_segments', 0)} 句", "accent"))
        if isinstance(artifacts.get("email_draft"), dict):
            tags.append(("跟进邮件草稿已生成", "success"))
        if isinstance(artifacts.get("sql_result"), dict):
            tags.append((f"SQL 返回 {artifacts['sql_result'].get('row_count', 0)} 行", "neutral"))
        if isinstance(artifacts.get("rag_citations"), list) and artifacts["rag_citations"]:
            tags.append((f"知识库命中 {len(artifacts['rag_citations'])} 条", "neutral"))

        if tags:
            while self.artifact_row.count():
                item = self.artifact_row.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            for text, tone in tags:
                self.artifact_row.addWidget(make_tag(text, tone))
            self.artifact_row.addStretch(1)
            self.artifact_wrap.setVisible(True)

    def set_error(self, message: str) -> None:
        self._raw_text = f"执行失败：{message}"
        self.mode_tag.setText("执行异常")
        self.body.set_markdown(f"**请求未能完成**：{message}")
        self.copy_btn.setVisible(True)

    def reapply_theme(self) -> None:
        self.body.reapply_theme()

    def _copy_reply(self) -> None:
        if not self._raw_text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._raw_text)
            toast_info(self.window(), "已复制 Agent 回复内容")

    def _emit_jump(self) -> None:
        if self._resolved_meeting_id is not None:
            self.open_meeting_clicked.emit(self._resolved_meeting_id)


class AgentInterface(QWidget):
    """Top-level standalone conversational AI Agent & task orchestrator."""

    open_meeting_requested = pyqtSignal(int)
    open_settings_requested = pyqtSignal()

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("agentInterface")
        self._client = client
        self._workers = WorkerPool()
        self._stream_worker: AgentChatStreamWorker | None = None
        self._last_version = -1
        self._meetings: list[dict[str, Any]] = []
        self._settings: dict[str, Any] = {}
        self._history: list[dict[str, str]] = []
        self._export_records: list[dict[str, Any]] = []
        self._agent_cards: list[_AgentTurnCard] = []
        self._pending_meeting_id: int | None = None
        self._wb_meeting_id: int | None = None
        self._wb_meeting_title: str = ""
        self._active_card: _AgentTurnCard | None = None
        self._sending = False
        self._voice_transcribing = False
        self._recorder = WavMicRecorder(self)
        self._recorder.elapsed_changed.connect(self._on_mic_elapsed)
        self._recorder.error_occurred.connect(lambda m: toast_warning(self, "录音失败", m))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 16)
        root.setSpacing(12)

        # ---- Top Header ----
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title_box.addWidget(TitleLabel("AI Agent 助手", self))
        sub = CaptionLabel("在工作台外以多轮对话沟通思路、跨会议检索分析，或直接调度 9 大工具一键完成会议任务。", self)
        sub.setWordWrap(True)
        title_box.addWidget(sub)

        self.model_tag = make_tag("引擎检测中…", "neutral")
        self.settings_btn = PushButton(FIF.SETTING, "模型设置", self)
        self.settings_btn.clicked.connect(self.open_settings_requested.emit)
        self.export_btn = PushButton(FIF.DOWNLOAD, "导出对话", self)
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self.export_conversation)
        self.clear_btn = PushButton(FIF.DELETE, "清空对话", self)
        self.clear_btn.clicked.connect(self.clear_conversation)

        hdr.addLayout(title_box, 1)
        hdr.addWidget(self.model_tag)
        hdr.addWidget(self.settings_btn)
        hdr.addWidget(self.export_btn)
        hdr.addWidget(self.clear_btn)
        root.addLayout(hdr)

        # ---- Scope & Execution Policy Strip ----
        scope_card = QFrame(self)
        scope_card.setObjectName("SectionPanel")
        scope_lay = QHBoxLayout(scope_card)
        scope_lay.setContentsMargins(14, 10, 14, 10)
        scope_lay.setSpacing(10)

        scope_lay.addWidget(StrongBodyLabel("对话范围", scope_card))
        self.scope_combo = ComboBox(scope_card)
        self.scope_combo.setMinimumWidth(180)
        self.scope_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.scope_combo.addItem("全局工作区（跨会议问答 · SQL 分析 · 知识库检索）", userData=None)
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)

        self.refresh_btn = TransparentToolButton(FIF.SYNC, scope_card)
        self.refresh_btn.setToolTip("刷新会议列表与运行记录")
        self.refresh_btn.clicked.connect(self.refresh_data)

        self.bind_wb_btn = PushButton(FIF.LINK, "绑定当前工作台会议", scope_card)
        self.bind_wb_btn.setVisible(False)
        self.bind_wb_btn.clicked.connect(self._bind_workbench_meeting)

        self.open_wb_btn = PushButton(FIF.DOCUMENT, "进入工作台", scope_card)
        self.open_wb_btn.setEnabled(False)
        self.open_wb_btn.clicked.connect(self._open_selected_meeting)

        self.allow_actions_chk = CheckBox("允许执行工具", scope_card)
        self.allow_actions_chk.setChecked(True)
        self.allow_actions_chk.setToolTip("关闭后仅允许对话与只读查询，不会修改会议转写、纪要或邮件草稿")

        scope_lay.addWidget(self.scope_combo, 1)
        scope_lay.addWidget(self.refresh_btn)
        scope_lay.addWidget(self.bind_wb_btn)
        scope_lay.addWidget(self.open_wb_btn)
        scope_lay.addWidget(self.allow_actions_chk)
        root.addWidget(scope_card)

        # ---- Main Split Workspace (Left Chat, Right Capabilities & Recent Runs) ----
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setHandleWidth(6)

        # Left Chat Container
        chat_panel = QFrame(splitter)
        chat_panel.setObjectName("SectionPanel")
        chat_lay = QVBoxLayout(chat_panel)
        chat_lay.setContentsMargins(14, 12, 14, 12)
        chat_lay.setSpacing(10)

        # Scrollable Chat Feed
        self.chat_scroll = QScrollArea(chat_panel)
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.chat_host = QWidget(self.chat_scroll)
        self.chat_feed_layout = QVBoxLayout(self.chat_host)
        self.chat_feed_layout.setContentsMargins(4, 4, 8, 8)
        self.chat_feed_layout.setSpacing(12)
        self.chat_feed_layout.addStretch(1)
        self.chat_scroll.setWidget(self.chat_host)
        chat_lay.addWidget(self.chat_scroll, 1)

        # Empty / Welcome Panel (inserted into chat feed when empty)
        self.welcome_box = self._build_welcome_panel()
        self.chat_feed_layout.insertWidget(0, self.welcome_box)

        # Quick Prompt Chips Bar
        self.chips_row = QHBoxLayout()
        self.chips_row.setSpacing(6)
        self._preset_buttons: list[QPushButton] = []
        for idx in range(4):
            btn = QPushButton("", chat_panel)
            btn.setObjectName("AgentPromptChip")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._trigger_preset(i))
            self._preset_buttons.append(btn)
            self.chips_row.addWidget(btn)
        chat_lay.addLayout(self.chips_row)

        # Running progress indicator
        self.progress_bar = IndeterminateProgressBar(chat_panel)
        self.progress_bar.setVisible(False)
        chat_lay.addWidget(self.progress_bar)

        # Bottom Composer
        composer = QHBoxLayout()
        composer.setSpacing(8)
        self.input_edit = _ChatInputEdit(chat_panel)
        self.input_edit.setPlaceholderText(
            "输入你想交流的问题或需要执行的任务，例如「统计所有待确认待办」或「帮我一键生成纪要并起草邮件」… (Enter 发送，Shift+Enter 换行)"
        )
        self.input_edit.setFixedHeight(68)
        self.input_edit.submit_requested.connect(self.send_current_message)

        send_col = QVBoxLayout()
        send_col.setSpacing(6)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.mic_btn = TogglePushButton(FIF.MICROPHONE, "语音", chat_panel)
        self.mic_btn.setFixedHeight(36)
        self.mic_btn.setToolTip("点击开始麦克风语音输入，再次点击自动转写为文字")
        self.mic_btn.clicked.connect(self._toggle_voice_input)
        self.send_btn = PrimaryPushButton(FIF.SEND, "发送", chat_panel)
        self.send_btn.setFixedWidth(92)
        self.send_btn.setFixedHeight(36)
        self.send_btn.clicked.connect(self.send_current_message)
        btn_row.addWidget(self.mic_btn)
        btn_row.addWidget(self.send_btn)
        self.status_hint = CaptionLabel("就绪", chat_panel)
        self.status_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        send_col.addLayout(btn_row)
        send_col.addWidget(self.status_hint)
        send_col.addStretch(1)

        composer.addWidget(self.input_edit, 1)
        composer.addLayout(send_col)
        chat_lay.addLayout(composer)

        # Right Rail: Capabilities + Recent Runs
        right_panel = QFrame(splitter)
        right_panel.setObjectName("SectionPanel")
        right_panel.setMinimumWidth(240)
        right_panel.setMaximumWidth(340)
        right_lay = QVBoxLayout(right_panel)
        right_lay.setContentsMargins(14, 12, 14, 12)
        right_lay.setSpacing(10)

        right_lay.addWidget(StrongBodyLabel("可调度能力", right_panel))
        cap_hint = CaptionLabel("全局模式支持跨会议问答、知识库与 SQL 统计；绑定会议后解锁全部 9 大执行工具。", right_panel)
        cap_hint.setWordWrap(True)
        right_lay.addWidget(cap_hint)

        self.tools_list = QListWidget(right_panel)
        self.tools_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tools_list.setMaximumHeight(250)
        self._populate_tools_list()
        right_lay.addWidget(self.tools_list)

        right_lay.addWidget(make_hline())
        runs_hdr = QHBoxLayout()
        runs_hdr.addWidget(StrongBodyLabel("最近 Agent 记录", right_panel))
        runs_hdr.addStretch(1)
        self.runs_count_lbl = CaptionLabel("0 条", right_panel)
        runs_hdr.addWidget(self.runs_count_lbl)
        right_lay.addLayout(runs_hdr)

        self.runs_list = QListWidget(right_panel)
        self.runs_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.runs_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.runs_list.itemClicked.connect(self._on_recent_run_clicked)
        right_lay.addWidget(self.runs_list, 1)

        splitter.addWidget(chat_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([860, 290])
        root.addWidget(splitter, 1)

        self._update_presets()

    def _build_welcome_panel(self) -> QFrame:
        box = QFrame(self.chat_host)
        box.setObjectName("AgentTraceBox")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)
        lay.addWidget(StrongBodyLabel("你好，我是 MeetingMind AI Agent", box))
        desc = BodyLabel(
            "你可以像日常沟通一样直接发消息给我：既可以在「全局工作区」跨会议查进度、做 SQL 统计、检索知识库，"
            "也可以在上方绑定一场具体会议，直接让我整理转写、纠偏术语、生成纪要、双语翻译或起草跟进邮件。",
            box,
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)
        tip = CaptionLabel("点击下方快捷指令可一键体验，或直接在底部输入框开始对话。", box)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        return box

    def _populate_tools_list(self) -> None:
        self.tools_list.clear()
        has_meeting = self.current_meeting_id() is not None
        for name, desc, needs_meeting in _TOOL_CATALOG:
            tag = "需选会议" if (needs_meeting and not has_meeting) else "已就绪"
            item = QListWidgetItem(f"{name}  [{tag}]\n{desc}")
            item.setToolTip(f"{name}：{desc}")
            self.tools_list.addItem(item)

    def current_meeting_id(self) -> int | None:
        val = self.scope_combo.currentData()
        return int(val) if val is not None else None

    def select_meeting(self, meeting_id: int | None) -> None:
        """Bind the Agent scope to a specific meeting (or None for Global Workspace)."""
        self._pending_meeting_id = meeting_id
        for idx in range(self.scope_combo.count()):
            if self.scope_combo.itemData(idx) == meeting_id:
                self.scope_combo.setCurrentIndex(idx)
                self._pending_meeting_id = None
                return
        if meeting_id is not None:
            self.refresh_data()

    def set_workbench_meeting(self, meeting_id: int | None, title: str = "") -> None:
        """Inform the Agent Hub which meeting is currently open in the Workbench for 1-click binding."""
        self._wb_meeting_id = int(meeting_id) if meeting_id is not None else None
        self._wb_meeting_title = (title or "").strip()
        self._sync_bind_wb_btn()

    def _sync_bind_wb_btn(self) -> None:
        show = self._wb_meeting_id is not None and self.current_meeting_id() != self._wb_meeting_id
        self.bind_wb_btn.setVisible(show)
        if show:
            self.bind_wb_btn.setText("绑定工作台会议")
            self.bind_wb_btn.setToolTip(
                f"一键切换对话范围到工作台当前打开的会议：《{self._wb_meeting_title or self._wb_meeting_id}》"
            )

    def _bind_workbench_meeting(self) -> None:
        if self._wb_meeting_id is not None:
            self.select_meeting(self._wb_meeting_id)
            toast_info(self, f"已绑定当前工作台会议：{self._wb_meeting_title or f'#{self._wb_meeting_id}'}")

    def apply_settings(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings)
        has_key = bool(settings.get("has_llm_api_key"))
        model = str(settings.get("llm_model") or "deepseek-flash").strip()
        if has_key:
            self.model_tag.setText(f"模型：{model}")
            self.model_tag.setProperty("tagTone", "success")
        else:
            self.model_tag.setText("离线规则引擎")
            self.model_tag.setProperty("tagTone", "warning")
        self.model_tag.style().unpolish(self.model_tag)
        self.model_tag.style().polish(self.model_tag)

    def refresh_if_stale(self) -> None:
        if self._last_version != self._client.mutation_seq:
            self.refresh_data()

    def refresh_data(self) -> None:
        def _fetch() -> dict[str, Any]:
            meetings, settings, runs = run_parallel(
                self._client.list_meetings,
                self._client.get_settings,
                lambda: self._client.list_admin_agent_runs(limit=15),
            )
            return {"meetings": meetings, "settings": settings, "runs": runs}

        def _ok(data: dict[str, Any]) -> None:
            self._last_version = self._client.mutation_seq
            self._meetings = list(data.get("meetings") or [])
            self._populate_scope_combo()
            if isinstance(data.get("settings"), dict):
                self.apply_settings(data["settings"])
            self._render_recent_runs(list(data.get("runs") or []))

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "刷新 AI Agent 状态失败", format_error(e)),
        )

    def _populate_scope_combo(self) -> None:
        target_mid = self._pending_meeting_id if self._pending_meeting_id is not None else self.current_meeting_id()
        self.scope_combo.blockSignals(True)
        try:
            self.scope_combo.clear()
            self.scope_combo.addItem("全局工作区（跨会议问答 · SQL 分析 · 知识库检索）", userData=None)
            selected_idx = 0
            for m in self._meetings:
                mid = int(m["id"])
                title = str(m.get("title") or f"会议 #{mid}")
                st = MEETING_STATUS_LABELS.get(str(m.get("status") or ""), "")
                label = f"#{mid}  {title}" + (f"  ({st})" if st else "")
                self.scope_combo.addItem(label, userData=mid)
                if target_mid is not None and mid == target_mid:
                    selected_idx = self.scope_combo.count() - 1
            self.scope_combo.setCurrentIndex(selected_idx)
            if target_mid is not None and selected_idx > 0:
                self._pending_meeting_id = None
        finally:
            self.scope_combo.blockSignals(False)
        self._on_scope_changed()

    def _render_recent_runs(self, runs: list[dict[str, Any]]) -> None:
        filtered = [
            r for r in runs if str(r.get("task_type") or "") in ("agent_chat", "autonomous_agent", "stream_voice_qa")
        ] or runs[:8]
        self.runs_list.clear()
        self.runs_count_lbl.setText(f"{len(filtered)} 条")
        for r in filtered[:10]:
            task_lbl = AGENT_TASK_LABELS.get(str(r.get("task_type") or ""), str(r.get("task_type") or "Agent"))
            inp = str(r.get("input_summary") or "").strip() or "（无输入摘要）"
            when = format_datetime(r.get("created_at"))
            item = QListWidgetItem(f"[{task_lbl}] {inp[:42]}\n{when}")
            item.setData(Qt.ItemDataRole.UserRole, inp)
            item.setToolTip(f"{task_lbl} · {when}\n指令：{inp}\n输出：{str(r.get('output_summary') or '')[:160]}")
            self.runs_list.addItem(item)

    def _on_recent_run_clicked(self, item: QListWidgetItem) -> None:
        text = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if text and text != "（无输入摘要）":
            self.input_edit.setPlainText(text)
            self.input_edit.setFocus()

    def _on_scope_changed(self) -> None:
        mid = self.current_meeting_id()
        self.open_wb_btn.setEnabled(mid is not None)
        self._sync_bind_wb_btn()
        self._update_presets()
        self._populate_tools_list()

    def _update_presets(self) -> None:
        presets = _MEETING_PRESETS if self.current_meeting_id() is not None else _GLOBAL_PRESETS
        for idx, btn in enumerate(self._preset_buttons):
            label, prompt = presets[idx]
            btn.setText(label)
            btn.setToolTip(prompt)
            btn.setProperty("presetPrompt", prompt)

    def _trigger_preset(self, idx: int) -> None:
        if self._sending:
            return
        presets = _MEETING_PRESETS if self.current_meeting_id() is not None else _GLOBAL_PRESETS
        if 0 <= idx < len(presets):
            self.send_message(presets[idx][1])

    def _open_selected_meeting(self) -> None:
        mid = self.current_meeting_id()
        if mid is not None:
            self.open_meeting_requested.emit(mid)

    def _scroll_to_bottom(self) -> None:
        bar = self.chat_scroll.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _append_user_card(self, message: str, scope_label: str, timestamp: str) -> None:
        wrap = QWidget(self.chat_host)
        wlay = QHBoxLayout(wrap)
        wlay.setContentsMargins(0, 0, 0, 0)
        wlay.addStretch(1)

        card = QFrame(wrap)
        card.setObjectName("ChatUserCard")
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        card.setMaximumWidth(640)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(14, 10, 14, 10)
        clay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(CaptionLabel(f"我 · {scope_label}", card))
        top.addStretch(1)
        top.addWidget(CaptionLabel(timestamp, card))
        clay.addLayout(top)

        body = QLabel(message, card)
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setFont(ui_font(10))
        clay.addWidget(body)

        wlay.addWidget(card)
        insert_pos = max(0, self.chat_feed_layout.count() - 1)
        self.chat_feed_layout.insertWidget(insert_pos, wrap)

    def _set_sending(self, busy: bool, hint: str = "就绪") -> None:
        self._sending = busy
        self.send_btn.setEnabled(not busy and not self._voice_transcribing)
        self.mic_btn.setEnabled((not busy and not self._voice_transcribing) or self._recorder.is_recording)
        self.scope_combo.setEnabled(not busy)
        self.allow_actions_chk.setEnabled(not busy)
        for btn in self._preset_buttons:
            btn.setEnabled(not busy)
        self.progress_bar.setVisible(busy or self._voice_transcribing)
        self.status_hint.setText(hint)

    def _toggle_voice_input(self) -> None:
        if self._sending or self._voice_transcribing:
            self.mic_btn.setChecked(False)
            return
        if self._recorder.is_recording:
            wav = self._recorder.stop_full_recording()
            self.mic_btn.setChecked(False)
            self.mic_btn.setText("语音")
            if not wav:
                toast_warning(self, "未采集到语音", "录音时长过短，请靠近麦克风重试。")
                return
            self._voice_transcribing = True
            self._set_sending(False, "语音识别中…")

            def _ok(res: dict[str, Any]) -> None:
                recognized = str(res.get("text") or "").strip()
                if recognized:
                    cur = self.input_edit.toPlainText().strip()
                    self.input_edit.setPlainText(f"{cur} {recognized}".strip() if cur else recognized)
                    self.input_edit.setFocus()
                    toast_success(self, "语音已识别", "确认文字后按 Enter 即可发送给 AI Agent。")
                else:
                    toast_warning(self, "未识别到清晰语音", str(res.get("message") or "请检查语音设置或重试。"))

            def _done() -> None:
                self._voice_transcribing = False
                self._set_sending(False, "就绪")

            self._workers.run(
                self._client.transcribe_audio_snippet,
                wav,
                "zh",
                on_ok=_ok,
                on_err=lambda e: toast_error(self, "语音识别失败", format_error(e)),
                on_finally=_done,
            )
            return

        if self._settings and not asr_available(self._settings):
            self.mic_btn.setChecked(False)
            toast_warning(self, "尚未配置语音识别引擎", "请前往左下角「模型与设置 → 语音识别」配置豆包或 Whisper ASR，或直接打字交流。")
            return
        if self._recorder.start_full_recording():
            self.mic_btn.setChecked(True)
            self.mic_btn.setText("停止 0s")
            self.status_hint.setText("录音中…")
        else:
            self.mic_btn.setChecked(False)

    def _on_mic_elapsed(self, sec: int) -> None:
        if self._recorder.is_recording:
            self.mic_btn.setText(f"停止 {sec}s")

    def send_current_message(self) -> None:
        text = self.input_edit.toPlainText().strip()
        if not text:
            return
        self.input_edit.clear()
        self.send_message(text)

    def send_message(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned or self._sending:
            return
        self.welcome_box.setVisible(False)
        mid = self.current_meeting_id()
        scope_label = self.scope_combo.currentText() if mid is not None else "全局工作区"
        ts = datetime.now().strftime("%H:%M:%S")

        self._append_user_card(cleaned, scope_label, ts)
        agent_card = _AgentTurnCard(scope_label, ts, self.chat_host)
        agent_card.open_meeting_clicked.connect(self.open_meeting_requested.emit)
        self._agent_cards.append(agent_card)
        self._active_card = agent_card
        insert_pos = max(0, self.chat_feed_layout.count() - 1)
        self.chat_feed_layout.insertWidget(insert_pos, agent_card)
        QTimer.singleShot(20, self._scroll_to_bottom)

        history_snapshot = list(self._history[-10:])
        self._history.append({"role": "user", "content": cleaned})
        self._export_records.append(
            {"role": "user", "content": cleaned, "scope": scope_label, "time": ts, "traces": []}
        )
        self.export_btn.setEnabled(True)
        self._set_sending(True, "Agent 处理中…")

        worker = AgentChatStreamWorker(
            self._client.api_base,
            message=cleaned,
            meeting_id=mid,
            history=history_snapshot,
            max_steps=6,
            allow_actions=self.allow_actions_chk.isChecked(),
        )
        worker.step_progress.connect(self._on_stream_step)
        worker.completed.connect(self._on_stream_completed)
        worker.failed.connect(self._on_stream_failed)
        self._stream_worker = worker
        worker.start()

    def _on_stream_step(self, step_index: int, trace: dict[str, Any]) -> None:
        if self._active_card is not None:
            self._active_card.update_step(step_index, trace)
            QTimer.singleShot(20, self._scroll_to_bottom)

    def _on_stream_completed(self, result: dict[str, Any]) -> None:
        self._stream_worker = None
        if self._active_card is not None:
            self._active_card.set_result(result)
        answer = str(result.get("answer") or "").strip()
        if answer:
            self._history.append({"role": "assistant", "content": answer[:1500]})
        self._export_records.append(
            {
                "role": "assistant",
                "content": answer or "已完成处理。",
                "scope": result.get("resolved_meeting_title") or "全局工作区",
                "time": datetime.now().strftime("%H:%M:%S"),
                "traces": result.get("tool_traces") or [],
            }
        )
        self.export_btn.setEnabled(True)
        if result.get("mutated"):
            self._client.mark_mutated()
            toast_success(self, "Agent 任务执行完成", "会议内容已同步更新，可点击卡片按钮前往工作台查看。")
        self._set_sending(False, "就绪")
        QTimer.singleShot(40, self._scroll_to_bottom)
        self._workers.run(
            lambda: self._client.list_admin_agent_runs(limit=15),
            on_ok=self._render_recent_runs,
        )

    def _on_stream_failed(self, _code: int, message: str) -> None:
        self._stream_worker = None
        if self._active_card is not None:
            self._active_card.set_error(message)
        self._set_sending(False, "异常")
        toast_error(self, "AI Agent 执行失败", message)
        QTimer.singleShot(20, self._scroll_to_bottom)

    def export_conversation(self) -> None:
        if not self._export_records:
            toast_info(self, "暂无可导出的对话记录")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 AI Agent 对话记录", f"MeetingMind_Agent_{stamp}.md", "Markdown 文件 (*.md)"
        )
        if not path:
            return
        lines = ["# MeetingMind AI Agent 对话与执行记录", ""]
        for rec in self._export_records:
            role_lbl = "用户" if rec["role"] == "user" else "AI Agent"
            lines.append(f"## {role_lbl} · {rec.get('scope', '')} ({rec.get('time', '')})")
            traces = rec.get("traces") or []
            if traces:
                lines.append("")
                lines.append("**工具调用轨迹：**")
                for tr in traces:
                    lbl = tr.get("label") or tr.get("tool") or "tool"
                    dur = tr.get("duration_ms")
                    ms_txt = f" ({dur}ms)" if dur is not None else ""
                    lines.append(f"- `{lbl}`{ms_txt}：{tr.get('summary') or ''}")
            lines.append("")
            lines.append(str(rec.get("content") or ""))
            lines.append("")
        Path(path).write_text("\n".join(lines), encoding="utf-8")
        toast_success(self, "对话记录已导出", Path(path).name)

    def clear_conversation(self) -> None:
        if self._sending:
            toast_info(self, "请等待当前回复完成后再清空对话")
            return
        self._history.clear()
        self._export_records.clear()
        self.export_btn.setEnabled(False)
        self._agent_cards.clear()
        self._active_card = None
        # Remove all dynamic message widgets, keeping welcome_box (0) and bottom stretch
        while self.chat_feed_layout.count() > 2:
            item = self.chat_feed_layout.takeAt(1)
            w = item.widget()
            if w is not None and w is not self.welcome_box:
                w.deleteLater()
        self.welcome_box.setVisible(True)
        toast_info(self, "对话历史已清空")

    def reapply_theme(self) -> None:
        t = palette_tokens()
        for card in self._agent_cards:
            card.reapply_theme()
        self.model_tag.style().unpolish(self.model_tag)
        self.model_tag.style().polish(self.model_tag)
        _ = t

    def shutdown(self) -> None:
        self._recorder.stop_full_recording()
        if self._stream_worker is not None and self._stream_worker.isRunning():
            self._stream_worker.cancel()
            self._stream_worker.wait(1500)
        self._workers.wait_all(1000)

"""Native Fluent modeless Voice & SQL Streaming Q&A Assistant Dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QAbstractItemView,
    QScrollArea,
    QSizePolicy,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FlowLayout,
    FluentIcon as FIF,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TogglePushButton,
)

from qt_frontend.api_client import BackendClient, QaStreamWorker
from qt_frontend.audio_helper import WavMicRecorder
from qt_frontend.meeting_flow import asr_available, sample_recording
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    PRIORITY_LABELS,
    RAG_SOURCE_LABELS,
    apply_surface_qss,
    make_hline,
    make_tag,
    palette_tokens,
    render_markdown_html,
    ui_font,
)
from qt_frontend.ui_utils import WorkerPool, confirm_dialog, format_error, toast_error, toast_info, toast_success, toast_warning


class _AssistantAnswerCard(CardWidget):
    """Streaming assistant response card with tool traces, Markdown body, SQL table, and RAG citations."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._raw_markdown = ""
        self._sql_data: dict[str, Any] | None = None
        self._citations: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header & traces row
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        role_lbl = StrongBodyLabel("智能问答助手", self)
        self.state_tag = make_tag("思考与检索中…", "accent")
        hdr.addWidget(role_lbl)
        hdr.addWidget(self.state_tag)
        hdr.addStretch(1)
        root.addLayout(hdr)

        self.traces_container = CaptionLabel("", self)
        self.traces_container.setWordWrap(True)
        self._trace_labels: list[str] = []
        self.traces_container.setVisible(False)
        root.addWidget(self.traces_container)

        # Markdown answer browser
        self.browser = QTextBrowser(self)
        self.browser.setObjectName("MarkdownViewer")
        self.browser.setOpenExternalLinks(True)
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.browser.setMinimumHeight(46)
        root.addWidget(self.browser)

        tools = QHBoxLayout()
        self.sql_toggle = TogglePushButton("查看查询结果", self)
        self.cit_toggle = TogglePushButton("查看参考来源", self)
        tools.addWidget(self.sql_toggle)
        tools.addWidget(self.cit_toggle)
        tools.addStretch(1)
        root.addLayout(tools)
        self.sql_toggle.hide()
        self.cit_toggle.hide()

        # Optional SQL panel
        self.sql_panel = QFrame(self)
        self.sql_panel.setObjectName("SectionPanel")
        sql_lay = QVBoxLayout(self.sql_panel)
        sql_lay.setContentsMargins(10, 8, 10, 8)
        sql_lay.setSpacing(6)
        self.sql_title = StrongBodyLabel("只读 SQL 查询结果", self.sql_panel)
        self.sql_code = CaptionLabel("", self.sql_panel)
        self.sql_code.setFont(ui_font(9, mono=True))
        self.sql_code.setWordWrap(True)
        self.sql_table = TableWidget(self.sql_panel)
        self.sql_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sql_table.verticalHeader().hide()
        self.sql_table.setMinimumHeight(150)
        self.sql_table.setMaximumHeight(200)
        sql_lay.addWidget(self.sql_title)
        sql_lay.addWidget(self.sql_table)
        sql_lay.addWidget(self.sql_code)
        self.sql_panel.setVisible(False)
        root.addWidget(self.sql_panel)

        # Optional RAG citations panel
        self.cit_panel = QFrame(self)
        self.cit_panel.setObjectName("SectionPanel")
        self.cit_layout = QVBoxLayout(self.cit_panel)
        self.cit_layout.setContentsMargins(10, 8, 10, 8)
        self.cit_layout.setSpacing(4)
        self.cit_panel.setVisible(False)
        root.addWidget(self.cit_panel)
        self.sql_toggle.toggled.connect(self.sql_panel.setVisible)
        self.cit_toggle.toggled.connect(self.cit_panel.setVisible)

    @property
    def answer_text(self) -> str:
        return self._raw_markdown

    def add_trace(self, trace: dict[str, Any]) -> None:
        self.traces_container.setVisible(True)
        name = str(trace.get("label") or trace.get("tool") or "工具调用")
        ms = trace.get("duration_ms")
        txt = f"{name} {ms} ms" if ms is not None else name
        if trace.get("status") in ("error", "blocked"):
            txt += "（未完成）"
        self._trace_labels.append(txt)
        self.traces_container.setText("   ·   ".join(self._trace_labels))

    def append_token(self, token: str) -> None:
        self._raw_markdown += token
        self.browser.setHtml(render_markdown_html(self._raw_markdown))
        self._fit_browser_height()

    def set_sql_result(self, data: dict[str, Any]) -> None:
        self._sql_data = data
        sql = str(data.get("sql") or "")
        cols = data.get("columns") or []
        rows = data.get("rows") or []
        if not sql and not rows:
            return
        self.sql_code.setText(sql)
        self.sql_table.clear()
        self.sql_table.setColumnCount(len(cols))
        labels = {"title": "内容", "assignee_name": "负责人", "due_date": "截止日期", "priority": "优先级",
                  "status": "状态", "meeting_title": "会议名称", "item_count": "数量", "id": "编号",
                  "total_tasks": "任务总数", "pending_tasks": "待确认", "completed_tasks": "已完成"}
        self.sql_table.setHorizontalHeaderLabels([labels.get(c, c) for c in cols])
        self.sql_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            vals = row if isinstance(row, list) else [row.get(c, "") for c in cols] if isinstance(row, dict) else [row]
            for c_idx, val in enumerate(vals[: len(cols)]):
                mapping = {"status": ACTION_STATUS_LABELS, "priority": PRIORITY_LABELS}.get(cols[c_idx], {})
                cell = QTableWidgetItem(str(mapping.get(val, val) if val is not None else "—"))
                cell.setToolTip(cell.text())
                self.sql_table.setItem(r_idx, c_idx, cell)
        self.sql_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        for col, key in enumerate(cols):
            self.sql_table.setColumnHidden(col, key == "id" and len(cols) > 1)
            if key in ("title", "meeting_title"):
                self.sql_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        self.sql_table.resizeRowsToContents()
        self.sql_toggle.setText(f"只读 SQL 查询 · {len(rows)} 条")
        self.sql_toggle.show()

    def set_citations(self, citations: list[dict[str, Any]]) -> None:
        if not citations:
            return
        self._citations = citations
        while self.cit_layout.count():
            item = self.cit_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.cit_layout.addWidget(StrongBodyLabel(f"参考来源与依据 ({len(citations)})", self.cit_panel))
        for c in citations:
            row = QHBoxLayout()
            row.setSpacing(6)
            src_type = RAG_SOURCE_LABELS.get(str(c.get("source_type") or ""), str(c.get("source_type") or "引用"))
            title = str(c.get("title") or c.get("source_title") or "知识片段")
            if c.get("timestamp"):
                title = f"{c['timestamp']}  {title}"
            excerpt = str(c.get("snippet") or c.get("excerpt") or c.get("content") or "").replace("\n", " ")[:110]
            row.addWidget(make_tag(src_type, "accent"))
            lbl = CaptionLabel(f"{title}：{excerpt}", self.cit_panel)
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            wrap = QWidget(self.cit_panel)
            wrap.setLayout(row)
            self.cit_layout.addWidget(wrap)
        self.cit_toggle.setText(f"查看参考来源 · {len(citations)} 条")
        self.cit_toggle.show()

    def mark_done(self, ok: bool = True, note: str = "") -> None:
        if ok:
            self.state_tag.setText(note or "回答完成")
        else:
            self.state_tag.setText(note or "已中断")
        if not self._raw_markdown.strip() and note:
            self.browser.setHtml(render_markdown_html(note))
        self._fit_browser_height()

    def _fit_browser_height(self) -> None:
        doc = self.browser.document()
        doc.setTextWidth(max(360, self.browser.viewport().width() - 8))
        h = int(doc.size().height()) + 28
        self.browser.setFixedHeight(max(68, min(400, h)))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "browser") and self._raw_markdown:
            self._fit_browser_height()


class VoiceQADialog(QDialog):
    """Modeless streaming Q&A assistant with Voice-to-Text ask, SQL analysis, and Markdown export."""

    def __init__(
        self,
        client: BackendClient,
        meeting: dict[str, Any],
        parent: QWidget | None = None,
        *,
        settings: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._settings = settings or {}
        self._closed = False
        self._workers = WorkerPool()
        self._qa_worker: QaStreamWorker | None = None
        self._stream_generation = 0
        self._current_card: _AssistantAnswerCard | None = None
        self._history: list[dict[str, str]] = []

        self._recorder = WavMicRecorder(self)
        self._recorder.elapsed_changed.connect(self._on_mic_elapsed)
        self._recorder.error_occurred.connect(lambda msg: toast_warning(self, "麦克风不可用", msg))

        self.setWindowTitle(f"智能会议问答助手 — {meeting.get('title', '')}")
        screen = self.screen().availableGeometry()
        self.resize(min(860, screen.width() - 24), min(680, screen.height() - 48))
        self.setMinimumSize(700, 520)
        apply_surface_qss(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title_box.addWidget(SubtitleLabel("会议问答", self))
        title = str(meeting.get("title") or "")
        sub = CaptionLabel("", self)
        sub.setText(sub.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, 410))
        sub.setToolTip(title)
        title_box.addWidget(sub)
        hdr.addLayout(title_box, 1)

        self.export_btn = PushButton(FIF.DOWNLOAD, "导出对话 MD", self)
        self.export_btn.clicked.connect(self._export_markdown)
        self.clear_btn = PushButton(FIF.DELETE, "清空记录", self)
        self.clear_btn.clicked.connect(self._clear_chat)
        hdr.addWidget(self.export_btn)
        hdr.addWidget(self.clear_btn)
        root.addLayout(hdr)

        # Quick prompt / SQL chips strip (wrapping FlowLayout so chips never clip)
        self.chips_widget = QWidget(self)
        self.chips_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.chips_flow = FlowLayout(self.chips_widget, needAni=False)
        self.chips_flow.setContentsMargins(0, 0, 0, 0)
        self.chips_flow.setHorizontalSpacing(8)
        self.chips_flow.setVerticalSpacing(6)
        self._add_chip("本场有哪些决议和风险？")
        self._add_chip("列出本场未完成待办事项")
        self._add_chip("总结本场会议的核心内容")
        self._add_chip("统计全部会议的待办状态分布")
        root.addWidget(self.chips_widget)
        root.addWidget(make_hline())

        # Chat Scroll Area
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.chat_container = QWidget(self.scroll)
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(2, 6, 8, 6)
        self.chat_layout.setSpacing(10)

        self.empty_hint = QFrame(self.chat_container)
        self.empty_hint.setObjectName("SectionPanel")
        eh_lay = QVBoxLayout(self.empty_hint)
        eh_lay.setContentsMargins(16, 14, 16, 14)
        eh_lay.setSpacing(4)
        eh_lay.addWidget(StrongBodyLabel("选择上面的问题，或直接提问", self.empty_hint))
        eh_sub = CaptionLabel(
            "想查这场会议的待办，请在问题里加上“本场”。点击“语音提问”开始录音，再点一次结束并提问。",
            self.empty_hint,
        )
        eh_sub.setWordWrap(True)
        eh_lay.addWidget(eh_sub)
        self.chat_layout.addWidget(self.empty_hint)
        self.chat_layout.addStretch(1)
        self.scroll.setWidget(self.chat_container)
        root.addWidget(self.scroll, 1)

        # Input Footer
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.mic_btn = TogglePushButton(FIF.MICROPHONE, "语音提问", self)
        self.mic_btn.setToolTip("按一次开始说话，再按一次自动转写并提问")
        self.mic_btn.clicked.connect(self._toggle_voice_ask)
        self.sample_btn = PushButton(FIF.PLAY, "示例语音提问", self)
        self.sample_btn.setToolTip("使用内置示例语音提问并查询本场待办")
        self._question_audio = sample_recording().with_name("demo_question.wav")
        self.sample_btn.setVisible(self._question_audio.is_file() and asr_available(self._settings))
        self.sample_btn.clicked.connect(self._ask_sample)

        self.input_edit = LineEdit(self)
        self.input_edit.setPlaceholderText("输入关于本场会议、知识库或全局数据统计的问题（Enter 发送）…")
        self.input_edit.returnPressed.connect(self._send_current_question)

        self.send_btn = PrimaryPushButton(FIF.SEND, "发送", self)
        self.send_btn.clicked.connect(self._send_current_question)

        self.stop_btn = PushButton(FIF.CLOSE, "停止", self)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._cancel_stream)

        footer.addWidget(self.mic_btn)
        footer.addWidget(self.sample_btn)
        footer.addWidget(self.input_edit, 1)
        footer.addWidget(self.send_btn)
        footer.addWidget(self.stop_btn)
        root.addLayout(footer)

    def _add_chip(self, text: str) -> None:
        label = text[:18] + ("…" if len(text) > 18 else "")
        btn = PushButton(label, self.chips_widget)
        btn.setToolTip(text)
        btn.setFixedHeight(28)
        btn.clicked.connect(lambda _=False, q=text: self.ask_question(q))
        self.chips_flow.addWidget(btn)

    def _show_answer(self) -> None:
        if self._current_card:
            top = self._current_card.y()
            self.scroll.verticalScrollBar().setValue(max(0, top - 70))

    def _send_current_question(self) -> None:
        q = self.input_edit.text().strip()
        if q:
            self.input_edit.clear()
            self.ask_question(q)

    def ask_question(self, question: str) -> None:
        if self._qa_worker is not None and self._qa_worker.isRunning():
            toast_info(self, "正在生成回答", "请等待当前回答完成或先点击停止。")
            return
        question = question.strip()
        if not question:
            return
        self.empty_hint.setVisible(False)

        # User bubble card
        t = palette_tokens()
        user_card = QFrame(self.chat_container)
        user_card.setObjectName("QuestionBubble")
        user_card.setStyleSheet(
            f"#QuestionBubble {{background-color: {t['accent_bg']}; border: 1px solid {t['accent_border']}; border-radius: 8px;}}"
        )
        u_lay = QVBoxLayout(user_card)
        u_lay.setContentsMargins(12, 8, 12, 8)
        u_lay.setSpacing(2)
        u_hdr = CaptionLabel("我", user_card)
        u_body = BodyLabel(question, user_card)
        u_body.setWordWrap(True)
        u_lay.addWidget(u_hdr)
        u_lay.addWidget(u_body)

        # Insert before trailing stretch
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, user_card)

        card = _AssistantAnswerCard(self.chat_container)
        self._current_card = card
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, card)
        def reveal_panel(toggle, opened):
            def reveal():
                if toggle.isVisible() and toggle.isChecked():
                    top = toggle.mapTo(self.chat_container, toggle.rect().topLeft()).y()
                    self.scroll.verticalScrollBar().setValue(max(0, top - 10))
            if opened:
                QTimer.singleShot(50, reveal)
        for toggle in (card.sql_toggle, card.cit_toggle):
            toggle.toggled.connect(lambda opened, target=toggle: reveal_panel(target, opened))
        QTimer.singleShot(30, self._show_answer)

        self._set_streaming(True)
        mid = int(self._meeting["id"])
        worker = QaStreamWorker(self._client.api_base, mid, question, list(self._history[-8:]))
        self._stream_generation += 1
        generation = self._stream_generation
        self._qa_worker = worker

        def active() -> bool:
            return (
                not self._closed
                and generation == self._stream_generation
                and self._qa_worker is worker
            )

        # Generation + worker identity prevent a cancelled/old stream from updating
        # a later question or a newly opened dialog.
        worker.trace_received.connect(lambda data: card.add_trace(data) if active() else None)
        worker.token_received.connect(lambda tok: card.append_token(tok) if active() else None)
        worker.sql_received.connect(lambda data: card.set_sql_result(data) if active() else None)
        worker.citations_received.connect(lambda data: card.set_citations(data) if active() else None)
        worker.completed.connect(lambda data: self._on_stream_done(question, card, data) if active() else None)
        worker.failed.connect(lambda err: self._on_stream_failed(card, err) if active() else None)
        worker.start()

    def _set_streaming(self, active: bool) -> None:
        self.mic_btn.setEnabled(not active)
        self.sample_btn.setEnabled(not active)
        self.clear_btn.setEnabled(not active)
        self.chips_widget.setEnabled(not active)
        self.send_btn.setEnabled(not active)
        self.input_edit.setEnabled(not active)
        self.stop_btn.setVisible(active)

    def _cancel_stream(self) -> None:
        if self._qa_worker and self._qa_worker.isRunning():
            self._qa_worker.cancel()

    def _on_stream_done(self, question: str, card: _AssistantAnswerCard, data: dict[str, Any]) -> None:
        cancelled = data.get("status") == "cancelled"
        self._client.mark_mutated()
        card.mark_done(ok=not cancelled, note="已手动停止" if cancelled else "回答完成")
        if card.answer_text.strip():
            self._history.append({"role": "user", "content": question})
            self._history.append({"role": "assistant", "content": card.answer_text.strip()})
        self._set_streaming(False)
        QTimer.singleShot(30, self._show_answer)

    def _on_stream_failed(self, card: _AssistantAnswerCard, err: str) -> None:
        card.mark_done(ok=False, note=f"问答失败：{err}")
        toast_error(self, "问答请求失败", err)
        self._set_streaming(False)

    def _confirm_voice(self) -> bool:
        target = str(self._settings.get("asr_target") or "")
        if target.startswith(("openai_whisper|", "doubao_asr|")):
            return confirm_dialog(self, "使用云端识别？", f"提问录音将发送到 {target.partition('|')[2]} 识别。", yes_text="继续")
        if self._settings and not asr_available(self._settings):
            toast_warning(self, "语音未配置，请用文字提问")
            return False
        return True

    def _ask_sample(self) -> None:
        if self._confirm_voice():
            try:
                self._recognize_question(self._question_audio.read_bytes(), "zh")
            except OSError as exc:
                toast_warning(self, "无法读取示例语音", str(exc))

    def _recognize_question(self, wav: bytes, language: str) -> None:
        self._set_streaming(True)
        self.stop_btn.hide()
        self.mic_btn.setText("识别中…")
        self.input_edit.setPlaceholderText("正在识别语音，再根据识别结果回答…")

        def done(res):
            if self._closed:
                return
            self._set_streaming(False)
            question = str(res.get("text") or "").strip()
            if question:
                self.ask_question(question)
            else:
                toast_warning(self, "未识别到内容", str(res.get("message") or "请检查语音设置或重试。"))

        def failed(error):
            self._set_streaming(False)
            if not self._closed:
                toast_error(self, "语音转写失败", format_error(error))

        def finish():
            self.mic_btn.setText("语音提问")
            self.input_edit.setPlaceholderText("输入问题，按回车发送")

        self._workers.run(self._client.transcribe_audio_snippet, wav, language,
                          on_ok=done, on_err=failed, on_finally=finish)

    def _toggle_voice_ask(self) -> None:
        if self._recorder.is_recording:
            wav = self._recorder.stop_full_recording()
            self.mic_btn.setChecked(False)
            self.mic_btn.setText("语音提问")
            self._set_streaming(False)
            if not wav:
                toast_warning(self, "未采集到语音", "录音时长过短，请重试。")
                return
            self._recognize_question(wav, str(self._meeting.get("language") or "zh"))
            return

        if self._confirm_voice() and self._recorder.start_full_recording():
            self._set_streaming(True)
            self.stop_btn.hide()
            self.mic_btn.setEnabled(True)
            self.mic_btn.setChecked(True)
            self.mic_btn.setText("停止 0s")
        else:
            self.mic_btn.setChecked(False)

    def _on_mic_elapsed(self, sec: int) -> None:
        if self._recorder.is_recording:
            self.mic_btn.setText(f"停止 {sec}s")

    def _clear_chat(self) -> None:
        self._cancel_stream()
        self._current_card = None
        self._history.clear()
        for idx in range(self.chat_layout.count() - 2, -1, -1):
            item = self.chat_layout.itemAt(idx)
            w = item.widget() if item else None
            if w is not None and w is not self.empty_hint:
                self.chat_layout.takeAt(idx)
                w.deleteLater()
        self.empty_hint.setVisible(True)

    def _export_markdown(self) -> None:
        if not self._history:
            toast_info(self, "暂无可导出内容", "请先进行对话问答。")
            return
        default_name = f"会议问答记录_{self._meeting.get('id', '')}.md"
        path, _ = QFileDialog.getSaveFileName(self, "导出问答记录", default_name, "Markdown (*.md)")
        if not path:
            return
        lines = [f"# 智能会议问答记录 — {self._meeting.get('title', '')}\n"]
        for msg in self._history:
            role = "提问" if msg["role"] == "user" else "助手回答"
            lines.append(f"## {role}\n\n{msg['content']}\n")
        Path(path).write_text("\n".join(lines), encoding="utf-8")
        toast_success(self, "导出成功", f"已保存至 {Path(path).name}")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._closed = True
        self._stream_generation += 1
        self._recorder.stop_full_recording()
        if self._qa_worker and self._qa_worker.isRunning():
            self._qa_worker.cancel()
            self._qa_worker.wait(1500)
        self._workers.wait_all(1000)
        super().closeEvent(event)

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
    QLabel,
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
from qt_frontend.theme import (
    RAG_SOURCE_LABELS,
    apply_surface_qss,
    make_hline,
    make_tag,
    palette_tokens,
    render_markdown_html,
    ui_font,
)
from qt_frontend.ui_utils import WorkerPool, format_error, toast_error, toast_info, toast_success, toast_warning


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

        self.traces_row = QHBoxLayout()
        self.traces_row.setSpacing(6)
        self.traces_container = QWidget(self)
        self.traces_container.setLayout(self.traces_row)
        self.traces_container.setVisible(False)
        root.addWidget(self.traces_container)

        # Markdown answer browser
        self.browser = QTextBrowser(self)
        self.browser.setObjectName("MarkdownViewer")
        self.browser.setOpenExternalLinks(True)
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.browser.setMinimumHeight(46)
        root.addWidget(self.browser)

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
        self.sql_table.setMinimumHeight(110)
        self.sql_table.setMaximumHeight(200)
        sql_lay.addWidget(self.sql_title)
        sql_lay.addWidget(self.sql_code)
        sql_lay.addWidget(self.sql_table)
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

    @property
    def answer_text(self) -> str:
        return self._raw_markdown

    def add_trace(self, trace: dict[str, Any]) -> None:
        self.traces_container.setVisible(True)
        name = str(trace.get("tool") or trace.get("step") or "工具调用")
        ms = trace.get("elapsed_ms")
        txt = f"{name} ({ms}ms)" if ms is not None else name
        tone = "danger" if trace.get("status") == "error" else "neutral"
        self.traces_row.addWidget(make_tag(txt, tone))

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
        self.sql_table.setHorizontalHeaderLabels([str(c) for c in cols])
        self.sql_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            vals = row if isinstance(row, list) else [row.get(c, "") for c in cols] if isinstance(row, dict) else [row]
            for c_idx, val in enumerate(vals[: len(cols)]):
                self.sql_table.setItem(r_idx, c_idx, QTableWidgetItem(str(val if val is not None else "")))
        self.sql_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.sql_panel.setVisible(True)

    def set_citations(self, citations: list[dict[str, Any]]) -> None:
        if not citations:
            return
        self._citations = citations
        while self.cit_layout.count():
            item = self.cit_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.cit_layout.addWidget(StrongBodyLabel(f"参考来源与依据 ({len(citations)})", self.cit_panel))
        for c in citations[:6]:
            row = QHBoxLayout()
            row.setSpacing(6)
            src_type = RAG_SOURCE_LABELS.get(str(c.get("source_type") or ""), str(c.get("source_type") or "引用"))
            title = str(c.get("title") or c.get("source_title") or "知识片段")
            excerpt = str(c.get("excerpt") or c.get("content") or "").replace("\n", " ")[:110]
            row.addWidget(make_tag(src_type, "accent"))
            lbl = CaptionLabel(f"{title}：{excerpt}", self.cit_panel)
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            wrap = QWidget(self.cit_panel)
            wrap.setLayout(row)
            self.cit_layout.addWidget(wrap)
        self.cit_panel.setVisible(True)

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
        self.browser.setFixedHeight(max(52, min(460, h)))


class VoiceQADialog(QDialog):
    """Modeless streaming Q&A assistant with Voice-to-Text ask, SQL analysis, and Markdown export."""

    def __init__(
        self,
        client: BackendClient,
        meeting: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._workers = WorkerPool()
        self._qa_worker: QaStreamWorker | None = None
        self._current_card: _AssistantAnswerCard | None = None
        self._history: list[dict[str, str]] = []

        self._recorder = WavMicRecorder(self)
        self._recorder.elapsed_changed.connect(self._on_mic_elapsed)
        self._recorder.error_occurred.connect(lambda msg: toast_warning(self, "麦克风不可用", msg))

        self.setWindowTitle(f"智能会议问答助手 — {meeting.get('title', '')}")
        self.resize(860, 680)
        self.setMinimumSize(700, 520)
        apply_surface_qss(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        title_box.addWidget(SubtitleLabel("智能会议问答与 SQL 数据分析助手", self))
        sub = CaptionLabel(f"当前会议：{meeting.get('title', '')} · 支持 RAG 知识检索、多轮上下文与只读 SQL 查询", self)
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
        self._add_chip("总结本场会议核心决议与风险")
        self._add_chip("列出当前所有未完成待办事项")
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
        eh_lay.addWidget(StrongBodyLabel("随时向当前会议与全库数据提问", self.empty_hint))
        eh_sub = CaptionLabel(
            "点击上方快捷问题、直接输入文字，或点击左下角“语音提问”说出问题；系统将自动融合本场转写、知识库 RAG 与只读 SQL 分析引擎流式作答。",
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

        self.input_edit = LineEdit(self)
        self.input_edit.setPlaceholderText("输入关于本场会议、知识库或全局数据统计的问题（Enter 发送）…")
        self.input_edit.returnPressed.connect(self._send_current_question)

        self.send_btn = PrimaryPushButton(FIF.SEND, "发送", self)
        self.send_btn.clicked.connect(self._send_current_question)

        self.stop_btn = PushButton(FIF.CLOSE, "停止", self)
        self.stop_btn.setVisible(False)
        self.stop_btn.clicked.connect(self._cancel_stream)

        footer.addWidget(self.mic_btn)
        footer.addWidget(self.input_edit, 1)
        footer.addWidget(self.send_btn)
        footer.addWidget(self.stop_btn)
        root.addLayout(footer)

        self._load_sql_examples()

    def _add_chip(self, text: str) -> None:
        label = text[:18] + ("…" if len(text) > 18 else "")
        btn = PushButton(label, self.chips_widget)
        btn.setToolTip(text)
        btn.setFixedHeight(28)
        btn.clicked.connect(lambda _=False, q=text: self.ask_question(q))
        self.chips_flow.addWidget(btn)

    def _load_sql_examples(self) -> None:
        def _on_ok(examples: list[dict[str, Any]]) -> None:
            for ex in examples[:3]:
                q = str(ex.get("question") or ex.get("title") or "").strip()
                if q:
                    self._add_chip(q)
            self.chips_widget.updateGeometry()

        self._workers.run(self._client.get_sql_examples, on_ok=_on_ok)

    def _scroll_to_bottom(self) -> None:
        QTimer.singleShot(
            20,
            lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()),
        )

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
        user_card.setStyleSheet(
            f"background-color: {t['accent_bg']}; border: 1px solid {t['accent_border']}; border-radius: 8px;"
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
        self._scroll_to_bottom()

        self._set_streaming(True)
        mid = int(self._meeting["id"])
        worker = QaStreamWorker(self._client.api_base, mid, question, list(self._history[-8:]))
        self._qa_worker = worker
        worker.trace_received.connect(card.add_trace)
        worker.token_received.connect(lambda tok: (card.append_token(tok), self._scroll_to_bottom()))
        worker.sql_received.connect(lambda res: (card.set_sql_result(res), self._scroll_to_bottom()))
        worker.citations_received.connect(lambda cits: (card.set_citations(cits), self._scroll_to_bottom()))
        worker.completed.connect(lambda data: self._on_stream_done(question, card, data))
        worker.failed.connect(lambda err: self._on_stream_failed(card, err))
        worker.start()

    def _set_streaming(self, active: bool) -> None:
        self.send_btn.setEnabled(not active)
        self.input_edit.setEnabled(not active)
        self.stop_btn.setVisible(active)

    def _cancel_stream(self) -> None:
        if self._qa_worker and self._qa_worker.isRunning():
            self._qa_worker.cancel()

    def _on_stream_done(self, question: str, card: _AssistantAnswerCard, data: dict[str, Any]) -> None:
        cancelled = data.get("status") == "cancelled"
        card.mark_done(ok=not cancelled, note="已手动停止" if cancelled else "回答完成")
        if card.answer_text.strip():
            self._history.append({"role": "user", "content": question})
            self._history.append({"role": "assistant", "content": card.answer_text.strip()})
        self._set_streaming(False)
        self._scroll_to_bottom()

    def _on_stream_failed(self, card: _AssistantAnswerCard, err: str) -> None:
        card.mark_done(ok=False, note=f"问答失败：{err}")
        toast_error(self, "问答请求失败", err)
        self._set_streaming(False)

    def _toggle_voice_ask(self) -> None:
        if self._recorder.is_recording:
            wav = self._recorder.stop_full_recording()
            self.mic_btn.setChecked(False)
            self.mic_btn.setText("语音提问")
            if not wav:
                toast_warning(self, "未采集到语音", "录音时长过短，请重试。")
                return
            self.mic_btn.setEnabled(False)
            self.mic_btn.setText("识别中…")
            lang = str(self._meeting.get("language") or "zh")

            def _ok(res: dict[str, Any]) -> None:
                text = str(res.get("text") or "").strip()
                if text:
                    self.input_edit.setText(text)
                    self._send_current_question()
                else:
                    toast_warning(self, "未识别到内容", str(res.get("message") or "请检查 ASR 配置或重试。"))

            def _err(exc: Any) -> None:
                toast_error(self, "语音转写失败", format_error(exc))

            def _fin() -> None:
                self.mic_btn.setEnabled(True)
                self.mic_btn.setText("语音提问")

            self._workers.run(self._client.transcribe_audio_snippet, wav, lang, on_ok=_ok, on_err=_err, on_finally=_fin)
            return

        if self._recorder.start_full_recording():
            self.mic_btn.setChecked(True)
            self.mic_btn.setText("停止 0s")
        else:
            self.mic_btn.setChecked(False)

    def _on_mic_elapsed(self, sec: int) -> None:
        if self._recorder.is_recording:
            self.mic_btn.setText(f"停止 {sec}s")

    def _clear_chat(self) -> None:
        self._cancel_stream()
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
        self._recorder.stop_full_recording()
        if self._qa_worker and self._qa_worker.isRunning():
            self._qa_worker.cancel()
            self._qa_worker.wait(1500)
        self._workers.wait_all(1000)
        super().closeEvent(event)

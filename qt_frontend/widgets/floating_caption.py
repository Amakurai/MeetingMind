"""Native Windows Always-on-Top Translucent Floating Simultaneous Interpretation Subtitle Window."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from qt_frontend.api_client import BackendClient, TaskWorker, TranscriptWsWorker
from qt_frontend.audio_helper import WavMicRecorder
from qt_frontend.theme import LANG_LABELS, format_seconds


class FloatingCaptionWindow(QWidget):
    """Frameless, translucent, always-on-top desktop subtitle bar floating over Zoom/Teams/PPT."""

    segment_captured = pyqtSignal(dict)

    def __init__(
        self,
        client: BackendClient,
        meeting: dict[str, Any],
        initial_segments: list[dict[str, Any]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._font_size = 14
        self._drag_pos: QPoint | None = None
        self._pinned = True
        self._workers: list[TaskWorker] = []

        self._ws_worker: TranscriptWsWorker | None = None
        self._mic_recorder = WavMicRecorder(self)
        self._mic_recorder.chunk_ready.connect(self._on_mic_chunk)
        self._mic_recorder.error_occurred.connect(self._on_mic_error)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(680, 192)
        self.resize(860, 224)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 13, 18, 16)
        root.setSpacing(10)

        # Top control strip
        top = QHBoxLayout()
        top.setSpacing(8)

        self.dot_label = QLabel("●")
        self.dot_label.setStyleSheet("color: #10B981; font-size: 11px;")

        src_l = LANG_LABELS.get(meeting.get("language", "zh"), meeting.get("language", "zh"))
        tgt_l = LANG_LABELS.get(meeting.get("target_language", "en"), meeting.get("target_language", "en"))
        self.title_label = QLabel(f"同传悬浮字幕 · {meeting.get('title', '')[:28]}  [{src_l} → {tgt_l}]")
        self.title_label.setStyleSheet("color: #D4D4D8; font-size: 11px; font-weight: 600;")

        self.status_label = QLabel("实时连接中")
        self.status_label.setStyleSheet("color: #A1A1AA; font-size: 11px;")

        btn_qss = (
            "QPushButton { background: rgba(255,255,255,18); color: #F4F4F5; border: 1px solid rgba(255,255,255,28); "
            "border-radius: 5px; padding: 3px 9px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(255,255,255,34); }"
        )

        compact_btn_qss = (
            "QPushButton { background: rgba(255,255,255,18); color: #F4F4F5; border: 1px solid rgba(255,255,255,28); "
            "border-radius: 5px; padding: 3px 6px; font-size: 11px; }"
            "QPushButton:hover { background: rgba(255,255,255,34); }"
        )

        self.mic_btn = QPushButton("麦克风实时同传")
        self.mic_btn.setStyleSheet(btn_qss)
        self.mic_btn.clicked.connect(self.toggle_live_mic)

        self.font_down_btn = QPushButton("A-")
        self.font_down_btn.setFixedWidth(38)
        self.font_down_btn.setStyleSheet(compact_btn_qss)
        self.font_down_btn.clicked.connect(lambda: self._adjust_font(-2))

        self.font_up_btn = QPushButton("A+")
        self.font_up_btn.setFixedWidth(38)
        self.font_up_btn.setStyleSheet(compact_btn_qss)
        self.font_up_btn.clicked.connect(lambda: self._adjust_font(2))

        self.close_btn = QPushButton("关闭")
        self.close_btn.setStyleSheet(btn_qss)
        self.close_btn.clicked.connect(self.close)

        top.addWidget(self.dot_label)
        top.addWidget(self.title_label)
        top.addStretch(1)
        top.addWidget(self.status_label)
        top.addWidget(self.mic_btn)
        top.addWidget(self.font_down_btn)
        top.addWidget(self.font_up_btn)
        top.addWidget(self.close_btn)
        root.addLayout(top)

        # Speaker & timestamp meta
        self.meta_label = QLabel("等待现场语音或转写推流…（按住窗口空白处可自由拖拽至 PPT 或会议软件上方）")
        self.meta_label.setStyleSheet("color: #2DD4BF; font-size: 11px; font-weight: 600;")
        root.addWidget(self.meta_label)

        # Primary source caption
        self.source_label = QLabel("")
        self.source_label.setWordWrap(True)
        self.source_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.source_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        root.addWidget(self.source_label)

        # Secondary translated caption
        self.target_label = QLabel("")
        self.target_label.setWordWrap(True)
        self.target_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.target_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        root.addWidget(self.target_label)
        root.addStretch(1)

        self._apply_caption_fonts()
        if initial_segments:
            self.update_caption(initial_segments[-1])

        self._start_ws()

    def _apply_caption_fonts(self) -> None:
        self.source_label.setFont(QFont("Microsoft YaHei UI", self._font_size, QFont.Weight.DemiBold))
        self.source_label.setStyleSheet("color: #FAFAFA; background: transparent; padding-top: 2px;")
        self.target_label.setFont(QFont("Microsoft YaHei UI", max(11, self._font_size - 2)))
        self.target_label.setStyleSheet("color: #99F6E4; background: transparent; padding-top: 2px;")
        self._fit_height()

    def _fit_height(self) -> None:
        inner_w = max(420, self.width() - 36)
        src_h = (
            self.source_label.heightForWidth(inner_w)
            if self.source_label.hasHeightForWidth()
            else self.source_label.sizeHint().height()
        )
        tgt_h = (
            self.target_label.heightForWidth(inner_w)
            if self.target_label.hasHeightForWidth()
            else self.target_label.sizeHint().height()
        )
        src_h = max(24, int(src_h))
        tgt_h = max(24, int(tgt_h))
        self.source_label.setMinimumHeight(src_h)
        self.target_label.setMinimumHeight(tgt_h)
        needed = 13 + 28 + 10 + 20 + 10 + src_h + 10 + tgt_h + 20
        target_h = max(192, min(420, needed))
        if abs(self.height() - target_h) > 4:
            self.resize(self.width(), target_h)

    def _adjust_font(self, delta: int) -> None:
        self._font_size = max(11, min(28, self._font_size + delta))
        self._apply_caption_fonts()

    def update_caption(self, seg: dict[str, Any]) -> None:
        speaker = seg.get("speaker_name") or "发言人"
        ts = format_seconds(seg.get("start_time"))
        src = (seg.get("cleaned_text") or seg.get("text") or "").strip()
        tgt = (seg.get("translated_text") or "").strip()
        self.meta_label.setText(f"[{ts}]  {speaker}")
        self.source_label.setText(src)
        self.target_label.setText(tgt or "（等待双语译文或实时翻译）")
        self._fit_height()

    def _start_ws(self) -> None:
        ws_url = self._client.get_transcript_ws_url(int(self._meeting["id"]))
        self._ws_worker = TranscriptWsWorker(ws_url)
        self._ws_worker.segment_received.connect(self._on_ws_segment)
        self._ws_worker.connection_changed.connect(self._on_ws_status)
        self._ws_worker.start()

    def _on_ws_status(self, ok: bool) -> None:
        self.dot_label.setStyleSheet(f"color: {'#10B981' if ok else '#F59E0B'}; font-size: 11px;")
        self.status_label.setText("实时流已同步" if ok else "正在重连…")

    def _on_ws_segment(self, seg: dict[str, Any], _replace: bool) -> None:
        self.update_caption(seg)

    def toggle_live_mic(self) -> None:
        if self._mic_recorder.is_recording:
            self._mic_recorder.stop_chunk_stream()
            self.mic_btn.setText("麦克风实时同传")
            self.mic_btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,18); color: #F4F4F5; "
                "border: 1px solid rgba(255,255,255,28); border-radius: 5px; padding: 3px 9px; font-size: 11px; }"
            )
            self.status_label.setText("已停止收音")
            return
        if self._mic_recorder.start_chunk_stream(chunk_sec=4.0):
            self.mic_btn.setText("停止同传收音")
            self.mic_btn.setStyleSheet(
                "QPushButton { background: #BE123C; color: #FFFFFF; border: 1px solid #FB7185; "
                "border-radius: 5px; padding: 3px 9px; font-size: 11px; font-weight: 600; }"
            )
            self.status_label.setText("收音中（每 4 秒识别）")

    def _on_mic_chunk(self, wav_bytes: bytes, offset_sec: float) -> None:
        mid = int(self._meeting["id"])
        lang = self._meeting.get("language") or "zh"
        worker = TaskWorker(
            self._client.upload_live_audio_chunk,
            mid,
            wav_bytes,
            speaker_name="现场发言",
            language=lang,
            auto_translate=True,
            offset_sec=offset_sec,
        )
        worker.finished_ok.connect(self._on_chunk_uploaded)
        worker.failed.connect(lambda err: self.status_label.setText(f"分片异常：{err}"))
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def _on_chunk_uploaded(self, res: dict[str, Any]) -> None:
        segs = res.get("segments") or []
        if segs:
            self.update_caption(segs[-1])
            for seg in segs:
                self.segment_captured.emit(seg)
        elif res.get("status") in ("audio_only", "unavailable"):
            if self._mic_recorder.is_recording:
                self.toggle_live_mic()
            self.status_label.setText(res.get("message") or "未配置可用 ASR 引擎")

    def _on_mic_error(self, msg: str) -> None:
        self.status_label.setText(msg[:48])

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(2, 2, -2, -2)
        painter.setBrush(QColor(20, 22, 26, 232))
        painter.setPen(QPen(QColor(255, 255, 255, 36), 1))
        painter.drawRoundedRect(rect, 10, 10)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        self._drag_pos = None

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._mic_recorder.stop_chunk_stream()
        if self._ws_worker is not None:
            self._ws_worker.stop()
            self._ws_worker.wait(1500)
            self._ws_worker = None
        for w in list(self._workers):
            w.wait(1500)
        super().closeEvent(event)

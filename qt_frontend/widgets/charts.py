"""Antialiased QPainter data visualization widgets styled for Windows 11 Fluent Design."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget
from qfluentwidgets import isDarkTheme

from qt_frontend.theme import CHART_PALETTE_DARK, CHART_PALETTE_LIGHT, palette_tokens, speaker_accent_color


class DonutChartWidget(QWidget):
    """Crisp antialiased ring chart with right-hand legend and balanced spacing (no dead whitespace)."""

    def __init__(self, unit_label: str = "场会议", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._unit_label = unit_label
        self._items: list[tuple[str, int, str]] = []
        self.setMinimumHeight(148)
        self.setMinimumWidth(260)

    def set_data(self, items: list[tuple[str, int]], colors: list[str] | None = None) -> None:
        pal = colors or (CHART_PALETTE_DARK if isDarkTheme() else CHART_PALETTE_LIGHT)
        self._items = [
            (label, int(count), pal[i % len(pal)]) for i, (label, count) in enumerate(items)
        ]
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = palette_tokens()

        w, h = self.width(), self.height()
        ring_d = min(h - 16, 104)
        ring_x = 10
        ring_y = (h - ring_d) // 2
        stroke = 13
        rect = QRectF(ring_x + stroke / 2, ring_y + stroke / 2, ring_d - stroke, ring_d - stroke)

        total = sum(c for _, c, _ in self._items)
        track_color = QColor("#333336" if isDarkTheme() else "#ECECEF")

        painter.setPen(QPen(track_color, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawEllipse(rect)

        if total > 0:
            start_angle = 90 * 16
            for _label, count, hex_color in self._items:
                if count <= 0:
                    continue
                span = int(round((count / total) * 360 * 16))
                pen = QPen(QColor(hex_color), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                painter.drawArc(rect, start_angle, -span)
                start_angle -= span

        # Center total metric
        center_rect = QRectF(ring_x, ring_y, ring_d, ring_d)
        painter.setPen(QColor(t["text"]))
        f_num = QFont("Cascadia Code", 16, QFont.Weight.DemiBold)
        painter.setFont(f_num)
        painter.drawText(
            QRectF(center_rect.left(), center_rect.top() + ring_d * 0.25, ring_d, 28),
            Qt.AlignmentFlag.AlignCenter,
            str(total),
        )
        painter.setPen(QColor(t["text_muted"]))
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        painter.drawText(
            QRectF(center_rect.left(), center_rect.top() + ring_d * 0.56, ring_d, 20),
            Qt.AlignmentFlag.AlignCenter,
            self._unit_label,
        )

        # Right-hand tabular legend
        lx = ring_x + ring_d + 14
        lw = max(110, w - lx - 8)
        val_w = 58
        label_w = max(56, lw - 14 - val_w - 6)
        row_h = 26
        total_legend_h = max(1, len(self._items)) * row_h
        ly = max(8, (h - total_legend_h) // 2)

        for idx, (label, count, hex_color) in enumerate(self._items):
            y = ly + idx * row_h
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(hex_color))
            painter.drawRoundedRect(QRectF(lx, y + 7, 8, 8), 2, 2)

            painter.setPen(QColor(t["text"]))
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            elided = painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, int(label_w))
            painter.drawText(
                QRectF(lx + 15, y, label_w, row_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided,
            )

            pct = int(round((count / total) * 100)) if total > 0 else 0
            painter.setPen(QColor(t["text_secondary"]))
            painter.setFont(QFont("Cascadia Code", 9))
            painter.drawText(
                QRectF(lx + lw - val_w, y, val_w, row_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                f"{count} ({pct}%)",
            )


class HorizontalBarsWidget(QWidget):
    """Editorial horizontal bar breakdown adapting seamlessly to Win11 Light & Dark themes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[str, str, float, str]] = []
        self.setMinimumHeight(140)

    def set_rows(self, rows: list[tuple[str, str, float, str]]) -> None:
        """Each row: (label, value_text, ratio_0_to_1, hex_color)."""
        self._rows = rows
        self.setMinimumHeight(max(110, len(rows) * 32 + 8))
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = palette_tokens()
        w = self.width()

        if not self._rows:
            painter.setPen(QColor(t["text_muted"]))
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无统计数据")
            return

        track = QColor("#333336" if isDarkTheme() else "#F0F0F2")
        y = 4
        for label, val_text, ratio, color_hex in self._rows:
            painter.setPen(QColor(t["text"]))
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            painter.drawText(
                QRectF(2, y, max(40, w - 95), 18),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                painter.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, max(40, w - 95)),
            )
            painter.setPen(QColor(t["text_secondary"]))
            painter.setFont(QFont("Cascadia Code", 9))
            painter.drawText(
                QRectF(w - 92, y, 90, 18),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                val_text,
            )

            bar_y = y + 20
            bar_w = max(20, w - 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track)
            painter.drawRoundedRect(QRectF(2, bar_y, bar_w, 6), 3, 3)

            fill_w = max(4.0, bar_w * max(0.0, min(1.0, ratio))) if ratio > 0 else 0.0
            if fill_w > 0:
                painter.setBrush(QColor(color_hex))
                painter.drawRoundedRect(QRectF(2, bar_y, fill_w, 6), 3, 3)
            y += 32


class SpeakerDistributionBar(QWidget):
    """Compact stacked speaking-time proportion bar for the transcript workspace."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._speakers: list[dict[str, Any]] = []
        self.setFixedHeight(28)

    def set_speakers(self, speakers: list[dict[str, Any]]) -> None:
        self._speakers = speakers or []
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = palette_tokens()
        w, h = self.width(), self.height()

        if not self._speakers:
            painter.setPen(QColor(t["text_muted"]))
            painter.setFont(QFont("Microsoft YaHei UI", 9))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, "暂无发言人统计")
            return

        bar_rect = QRectF(0, 2, w, 8)
        path = QPainterPath()
        path.addRoundedRect(bar_rect, 4, 4)
        painter.setClipPath(path)

        x = 0.0
        for sp in self._speakers:
            ratio = max(0.02, float(sp.get("duration_ratio") or 0.0))
            seg_w = w * ratio
            painter.fillRect(QRectF(x, 2, seg_w, 8), speaker_accent_color(str(sp.get("speaker_name") or "")))
            x += seg_w

        painter.setClipping(False)
        lx = 0
        painter.setFont(QFont("Microsoft YaHei UI", 8))
        for sp in self._speakers[:6]:
            name = str(sp.get("speaker_name") or "未知")
            pct = int(round(float(sp.get("duration_ratio") or 0.0) * 100))
            col = speaker_accent_color(name)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawEllipse(QRectF(lx, 17, 6, 6))
            txt = f"{name} {pct}%"
            painter.setPen(QColor(t["text_secondary"]))
            painter.drawText(lx + 9, 24, txt)
            lx += max(68, len(txt) * 8 + 18)
            if lx > w - 40:
                break

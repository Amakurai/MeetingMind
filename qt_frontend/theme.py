"""Windows 11 Fluent Design theme tokens, semantic tags, and Markdown/HTML rendering helpers."""

from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import datetime
from typing import Any

from markdown_it import MarkdownIt
from PyQt6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QIcon
from PyQt6.QtWidgets import QFrame, QLabel, QWidget
from qfluentwidgets import SubtitleLabel, Theme, TitleLabel, isDarkTheme, setTheme, setThemeColor

# Signature anti-AI-purple accent: Deep Slate Teal (#0F766E)
ACCENT_HEX = "#0F766E"
ACCENT_LIGHT_HEX = "#14B8A6"

_MD = MarkdownIt("commonmark", {"breaks": True, "html": False}).enable("table").enable("strikethrough")

SCENE_LABELS: dict[str, str] = {
    "meeting": "项目会议",
    "classroom": "课程培训",
    "interview": "客户访谈",
}

MEETING_STATUS_LABELS: dict[str, str] = {
    "scheduled": "待开始",
    "in_progress": "进行中",
    "completed": "已完成",
    "archived": "已归档",
}

MINUTES_STATUS_LABELS: dict[str, str] = {
    "draft": "草稿",
    "reviewed": "已审校",
    "published": "已发布",
}

ACTION_STATUS_LABELS: dict[str, str] = {
    "pending_confirm": "待确认",
    "confirmed": "已确认",
    "in_progress": "进行中",
    "completed": "已完成",
    "cancelled": "已取消",
}

PRIORITY_LABELS: dict[str, str] = {
    "urgent": "紧急",
    "high": "高",
    "medium": "中",
    "low": "低",
}

LANG_LABELS: dict[str, str] = {
    "zh": "中文 (ZH)",
    "en": "English (EN)",
    "ja": "日本語 (JA)",
    "bilingual": "中英双语",
}

RAG_SOURCE_LABELS: dict[str, str] = {
    "project_doc": "项目资料",
    "historical_minutes": "历史纪要",
    "glossary": "专业术语",
    "participant": "参会人信息",
    "template": "会议模板",
    "transcript": "会议转写",
    "reference": "参考资料",
}

AGENT_TASK_LABELS: dict[str, str] = {
    "generate_minutes": "生成纪要",
    "meeting_sql_agent": "会议数据查询",
    "correct_terminology": "修正术语",
    "retrieve_knowledge": "检索知识库",
    "extract_action_items": "提取待办",
    "translate_and_polish": "翻译与润色",
    "generate_email_draft": "生成邮件草稿",
    "minutes_pipeline": "纪要生成流水线",
    "stream_voice_qa": "流式语音问答",
    "voice_qa": "语音/文本会议问答",
    "sql_agent": "只读 SQL 数据分析",
    "translate": "双语同传与润色",
    "email_draft": "跟进邮件草稿",
    "organize_transcript": "转写口语整理",
    "terminology_check": "专业术语纠偏",
    "autonomous_agent": "多工具自主编排 Agent",
    "agent_chat": "AI Agent 对话协同",
    "list_workspace_meetings": "会议列表检索",
    "send_email": "SMTP 邮件发送",
    "grounding_check": "纪要事实核验",
    "admin_audit": "后台管理操作审计",
}

# Restrained Win11 editorial palette for charts (Graphite, Slate Teal, Warm Amber, Slate Blue)
CHART_PALETTE_LIGHT = ["#0F766E", "#2563EB", "#D97706", "#475569", "#0891B2"]
CHART_PALETTE_DARK = ["#2DD4BF", "#60A5FA", "#FBBF24", "#94A3B8", "#22D3EE"]


_ICON_CACHE: dict[tuple[Any, bool, int], QIcon] = {}


def cached_fluent_icon(icon: Any, size: int = 15) -> QIcon:
    """Cache HiDPI rasterized Fluent icons per (icon, theme, size) to avoid SVG re-parsing on paint."""
    dark = isDarkTheme()
    key = (icon, dark, size)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    theme = Theme.DARK if dark else Theme.LIGHT
    qicon = icon.icon(theme) if hasattr(icon, "icon") else QIcon(icon)
    pm = qicon.pixmap(size * 2, size * 2)
    if not pm.isNull():
        pm.setDevicePixelRatio(2.0)
        res = QIcon(pm)
    else:
        res = qicon
    _ICON_CACHE[key] = res
    return res


def init_fluent_theme(dark: bool = False) -> None:
    """Apply MeetingMind's Windows 11 Slate-Teal Fluent theme."""
    setThemeColor(ACCENT_HEX)
    setTheme(Theme.DARK if dark else Theme.LIGHT)


def ui_font(size: int = 10, bold: bool = False, mono: bool = False) -> QFont:
    family = "Cascadia Code" if mono else "Microsoft YaHei UI"
    font = QFont(family, size)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def palette_tokens() -> dict[str, str]:
    """Return crisp, high-contrast opaque surface/text/border tokens for Light & Dark Win11 modes."""
    if isDarkTheme():
        return {
            "window_bg": "#18191C",
            "bg": "#1E2025",
            "surface": "#25272D",
            "surface_alt": "#2B2E36",
            "header_bg": "#23262D",
            "row_hover": "#2D313A",
            "row_selected": "rgba(20, 184, 166, 0.16)",
            "border": "#333741",
            "border_subtle": "#2C303A",
            "text": "#F3F4F6",
            "text_secondary": "#A1A7B3",
            "text_muted": "#7A8291",
            "accent": "#2DD4BF",
            "accent_bg": "rgba(20, 184, 166, 0.14)",
            "accent_border": "rgba(45, 212, 191, 0.36)",
            "ok": "#34D399",
            "ok_bg": "rgba(16, 185, 129, 0.15)",
            "ok_border": "rgba(52, 211, 153, 0.34)",
            "warn": "#FBBF24",
            "warn_bg": "rgba(245, 158, 11, 0.16)",
            "warn_border": "rgba(251, 191, 36, 0.36)",
            "danger": "#FB7185",
            "danger_bg": "rgba(244, 63, 94, 0.16)",
            "danger_border": "rgba(251, 113, 133, 0.36)",
            "code_bg": "#181A1F",
        }
    return {
        "window_bg": "#F1F3F6",
        "bg": "#F8FAFC",
        "surface": "#FFFFFF",
        "surface_alt": "#F9FAFB",
        "header_bg": "#F8FAFC",
        "row_hover": "#F0FDFA",
        "row_selected": "#CCFBF1",
        "border": "#E2E8F0",
        "border_subtle": "#EEF2F6",
        "text": "#0F172A",
        "text_secondary": "#475569",
        "text_muted": "#64748B",
        "accent": "#0F766E",
        "accent_bg": "#F0FDFA",
        "accent_border": "#99F6E4",
        "ok": "#15803D",
        "ok_bg": "#F0FDF4",
        "ok_border": "#BBF7D0",
        "warn": "#B45309",
        "warn_bg": "#FFFBEB",
        "warn_border": "#FDE68A",
        "danger": "#BE123C",
        "danger_bg": "#FFF1F2",
        "danger_border": "#FECDD3",
        "code_bg": "#F1F5F9",
    }


def apply_stacked_surface(stacked: QWidget) -> None:
    """Style the central FluentWindow StackedWidget with a crisp opaque Win11 canvas."""
    t = palette_tokens()
    stacked.setStyleSheet(
        f"""
        StackedWidget {{
            background-color: {t["bg"]};
            border-top: 1px solid {t["border"]};
            border-left: 1px solid {t["border"]};
            border-right: none;
            border-bottom: none;
            border-top-left-radius: 10px;
        }}
        """
    )


def _common_widget_qss(t: dict[str, str]) -> str:
    """Shared Light/Dark QSS for raw QLabels, scroll areas, QDateTimeEdit, QListWidget, and viewers."""
    return f"""
        .QLabel {{
            color: {t["text"]};
            background: transparent;
        }}
        QScrollArea {{
            background-color: transparent;
            border: none;
        }}
        QScrollArea > QWidget > QWidget {{
            background-color: transparent;
        }}
        QDateTimeEdit {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 6px;
            padding: 4px 10px;
            selection-background-color: {t["accent"]};
            selection-color: #FFFFFF;
        }}
        QDateTimeEdit:hover {{
            border-color: {t["accent"]};
        }}
        QDateTimeEdit:focus {{
            border: 1px solid {t["accent"]};
        }}
        QDateTimeEdit::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 24px;
            border: none;
        }}
        QListWidget {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 4px;
            outline: none;
        }}
        QListWidget::item {{
            color: {t["text"]};
            padding: 7px 10px;
            border-radius: 6px;
        }}
        QListWidget::item:hover {{
            background-color: {t["row_hover"]};
        }}
        QListWidget::item:selected {{
            background-color: {t["row_selected"]};
            color: {t["text"]};
        }}
        QFrame#SubtleBanner {{
            background-color: {t["accent_bg"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 8px;
        }}
        QFrame#WarnBanner {{
            background-color: {t["warn_bg"]};
            border: 1px solid {t["warn_border"]};
            border-radius: 8px;
        }}
        QTextBrowser#MarkdownViewer {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 12px;
            selection-background-color: {t["accent"]};
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 8px;
            margin: 2px 1px 2px 1px;
        }}
        QScrollBar::handle:vertical {{
            background: {t["border"]};
            border-radius: 4px;
            min-height: 28px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {t["text_muted"]};
        }}
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {{
            background: transparent;
            height: 0px;
            border: none;
        }}
        QScrollBar:horizontal {{
            background: transparent;
            height: 8px;
            margin: 1px 2px 1px 2px;
        }}
        QScrollBar::handle:horizontal {{
            background: {t["border"]};
            border-radius: 4px;
            min-width: 28px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {t["text_muted"]};
        }}
        QScrollBar::add-line:horizontal,
        QScrollBar::sub-line:horizontal,
        QScrollBar::add-page:horizontal,
        QScrollBar::sub-page:horizontal {{
            background: transparent;
            width: 0px;
            border: none;
        }}
        QLabel#SemanticTag {{
            border-radius: 6px;
            padding: 1px 9px;
            font-size: 11px;
            font-weight: 600;
            background-color: {t["code_bg"]};
            color: {t["text_secondary"]};
            border: 1px solid {t["border"]};
        }}
        QLabel#SemanticTag[tagTone="neutral"] {{
            background-color: {t["code_bg"]};
            color: {t["text_secondary"]};
            border: 1px solid {t["border"]};
        }}
        QLabel#SemanticTag[tagTone="accent"] {{
            background-color: {t["accent_bg"]};
            color: {t["accent"]};
            border: 1px solid {t["accent_border"]};
        }}
        QLabel#SemanticTag[tagTone="success"] {{
            background-color: {t["ok_bg"]};
            color: {t["ok"]};
            border: 1px solid {t["ok_border"]};
        }}
        QLabel#SemanticTag[tagTone="warning"] {{
            background-color: {t["warn_bg"]};
            color: {t["warn"]};
            border: 1px solid {t["warn_border"]};
        }}
        QLabel#SemanticTag[tagTone="danger"] {{
            background-color: {t["danger_bg"]};
            color: {t["danger"]};
            border: 1px solid {t["danger_border"]};
        }}
        QPushButton#CellActionBtn {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 5px;
            padding: 2px 10px;
            font-size: 12px;
        }}
        QPushButton#CellActionBtn:hover {{
            background-color: {t["accent_bg"]};
            border-color: {t["accent_border"]};
        }}
        QPushButton#CellActionBtn:pressed {{
            background-color: {t["row_selected"]};
        }}
        QPushButton#CellActionBtn:disabled {{
            color: {t["text_muted"]};
            background-color: {t["surface_alt"]};
        }}
        QToolButton#CellIconBtn {{
            background: transparent;
            border: none;
            border-radius: 6px;
            padding: 4px;
        }}
        QToolButton#CellIconBtn:hover {{
            background-color: {t["row_hover"]};
        }}
        QToolButton#CellIconBtn:pressed {{
            background-color: {t["row_selected"]};
        }}
        QCheckBox#CellCheckBox {{
            spacing: 0px;
            background: transparent;
        }}
        QCheckBox#CellCheckBox::indicator {{
            width: 16px;
            height: 16px;
            border-radius: 4px;
            border: 1px solid {t["text_muted"]};
            background-color: {t["surface"]};
        }}
        QCheckBox#CellCheckBox::indicator:hover {{
            border-color: {t["accent"]};
        }}
        QCheckBox#CellCheckBox::indicator:checked {{
            background-color: {t["accent"]};
            border-color: {t["accent"]};
        }}
        QComboBox#CellCombo {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 5px;
            padding: 2px 8px;
            min-height: 24px;
        }}
        QComboBox#CellCombo:hover {{
            border-color: {t["accent"]};
        }}
        QComboBox#CellCombo::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 20px;
            border: none;
        }}
        QComboBox#CellCombo QAbstractItemView {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            selection-background-color: {t["row_selected"]};
            selection-color: {t["text"]};
            outline: none;
        }}
    """


class _FluentModalDragFitController(QObject):
    """Keep FluentWindow title bar uncovered/draggable, allow mask & card dragging, and prevent bottom clipping."""

    def __init__(self, dlg: QWidget) -> None:
        super().__init__(dlg)
        self._dlg = dlg
        self._host: QWidget | None = dlg.window() if dlg.window() is not dlg else None
        self._syncing = False
        self._drag_handles: set[QWidget] = set()
        self._card_press_global: QPoint | None = None
        self._card_start_pos = QPoint()
        self._card_dragging = False
        self._card_offset: QPoint | None = None
        self._win_press_global: QPoint | None = None
        self._win_start_pos = QPoint()
        self._win_dragging = False

        if self._host is not None:
            # Replace MaskDialogBase's raw host-resize filter so y=title_bar_height is preserved.
            self._host.removeEventFilter(dlg)
            self._host.installEventFilter(self)

        dlg.installEventFilter(self)
        mask = getattr(dlg, "windowMask", None)
        if isinstance(mask, QWidget):
            mask.installEventFilter(self)
        card = getattr(dlg, "widget", None)
        if isinstance(card, QWidget):
            card.installEventFilter(self)
            self._register_drag_handles()

        self._sync_geometry()

    def _register_drag_handles(self) -> None:
        dlg = self._dlg
        card = getattr(dlg, "widget", None)
        candidates: list[QWidget] = []
        title_lbl = getattr(dlg, "titleLabel", None)
        if isinstance(title_lbl, QWidget):
            candidates.append(title_lbl)
        if isinstance(card, QWidget):
            for child in card.findChildren((SubtitleLabel, TitleLabel)):
                if isinstance(child, QWidget):
                    candidates.append(child)
        for handle in candidates:
            if handle not in self._drag_handles:
                self._drag_handles.add(handle)
                handle.setCursor(Qt.CursorShape.OpenHandCursor)
                handle.installEventFilter(self)

    def _title_bar_offset(self) -> int:
        host = self._host
        if host is None:
            return 0
        tb = getattr(host, "titleBar", None)
        if isinstance(tb, QWidget) and not tb.isHidden():
            h = tb.height() or tb.sizeHint().height()
            if h > 0:
                return int(h)
        return 0

    def _centered_card_pos(self) -> QPoint:
        dlg = self._dlg
        card = getattr(dlg, "widget", None)
        if not isinstance(card, QWidget):
            return QPoint()
        cx = max(0, (dlg.width() - card.width()) // 2)
        cy = max(0, (dlg.height() - card.height()) // 2)
        return QPoint(cx, cy)

    def _reapply_card_offset(self) -> None:
        if self._card_offset is None:
            return
        try:
            dlg = self._dlg
            card = getattr(dlg, "widget", None)
            if not isinstance(card, QWidget):
                return
            target = self._centered_card_pos() + self._card_offset
            max_x = max(0, dlg.width() - card.width())
            max_y = max(0, dlg.height() - card.height())
            clamped = QPoint(max(0, min(target.x(), max_x)), max(0, min(target.y(), max_y)))
            card.move(clamped)
        except RuntimeError:
            pass

    def _sync_geometry(self) -> None:
        if self._syncing:
            return
        try:
            dlg = self._dlg
            host = self._host
            if host is None:
                return
            self._syncing = True
            self._register_drag_handles()
            top = self._title_bar_offset()
            avail_w = max(200, host.width())
            avail_h = max(180, host.height() - top)
            if dlg.geometry().x() != 0 or dlg.geometry().y() != top or dlg.width() != avail_w or dlg.height() != avail_h:
                dlg.setGeometry(0, top, avail_w, avail_h)
            mask = getattr(dlg, "windowMask", None)
            if isinstance(mask, QWidget):
                mask.resize(avail_w, avail_h)
            card = getattr(dlg, "widget", None)
            if isinstance(card, QWidget):
                card.setMaximumWidth(max(320, avail_w - 20))
                card.setMaximumHeight(max(220, avail_h - 20))
            hook = getattr(dlg, "_on_host_viewport_changed", None)
            if callable(hook):
                hook(avail_w, avail_h)
            if self._card_offset is not None:
                QTimer.singleShot(0, self._reapply_card_offset)
        except RuntimeError:
            pass
        finally:
            self._syncing = False

    def _try_start_native_window_move(self, host: QWidget, global_pos: QPoint, spontaneous: bool) -> bool:
        if not spontaneous or not host.isVisible():
            return False
        if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
            return False
        try:
            wh = host.windowHandle()
            if wh is not None and wh.startSystemMove():
                return True
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                from qframelesswindow.utils import startSystemMove

                startSystemMove(host, global_pos)
                return True
            except Exception:
                pass
        return False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # type: ignore[override]
        dlg = self._dlg
        host = self._host
        card = getattr(dlg, "widget", None)
        mask = getattr(dlg, "windowMask", None)
        etype = event.type()

        if obj is host and etype == QEvent.Type.Resize:
            self._sync_geometry()
            return False

        if obj is dlg:
            if etype == QEvent.Type.Show:
                self._sync_geometry()
                QTimer.singleShot(0, self._sync_geometry)
            elif etype == QEvent.Type.LayoutRequest and self._card_offset is not None:
                QTimer.singleShot(0, self._reapply_card_offset)
            return False

        # 1. Drag main OS window via translucent backdrop when mask-click-to-close is disabled.
        if obj is mask and host is not None:
            closable = bool(getattr(dlg, "isClosableOnMaskClicked", lambda: False)())
            if not closable:
                if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                    self._win_press_global = event.globalPosition().toPoint()
                    self._win_start_pos = host.pos()
                    self._win_dragging = False
                    return True
                if (
                    etype == QEvent.Type.MouseMove
                    and self._win_press_global is not None
                    and bool(event.buttons() & Qt.MouseButton.LeftButton)
                ):
                    gpos = event.globalPosition().toPoint()
                    delta = gpos - self._win_press_global
                    if not self._win_dragging and delta.manhattanLength() < 4:
                        return True
                    if not self._win_dragging and self._try_start_native_window_move(host, gpos, event.spontaneous()):
                        self._win_press_global = None
                        self._win_dragging = False
                        return True
                    self._win_dragging = True
                    host.move(self._win_start_pos + delta)
                    return True
                if etype == QEvent.Type.MouseButtonRelease and self._win_press_global is not None:
                    self._win_press_global = None
                    self._win_dragging = False
                    return True
            return False

        # 2. Drag the dialog card by its title header or non-interactive frame surface.
        is_handle = isinstance(obj, QWidget) and obj in self._drag_handles
        if isinstance(card, QWidget) and (is_handle or obj is card):
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if is_handle or not card.childrenRegion().contains(event.position().toPoint()):
                    self._card_press_global = event.globalPosition().toPoint()
                    self._card_start_pos = card.pos()
                    self._card_dragging = True
                    if isinstance(obj, QWidget):
                        obj.setCursor(Qt.CursorShape.ClosedHandCursor)
                    return True
            elif etype == QEvent.Type.MouseMove and self._card_dragging and self._card_press_global is not None:
                delta = event.globalPosition().toPoint() - self._card_press_global
                target = self._card_start_pos + delta
                max_x = max(0, dlg.width() - card.width())
                max_y = max(0, dlg.height() - card.height())
                clamped = QPoint(max(0, min(target.x(), max_x)), max(0, min(target.y(), max_y)))
                card.move(clamped)
                self._card_offset = clamped - self._centered_card_pos()
                return True
            elif etype == QEvent.Type.MouseButtonRelease and self._card_dragging:
                self._card_dragging = False
                self._card_press_global = None
                if isinstance(obj, QWidget):
                    if is_handle:
                        obj.setCursor(Qt.CursorShape.OpenHandCursor)
                    else:
                        obj.unsetCursor()
                return True

        return False


def enable_fluent_dialog_drag_and_fit(dlg: QWidget | None) -> None:
    """Attach titlebar-preserving drag & responsive fit behavior to a MaskDialogBase / MessageBoxBase dialog."""
    if dlg is None or not (hasattr(dlg, "windowMask") and hasattr(dlg, "widget")):
        return
    existing = getattr(dlg, "_drag_fit_ctrl", None)
    if isinstance(existing, _FluentModalDragFitController):
        existing._sync_geometry()
        return
    ctrl = _FluentModalDragFitController(dlg)
    setattr(dlg, "_drag_fit_ctrl", ctrl)


def apply_dialog_qss(dialog_body: QWidget) -> None:
    """Apply Light/Dark form-label and input QSS inside MessageBoxBase center widgets without clobbering chrome."""
    t = palette_tokens()
    dialog_body.setStyleSheet(_common_widget_qss(t))
    parent_dlg = dialog_body.parentWidget()
    if parent_dlg is not None and hasattr(parent_dlg, "windowMask") and hasattr(parent_dlg, "widget"):
        enable_fluent_dialog_drag_and_fit(parent_dlg)


def apply_surface_qss(root: QWidget) -> None:
    """Apply crisp, opaque Win11 Fluent styling ONLY to sub-pages & dialogs (never clobber FluentWindow)."""
    t = palette_tokens()
    root.setStyleSheet(
        f"""
        QWidget#meetingsInterface,
        QWidget#workbenchInterface,
        QWidget#agentInterface,
        QWidget#knowledgeInterface,
        QWidget#insightsInterface,
        QWidget#adminInterface,
        QWidget#settingsInterface {{
            background-color: {t["bg"]};
            color: {t["text"]};
        }}
        QDialog {{
            background-color: {t["bg"]};
            color: {t["text"]};
        }}
        {_common_widget_qss(t)}
        QSplitter::handle {{
            background-color: {t["border_subtle"]};
        }}
        QSplitter::handle:horizontal {{
            width: 1px;
        }}
        QFrame#MetricLedger {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
        }}
        QFrame#StartExample {{
            background-color: {t["accent_bg"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 10px;
        }}
        QFrame#LedgerDivider {{
            background-color: {t["border_subtle"]};
        }}
        QFrame#SectionPanel {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
        }}
        QFrame#SettingsStatusCell {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
        }}
        QFrame#SettingsStatusCell:hover {{
            background-color: {t["accent_bg"]};
            border: 1px solid {t["accent_border"]};
        }}
        QFrame#ChatUserCard {{
            background-color: {t["accent_bg"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 12px;
        }}
        QFrame#ChatAgentCard {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 12px;
        }}
        QFrame#AgentTraceBox {{
            background-color: {t["surface_alt"]};
            border: 1px solid {t["border_subtle"]};
            border-radius: 8px;
        }}
        QTextBrowser#ChatMarkdownBody {{
            background-color: transparent;
            color: {t["text"]};
            border: none;
            padding: 0px;
            selection-background-color: {t["accent"]};
        }}
        QPushButton#AgentPromptChip {{
            background-color: {t["surface_alt"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 6px 11px;
            font-size: 12px;
            text-align: left;
        }}
        QPushButton#AgentPromptChip:hover {{
            background-color: {t["accent_bg"]};
            border-color: {t["accent_border"]};
            color: {t["accent"]};
        }}
        QFrame#FlowStepperCard {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
        }}
        QPushButton#FlowStepBtn {{
            background-color: {t["surface_alt"]};
            color: {t["text_secondary"]};
            border: 1px solid {t["border"]};
            border-radius: 7px;
            padding: 4px 10px;
            font-size: 12px;
            font-weight: 500;
        }}
        QPushButton#FlowStepBtn:hover {{
            background-color: {t["row_hover"]};
            border-color: {t["accent_border"]};
            color: {t["text"]};
        }}
        QPushButton#FlowStepBtn[stepState="done"] {{
            background-color: {t["ok_bg"]};
            color: {t["ok"]};
            border: 1px solid {t["ok_border"]};
            font-weight: 600;
        }}
        QPushButton#FlowStepBtn[stepState="current"] {{
            background-color: {t["accent_bg"]};
            color: {t["accent"]};
            border: 1px solid {t["accent"]};
            font-weight: 600;
        }}
        QPushButton#FlowStepBtn[stepState="warn"] {{
            background-color: {t["warn_bg"]};
            color: {t["warn"]};
            border: 1px solid {t["warn_border"]};
            font-weight: 600;
        }}
        QLabel#FlowStepArrow {{
            color: {t["text_muted"]};
            font-size: 12px;
            background: transparent;
        }}
        QWidget#TableCellWrap {{
            background-color: transparent;
            border: none;
        }}
        QLabel#KpiValue {{
            color: {t["text"]};
            font-size: 24px;
            font-weight: 700;
            background: transparent;
        }}
        QLabel#KpiTitle {{
            color: {t["text_secondary"]};
            font-size: 12px;
            font-weight: 500;
            background: transparent;
        }}
        QLabel#KpiSub {{
            color: {t["text_muted"]};
            font-size: 11px;
            background: transparent;
        }}
        QLabel#MutedHint {{
            color: {t["text_muted"]};
            font-size: 12px;
            background: transparent;
        }}
        QTableView {{
            background-color: {t["surface"]};
            alternate-background-color: {t["surface_alt"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
            gridline-color: {t["border_subtle"]};
            selection-background-color: {t["row_selected"]};
            selection-color: {t["text"]};
            outline: none;
        }}
        QTableView::item {{
            color: {t["text"]};
            padding-left: 12px;
            padding-right: 12px;
            border-bottom: 1px solid {t["border_subtle"]};
        }}
        QTableView::item:hover {{
            background-color: {t["row_hover"]};
        }}
        QTableView::item:selected {{
            background-color: {t["row_selected"]};
            color: {t["text"]};
        }}
        QHeaderView {{
            background-color: {t["header_bg"]};
            border: none;
            border-top-left-radius: 10px;
            border-top-right-radius: 10px;
        }}
        QHeaderView::section {{
            background-color: {t["header_bg"]};
            color: {t["text_secondary"]};
            font-size: 12px;
            font-weight: 600;
            padding: 8px 12px;
            border: none;
            border-bottom: 1px solid {t["border"]};
        }}
        """
    )


def make_tag(text: str, tone: str = "neutral") -> QLabel:
    """Create a crisp Win11 semantic badge styled via shared QSS (no per-badge inline stylesheet)."""
    safe_tone = tone if tone in ("neutral", "accent", "success", "warning", "danger") else "neutral"
    lbl = QLabel(text)
    lbl.setObjectName("SemanticTag")
    lbl.setProperty("tagTone", safe_tone)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setFixedHeight(24)
    return lbl


def make_hline() -> QFrame:
    line = QFrame()
    line.setObjectName("LedgerDivider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def make_vline() -> QFrame:
    line = QFrame()
    line.setObjectName("LedgerDivider")
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFixedWidth(1)
    return line


def render_markdown_html(md_text: str) -> str:
    """Render Markdown safely to styled HTML suitable for QTextBrowser in Light/Dark mode."""
    t = palette_tokens()
    body = _MD.render(md_text or "")
    # QTextDocument applies its own heading scale on top of the stylesheet.
    # An explicit span also keeps the same proportions on high-DPI screens.
    def heading(match: re.Match) -> str:
        size = {"1": 19, "2": 16, "3": 14}[match[1]]
        return (f'<p style="margin:10px 0 4px 0;"><span style="font-size:{size}px;'
                f'font-weight:600;">{match[2]}</span></p>')

    body = re.sub(r"<h([123])>(.*?)</h\1>", heading, body, flags=re.S)
    return f"""
    <html>
    <head>
      <style>
        body {{
          font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
          font-size: 14px;
          line-height: 135%;
          color: {t["text"]};
          margin: 0;
        }}
        p {{ margin: 6px 0; }}
        ul, ol {{ margin: 6px 0 8px 18px; padding: 0; }}
        li {{ margin: 3px 0; }}
        blockquote {{
          margin: 8px 0;
          padding: 6px 10px;
          border-left: 3px solid {t["accent"]};
          background-color: {t["accent_bg"]};
          color: {t["text_secondary"]};
        }}
        code {{
          font-family: "Cascadia Code", "Consolas", monospace;
          font-size: 12px;
          background-color: {t["code_bg"]};
          color: {t["accent"]};
          padding: 1px 4px;
        }}
        pre {{
          font-family: "Cascadia Code", "Consolas", monospace;
          font-size: 12px;
          background-color: {t["code_bg"]};
          border: 1px solid {t["border"]};
          padding: 8px 10px;
        }}
        table {{ border-collapse: collapse; width: 100%; margin: 8px 0; }}
        th, td {{ border: 1px solid {t["border"]}; padding: 5px 8px; text-align: left; font-size: 12px; }}
        th {{ background-color: {t["surface_alt"]}; font-weight: 600; }}
        a {{ color: {t["accent"]}; }}
      </style>
    </head>
    <body>{body}</body>
    </html>
    """


def format_seconds(sec: float | int | None) -> str:
    if sec is None:
        return "00:00"
    total = max(0, int(round(float(sec))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_datetime(iso: str | None) -> str:
    if not iso:
        return "—"
    raw = str(iso).strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return raw
    try:
        normalized = raw.replace(" ", "T")
        if normalized.endswith("Z"):
            dt = datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone()
        elif "+" in normalized[10:] or "-" in normalized[10:]:
            dt = datetime.fromisoformat(normalized).astimezone()
        else:
            dt = datetime.fromisoformat(normalized + "+00:00").astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw[:16]


def safe_json_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            val = json.loads(s)
            return val if isinstance(val, list) else []
        except Exception:
            return []
    return []


def format_diff_html(unified_diff: str) -> str:
    t = palette_tokens()
    if not unified_diff.strip():
        return f'<p style="color:{t["text_muted"]};">两个版本正文内容完全一致。</p>'
    rows: list[str] = []
    for line in unified_diff.splitlines():
        esc = html.escape(line)
        if line.startswith("+++") or line.startswith("---"):
            rows.append(f'<div style="color:{t["text_muted"]};font-weight:600;">{esc}</div>')
        elif line.startswith("@@"):
            rows.append(f'<div style="color:{t["accent"]};background:{t["accent_bg"]};padding:1px 4px;">{esc}</div>')
        elif line.startswith("+"):
            rows.append(f'<div style="color:{t["ok"]};background:{t["ok_bg"]};padding:1px 4px;">{esc}</div>')
        elif line.startswith("-"):
            rows.append(f'<div style="color:{t["danger"]};background:{t["danger_bg"]};padding:1px 4px;">{esc}</div>')
        else:
            rows.append(f'<div style="color:{t["text_secondary"]};padding:1px 4px;">{esc}</div>')
    return (
        '<div style="font-family:Cascadia Code,Consolas,monospace;font-size:12px;line-height:1.5;white-space:pre-wrap;">'
        + "".join(rows)
        + "</div>"
    )


def speaker_accent_color(name: str) -> QColor:
    palette = CHART_PALETTE_DARK if isDarkTheme() else CHART_PALETTE_LIGHT
    h = 0
    for ch in name or "发言人":
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return QColor(palette[h % len(palette)])

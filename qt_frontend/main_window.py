"""MeetingMind Native Windows 11 Fluent Main Window & Application Bootstrapper."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    isDarkTheme,
    toggleTheme,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.dialogs.command_palette import CommandPaletteDialog
from qt_frontend.theme import apply_surface_qss, init_fluent_theme
from qt_frontend.ui_utils import confirm_dialog, toast_info
from qt_frontend.views.admin_view import AdminInterface
from qt_frontend.views.knowledge_view import KnowledgeInterface
from qt_frontend.views.meetings_view import MeetingsInterface
from qt_frontend.views.workbench_view import WorkbenchInterface


def _resolve_app_icon() -> QIcon:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "app_icon.ico")
        candidates.append(Path(meipass) / "assets" / "app_icon.png")
    repo_root = Path(__file__).resolve().parent.parent
    candidates.append(repo_root / "assets" / "app_icon.ico")
    candidates.append(repo_root / "assets" / "app_icon.png")
    for path in candidates:
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon()


class MeetingMindMainWindow(FluentWindow):
    """Windows 11 Native Fluent Desktop Workspace backed by FastAPI + SQLite."""

    def __init__(self, backend_url: str, *, dark: bool = False, auto_load: bool = True) -> None:
        init_fluent_theme(dark=dark)
        super().__init__()
        self._backend_url = backend_url.rstrip("/")
        self.client = BackendClient(self._backend_url)

        self.setWindowTitle("MeetingMind — 智能会议纪要与同传工作台")
        icon = _resolve_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.resize(1380, 860)
        self.setMinimumSize(1120, 720)

        # Safely disable Mica when running in offscreen headless tests
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            try:
                self.setMicaEffectEnabled(False)
            except Exception:
                pass

        # Create the 4 native Fluent sub-interfaces (each has a unique objectName)
        self.meetings_view = MeetingsInterface(self.client, self)
        self.workbench_view = WorkbenchInterface(self.client, self)
        self.knowledge_view = KnowledgeInterface(self.client, self)
        self.admin_view = AdminInterface(self.client, self)

        # Register navigation items
        self.addSubInterface(self.meetings_view, FIF.HOME, "会议大厅")
        self.addSubInterface(self.workbench_view, FIF.DOCUMENT, "会议工作台")
        self.addSubInterface(self.knowledge_view, FIF.LIBRARY, "知识库中心")
        self.addSubInterface(self.admin_view, FIF.PIE_SINGLE, "后台管理与分析")

        # Bottom utility items (Command Palette + Theme Toggle)
        self.navigationInterface.addItem(
            routeKey="globalSearch",
            icon=FIF.SEARCH,
            text="快捷搜索 (Ctrl+K)",
            onClick=self.open_command_palette,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
        self.navigationInterface.addItem(
            routeKey="themeToggle",
            icon=FIF.CONSTRACT,
            text="切换浅色 / 深色",
            onClick=self.toggle_app_theme,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )

        # Wire cross-view signals
        self.meetings_view.meeting_selected.connect(self.open_meeting)
        self.workbench_view.back_requested.connect(self._go_to_meetings)
        self.knowledge_view.open_meeting_requested.connect(self.open_meeting)
        self.admin_view.open_meeting_requested.connect(self.open_meeting)

        # Refresh view data when user switches tabs
        self.stackedWidget.currentChanged.connect(self._on_page_changed)

        # Global keyboard shortcuts
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.open_command_palette)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._shortcut_new_meeting)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.switchTo(self.meetings_view))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.switchTo(self.workbench_view))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.switchTo(self.knowledge_view))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.switchTo(self.admin_view))

        apply_surface_qss(self)
        self.switchTo(self.meetings_view)
        if auto_load:
            self.meetings_view.refresh_data()

    def _on_page_changed(self, _idx: int) -> None:
        cur = self.stackedWidget.currentWidget()
        if cur is self.meetings_view:
            self.meetings_view.refresh_data()
        elif cur is self.knowledge_view:
            self.knowledge_view.refresh_data()
        elif cur is self.admin_view:
            self.admin_view.refresh_data()

    def _go_to_meetings(self) -> None:
        self.switchTo(self.meetings_view)
        self.meetings_view.refresh_data()

    def open_meeting(self, meeting_id: int) -> None:
        self.switchTo(self.workbench_view)
        self.workbench_view.load_meeting(int(meeting_id))

    def _shortcut_new_meeting(self) -> None:
        self.switchTo(self.meetings_view)
        self.meetings_view.open_create_dialog()

    def toggle_app_theme(self) -> None:
        toggleTheme()
        apply_surface_qss(self)
        self.admin_view.repaint_charts()
        mode = "深色模式" if isDarkTheme() else "浅色模式"
        toast_info(self, f"已切换为 Windows 11 {mode}")

    def open_command_palette(self) -> None:
        dlg = CommandPaletteDialog(self.client, self)
        if not dlg.exec() or not dlg.selected_entry:
            return
        entry = dlg.selected_entry
        kind = entry.get("kind")
        if kind == "page":
            target = entry.get("target")
            page_map = {
                "meetings": self.meetings_view,
                "workbench": self.workbench_view,
                "knowledge": self.knowledge_view,
                "admin": self.admin_view,
            }
            if target in page_map:
                self.switchTo(page_map[target])
        elif kind == "command":
            if entry.get("target") == "new_meeting":
                self._shortcut_new_meeting()
            elif entry.get("target") == "toggle_theme":
                self.toggle_app_theme()
        elif kind == "meeting" and entry.get("id"):
            self.open_meeting(int(entry["id"]))
        elif kind == "knowledge":
            self.switchTo(self.knowledge_view)
            self.knowledge_view.switch_to_tab("docs")
        elif kind == "glossary":
            self.switchTo(self.knowledge_view)
            self.knowledge_view.switch_to_tab("glossary")
        elif kind == "action_item":
            if entry.get("meeting_id"):
                self.open_meeting(int(entry["meeting_id"]))
                self.workbench_view.tabs.setCurrentItem("actions")
                self.workbench_view.stack.setCurrentIndex(3)
            else:
                self.switchTo(self.admin_view)
                self.admin_view.pivot.setCurrentItem("actions")
                self.admin_view.stack.setCurrentIndex(5)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self.workbench_view.has_unsaved_or_recording:
            if not confirm_dialog(
                self,
                "退出 MeetingMind",
                "当前存在未保存的纪要修改或正在进行的麦克风录音，确定要关闭应用吗？",
                yes_text="仍要退出",
            ):
                event.ignore()
                return
        self.meetings_view.shutdown()
        self.workbench_view.shutdown()
        self.knowledge_view.shutdown()
        self.admin_view.shutdown()
        self.client.close()
        super().closeEvent(event)


def launch_pyqt_app(backend_url: str) -> int:
    """Create the PyQt6 QApplication with proper Windows High-DPI flags and enter event loop."""
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    app.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings, True)
    app.setApplicationName("MeetingMind")
    app.setOrganizationName("MeetingMind")
    icon = _resolve_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    window = MeetingMindMainWindow(backend_url)
    window.show()
    return int(app.exec())

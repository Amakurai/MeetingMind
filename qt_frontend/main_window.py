"""MeetingMind Native Windows 11 Fluent Main Window & Application Bootstrapper."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QWidget
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    isDarkTheme,
    toggleTheme,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.dialogs.command_palette import CommandPaletteDialog
from qt_frontend.dialogs.help_guide import HelpGuideDialog
from qt_frontend.theme import apply_stacked_surface, apply_surface_qss, init_fluent_theme
from qt_frontend.ui_utils import confirm_dialog, toast_info, toast_warning
from qt_frontend.views.meetings_view import MeetingsInterface


class _LazyView(QWidget):
    """Page-sized proxy that constructs a heavyweight view only on first use.

    The proxy is the permanent page registered with FluentWindow. Once built, public
    attributes and method calls are forwarded to the real view. Internal state uses
    the ``_lazy_`` prefix so PyQt's own properties are never redirected.
    """

    def __init__(self, object_name: str, factory, on_built) -> None:
        super().__init__()
        self.setObjectName(object_name)
        object.__setattr__(self, "_lazy_factory", factory)
        object.__setattr__(self, "_lazy_on_built", on_built)
        object.__setattr__(self, "_lazy_view", None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        object.__setattr__(self, "_lazy_layout", layout)

    @property
    def is_built(self) -> bool:
        return object.__getattribute__(self, "_lazy_view") is not None

    def built_view(self):
        """Return the real view without triggering construction."""
        return object.__getattribute__(self, "_lazy_view")

    def ensure_built(self):
        view = object.__getattribute__(self, "_lazy_view")
        if view is not None:
            return view
        factory = object.__getattribute__(self, "_lazy_factory")
        on_built = object.__getattribute__(self, "_lazy_on_built")
        layout = object.__getattribute__(self, "_lazy_layout")
        view = factory(self)
        layout.addWidget(view)
        object.__setattr__(self, "_lazy_view", view)
        on_built(self, view)
        return view

    def __getattr__(self, name: str):
        try:
            view = object.__getattribute__(self, "_lazy_view")
        except AttributeError as exc:
            raise AttributeError(name) from exc
        if view is None:
            if name.startswith("_lazy_"):
                raise AttributeError(name)
            view = self.ensure_built()
        return getattr(view, name)

    def __setattr__(self, name: str, value) -> None:
        view = self.__dict__.get("_lazy_view")
        if name.startswith("_lazy_") or view is None:
            object.__setattr__(self, name, value)
        else:
            setattr(view, name, value)


def _build_workbench(client: BackendClient, parent: QWidget):
    from qt_frontend.views.workbench_view import WorkbenchInterface

    return WorkbenchInterface(client, parent)


def _build_agent(client: BackendClient, parent: QWidget):
    from qt_frontend.views.agent_view import AgentInterface

    return AgentInterface(client, parent)


def _build_knowledge(client: BackendClient, parent: QWidget):
    from qt_frontend.views.knowledge_view import KnowledgeInterface

    return KnowledgeInterface(client, parent)


def _build_insights(client: BackendClient, parent: QWidget):
    from qt_frontend.views.insights_view import InsightsInterface

    return InsightsInterface(client, parent)


def _build_admin(client: BackendClient, parent: QWidget):
    from qt_frontend.views.admin_view import AdminInterface

    return AdminInterface(client, parent)


def _build_settings(client: BackendClient, parent: QWidget):
    from qt_frontend.views.settings_view import SettingsInterface

    return SettingsInterface(client, parent)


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
    """Windows 11 Native Fluent Desktop Workspace backed by FastAPI + SQLite/MySQL."""

    def __init__(self, backend_url: str, *, dark: bool = False, auto_load: bool = True) -> None:
        init_fluent_theme(dark=dark)
        super().__init__()
        self.stackedWidget.setAnimationEnabled(False)
        self._backend_url = backend_url.rstrip("/")
        self.client = BackendClient(self._backend_url)

        suffix = "（沙箱模式）" if os.environ.get("MEETINGMIND_DEMO") == "1" else ""
        self.setWindowTitle("MeetingMind — 智能会议纪要与同传工作台" + suffix)
        icon = _resolve_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        screen = self.screen().availableGeometry()
        self.setMinimumSize(960, 560)
        self.resize(min(1380, screen.width()), min(860, screen.height()))

        # Disable translucent DWM Mica (avoids Win11 24H2 dark-backdrop bleed-through on Light theme)
        # and use crisp, opaque Windows 11 Light/Dark surfaces.
        try:
            self.setMicaEffectEnabled(False)
        except Exception:
            pass
        self.setCustomBackgroundColor(QColor("#F1F3F6"), QColor("#18191C"))

        # Keep left Fluent Navigation expanded by default with crisp readable labels
        self.navigationInterface.setExpandWidth(206)
        self.navigationInterface.setMinimumExpandWidth(1170)
        self.navigationInterface.setCollapsible(True)
        # Hide unused router return button in top-left chrome
        if hasattr(self.navigationInterface, "panel") and hasattr(self.navigationInterface.panel, "returnButton"):
            self.navigationInterface.panel.returnButton.hide()

        # The lobby is needed immediately. The other workspaces are created lazily
        # on first navigation to keep cold startup fast.
        self.meetings_view = MeetingsInterface(self.client, self)
        self.workbench_view = _LazyView(
            "workbenchInterface",
            lambda parent: _build_workbench(self.client, parent),
            self._on_lazy_view_built,
        )
        self.agent_view = _LazyView(
            "agentInterface",
            lambda parent: _build_agent(self.client, parent),
            self._on_lazy_view_built,
        )
        self.knowledge_view = _LazyView(
            "knowledgeInterface",
            lambda parent: _build_knowledge(self.client, parent),
            self._on_lazy_view_built,
        )
        self.insights_view = _LazyView(
            "insightsInterface",
            lambda parent: _build_insights(self.client, parent),
            self._on_lazy_view_built,
        )
        self.admin_view = _LazyView(
            "adminInterface",
            lambda parent: _build_admin(self.client, parent),
            self._on_lazy_view_built,
        )
        self.settings_view = _LazyView(
            "settingsInterface",
            lambda parent: _build_settings(self.client, parent),
            self._on_lazy_view_built,
        )

        # Register 7 clearly scoped navigation items
        # 1) Core meeting workflow & standalone AI Agent
        self.addSubInterface(self.meetings_view, FIF.HOME, "会议中心")
        self.addSubInterface(self.workbench_view, FIF.DOCUMENT, "会议工作台")
        self.addSubInterface(self.agent_view, FIF.ROBOT, "AI Agent")
        self.addSubInterface(self.knowledge_view, FIF.LIBRARY, "知识库中心")

        # 2) Analytics, observability & standalone Admin Management (Task 5)
        self.navigationInterface.addSeparator(NavigationItemPosition.SCROLL)
        self.addSubInterface(self.insights_view, FIF.PIE_SINGLE, "数据洞察")
        self.addSubInterface(self.admin_view, FIF.PEOPLE, "后台管理")

        # 3) Dedicated Model & System Settings pinned prominently at bottom
        self.navigationInterface.addSeparator(NavigationItemPosition.BOTTOM)
        self.addSubInterface(
            self.settings_view,
            FIF.SETTING,
            "模型与设置",
            position=NavigationItemPosition.BOTTOM,
        )
        self.navigationInterface.addItem(
            routeKey="helpGuide",
            icon=FIF.HELP,
            text="使用指南 (F1)",
            onClick=self.open_help_guide,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )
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

        # Wire cross-view signals. Lazy pages wire their real widgets in _on_lazy_view_built.
        self._wire_view(self.meetings_view, self.meetings_view)

        # Refresh view data when user switches tabs
        self.stackedWidget.currentChanged.connect(self._on_page_changed)

        # Global keyboard shortcuts
        QShortcut(QKeySequence("F1"), self, activated=self.open_help_guide)
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.open_command_palette)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._shortcut_new_meeting)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.open_ai_settings)
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self.switchTo(self.meetings_view))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self.switchTo(self.workbench_view))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self.switchTo(self.agent_view))
        QShortcut(QKeySequence("Ctrl+4"), self, activated=lambda: self.switchTo(self.knowledge_view))
        QShortcut(QKeySequence("Ctrl+5"), self, activated=lambda: self.switchTo(self.insights_view))
        QShortcut(QKeySequence("Ctrl+6"), self, activated=lambda: self.switchTo(self.admin_view))
        QShortcut(QKeySequence("Ctrl+7"), self, activated=lambda: self.switchTo(self.settings_view))

        self._apply_all_surfaces()
        if self.width() >= 1170:
            self.navigationInterface.expand(useAni=False)
        self.switchTo(self.meetings_view)
        if auto_load:
            self.meetings_view.refresh_data()

    def _all_pages(self) -> tuple[QWidget, ...]:
        return (
            self.meetings_view,
            self.workbench_view,
            self.agent_view,
            self.knowledge_view,
            self.insights_view,
            self.admin_view,
            self.settings_view,
        )

    def _wire_view(self, page, view) -> None:
        """Connect a real view (eager lobby or newly built lazy page) once."""
        if page is self.meetings_view:
            view.meeting_selected.connect(self.open_meeting)
            view.sample_requested.connect(self._open_sample)
            view.meeting_deleted.connect(self._on_meeting_deleted)
            view.open_settings_requested.connect(self.open_ai_settings)
            view.delete_guard = self._guard_meeting_delete
        elif page is self.workbench_view:
            view.new_requested.connect(self._shortcut_new_meeting)
            view.sample_started.connect(lambda: self.switchTo(self.workbench_view))
            view.back_requested.connect(self._go_to_meetings)
            if hasattr(view, "open_settings_requested"):
                view.open_settings_requested.connect(self.open_ai_settings)
            if hasattr(view, "open_agent_requested"):
                view.open_agent_requested.connect(self.open_agent_for_meeting)
            if hasattr(view, "sample_requested"):
                view.sample_requested.connect(self._open_sample)
        elif page is self.agent_view:
            view.open_meeting_requested.connect(self.open_meeting)
            view.open_settings_requested.connect(self.open_ai_settings)
        elif page is self.knowledge_view:
            view.open_meeting_requested.connect(self.open_meeting)
        elif page is self.admin_view:
            view.open_meeting_requested.connect(self.open_meeting)
            view.meeting_deleted.connect(self._on_meeting_deleted)
            view.delete_guard = self._guard_meeting_delete
        elif page is self.settings_view:
            view.settings_updated.connect(self._on_settings_updated)
            view.demo_reset_completed.connect(self._on_demo_reset)
            view.reset_guard = self._guard_workspace_reset

    def open_ai_settings(self) -> None:
        self.switchTo(self.settings_view)

    def open_agent_for_meeting(self, meeting_id: int | None = None) -> None:
        self.switchTo(self.agent_view)
        self.agent_view.select_meeting(int(meeting_id) if meeting_id is not None else None)

    def _on_lazy_view_built(self, page, view) -> None:
        """Style and connect a lazy page as soon as it is actually needed."""
        apply_surface_qss(view)
        self._wire_view(page, view)
        if hasattr(view, "reapply_theme"):
            view.reapply_theme()

    def _apply_all_surfaces(self) -> None:
        """Apply opaque surfaces ONLY to StackedWidget and sub-interfaces, preserving FluentWindow chrome."""
        try:
            self.setMicaEffectEnabled(False)
        except Exception:
            pass
        self._updateBackgroundColor()
        apply_stacked_surface(self.stackedWidget)
        for page in self._all_pages():
            view = page.built_view() if isinstance(page, _LazyView) else page
            if view is None:
                continue
            apply_surface_qss(view)
            if hasattr(view, "reapply_theme"):
                view.reapply_theme()
            elif hasattr(view, "repaint_charts"):
                view.repaint_charts()

    def _on_page_changed(self, _idx: int) -> None:
        cur = self.stackedWidget.currentWidget()
        if isinstance(cur, _LazyView):
            cur.ensure_built()
        if cur is self.meetings_view:
            self.meetings_view.refresh_if_stale()
        elif cur is self.workbench_view:
            wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
            if wb is not None and wb._meeting is None:
                wb.refresh_recent_meetings()
        elif cur is self.agent_view:
            wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
            wb_mid = wb._meeting_id if (wb is not None and wb._meeting is not None) else None
            wb_title = str((wb._meeting or {}).get("title") or "") if wb_mid is not None else ""
            self.agent_view.set_workbench_meeting(wb_mid, wb_title)
            self.agent_view.refresh_if_stale()
        elif cur is self.knowledge_view:
            self.knowledge_view.refresh_if_stale()
        elif cur is self.insights_view:
            self.insights_view.refresh_if_stale()
        elif cur is self.admin_view:
            self.admin_view.refresh_if_stale()
        elif cur is self.settings_view:
            self.settings_view.refresh_if_stale()

    def _go_to_meetings(self) -> None:
        self.switchTo(self.meetings_view)

    def _on_settings_updated(self, settings: dict[str, Any]) -> None:
        if hasattr(self.meetings_view, "apply_settings"):
            self.meetings_view.apply_settings(settings)
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is not None and hasattr(wb, "apply_settings"):
            wb.apply_settings(settings)
        ag = self.agent_view.built_view() if isinstance(self.agent_view, _LazyView) else self.agent_view
        if ag is not None and hasattr(ag, "apply_settings"):
            ag.apply_settings(settings)

    def _on_demo_reset(self) -> None:
        self.meetings_view.refresh_data()
        for page in (self.agent_view, self.knowledge_view, self.insights_view, self.admin_view):
            view = page.built_view() if isinstance(page, _LazyView) else page
            if view is not None:
                view.refresh_data()
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is not None and wb._meeting_id is not None:
            wb.reset_to_empty()

    def _guard_meeting_delete(self, meeting_id: int) -> bool:
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is None:
            return True
        if wb._meeting_id != int(meeting_id):
            return True
        return wb.can_change_meeting()

    def _guard_workspace_reset(self) -> bool:
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is None:
            return True
        if wb.busy or wb._recording():
            toast_warning(
                self,
                "当前有录音或处理任务",
                "请先停止录音并等待当前处理完成，再重置工作区。",
            )
            return False
        if wb._meeting_id is not None and not wb.can_change_meeting():
            return False
        return True

    def _on_meeting_deleted(self, meeting_id: int) -> None:
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is not None and wb._meeting_id == int(meeting_id) and not wb.busy and not wb._recording():
            wb.reset_to_empty()
        ag_page = getattr(self, "agent_view", None)
        ag = ag_page.built_view() if isinstance(ag_page, _LazyView) else ag_page
        if ag is not None:
            ag.refresh_data()

    def _open_sample(self, kind: str) -> None:
        if not self.workbench_view.can_change_meeting():
            return
        self.workbench_view.start_sample(kind, self.meetings_view._settings)

    def open_meeting(self, meeting_id: int) -> bool:
        wb = self.workbench_view
        if wb._meeting_id == int(meeting_id) and (wb.busy or wb.has_unsaved_or_recording):
            self.switchTo(wb)
            return True
        if not wb.can_change_meeting():
            return False
        self.switchTo(self.workbench_view)
        wb.load_meeting(int(meeting_id))
        return True

    def _shortcut_new_meeting(self) -> None:
        self.switchTo(self.meetings_view)
        self.meetings_view.open_create_dialog()

    def toggle_app_theme(self) -> None:
        toggleTheme()
        self._apply_all_surfaces()
        mode = "深色模式" if isDarkTheme() else "浅色模式"
        toast_info(self, f"已切换为 Windows 11 {mode}")

    def _guide_step(self) -> int:
        page = self.stackedWidget.currentWidget()
        if page is self.settings_view:
            return 0
        if page is self.agent_view:
            return 1
        if page is self.knowledge_view:
            return 7
        if page in (self.insights_view, self.admin_view):
            return 8
        wb = self.workbench_view
        if page is not wb or not wb._meeting:
            return 0
        if wb._recording() or not wb._segments:
            return 2
        if wb.stack.currentIndex() == 2:
            if wb._minutes_dirty or wb.min_stack.currentIndex() == 1 or int((wb._minutes or {}).get("current_version", 0)) >= 2:
                return 3
            return 3 if wb._minutes else 2
        if wb.stack.currentIndex() == 3:
            return 5
        if wb.stack.currentIndex() == 1:
            return 4
        return 2

    def open_help_guide(self) -> None:
        guide = HelpGuideDialog(self._guide_step(), self)
        guide.exec()
        guide.deleteLater()

    def open_demo_guide(self) -> None:
        """Backward-compatible alias for open_help_guide."""
        self.open_help_guide()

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
                "agent": self.agent_view,
                "knowledge": self.knowledge_view,
                "insights": self.insights_view,
                "admin": self.admin_view,
                "settings": self.settings_view,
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
                if self.open_meeting(int(entry["meeting_id"])):
                    self.workbench_view.go_to("actions")
            else:
                self.switchTo(self.admin_view)
                self.admin_view.switch_to_tab("actions")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        wb = self.workbench_view.built_view() if isinstance(self.workbench_view, _LazyView) else self.workbench_view
        if wb is not None:
            if wb.busy:
                toast_warning(self, "正在处理会议，请完成后再关闭")
                event.ignore()
                return
            if wb.has_unsaved_or_recording:
                if not confirm_dialog(
                    self,
                    "退出 MeetingMind",
                    "当前有未保存的内容或正在进行的录音。退出会放弃未保存的内容，确定继续吗？",
                    yes_text="仍要退出",
                ):
                    event.ignore()
                    return
        self.meetings_view.shutdown()
        for page in (
            self.workbench_view,
            self.agent_view,
            self.knowledge_view,
            self.insights_view,
            self.admin_view,
            self.settings_view,
        ):
            view = page.built_view() if isinstance(page, _LazyView) else page
            if view is not None:
                view.shutdown()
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

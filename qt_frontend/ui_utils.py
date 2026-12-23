"""Shared PyQt6 Fluent UI helpers: toasts, confirmations, KPI ledger, pagination, and worker lifecycle."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon as FIF,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    ToolButton,
)

from qt_frontend.api_client import ApiError, TaskWorker
from qt_frontend.theme import cached_fluent_icon, enable_fluent_dialog_drag_and_fit, make_vline, ui_font


def format_error(err: Any) -> str:
    if isinstance(err, ApiError):
        return f"{err} (HTTP {err.status_code})"
    return str(err)


def toast_success(parent: QWidget, title: str, content: str = "", duration: int = 1850) -> None:
    InfoBar.success(
        title=title,
        content=content,
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.BOTTOM_LEFT,
        duration=duration,
        parent=parent.window() or parent,
    )


def toast_info(parent: QWidget, title: str, content: str = "", duration: int = 2800) -> None:
    InfoBar.info(
        title=title,
        content=content,
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP_RIGHT,
        duration=duration,
        parent=parent.window() or parent,
    )


def toast_warning(parent: QWidget, title: str, content: str = "", duration: int = 3600) -> None:
    InfoBar.warning(
        title=title,
        content=content,
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP_RIGHT,
        duration=duration,
        parent=parent.window() or parent,
    )


def toast_error(parent: QWidget, title: str, content: str = "", duration: int = 4500) -> None:
    InfoBar.error(
        title=title,
        content=content,
        orient=Qt.Orientation.Horizontal,
        isClosable=True,
        position=InfoBarPosition.TOP_RIGHT,
        duration=duration,
        parent=parent.window() or parent,
    )


def confirm_dialog(
    parent: QWidget,
    title: str,
    content: str,
    yes_text: str = "确认",
    cancel_text: str = "取消",
) -> bool:
    box = MessageBox(title, content, parent.window() or parent)
    box.yesButton.setText(yes_text)
    box.cancelButton.setText(cancel_text)
    enable_fluent_dialog_drag_and_fit(box)
    return bool(box.exec())


class WorkerPool:
    """Keeps active TaskWorker references alive until completion and allows clean shutdown."""

    def __init__(self) -> None:
        self._workers: list[TaskWorker] = []

    def run(
        self,
        fn: Callable[..., Any],
        *args: Any,
        on_ok: Callable[[Any], None] | None = None,
        on_err: Callable[[Any], None] | None = None,
        on_finally: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> TaskWorker:
        worker = TaskWorker(fn, *args, **kwargs)

        def _cleanup() -> None:
            if worker in self._workers:
                self._workers.remove(worker)
            if on_finally:
                on_finally()
            worker.deleteLater()

        if on_ok:
            worker.finished_ok.connect(on_ok)
        if on_err:
            worker.failed.connect(on_err)
        worker.finished.connect(_cleanup)
        self._workers.append(worker)
        worker.start()
        return worker

    def wait_all(self, timeout_ms: int = 2000) -> None:
        for w in list(self._workers):
            if w.isRunning():
                w.wait(timeout_ms)


class MetricLedger(QFrame):
    """Unified Win11 horizontal KPI ledger strip with baseline-aligned metrics and hairline dividers."""

    def __init__(self, columns: list[tuple[str, str]], parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("MetricLedger")
        self._value_labels: dict[str, QLabel] = {}
        self._sub_labels: dict[str, QLabel] = {}

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6 if compact else 14, 0, 6 if compact else 14)
        layout.setSpacing(0)

        for idx, (key, title) in enumerate(columns):
            if idx > 0:
                layout.addWidget(make_vline())
            cell = QWidget(self)
            cell.setObjectName("TableCellWrap")
            cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            v = QHBoxLayout(cell) if compact else QVBoxLayout(cell)
            v.setContentsMargins(20, 2, 20, 2)
            v.setSpacing(4)
            v.setAlignment(Qt.AlignmentFlag.AlignVCenter if compact else Qt.AlignmentFlag.AlignTop)

            lbl_title = QLabel(title, cell)
            lbl_title.setObjectName("KpiTitle")

            lbl_val = QLabel("0", cell)
            lbl_val.setObjectName("KpiValue")
            lbl_val.setFont(ui_font(12 if compact else 18, bold=True))

            lbl_sub = QLabel(" ", cell)
            lbl_sub.setObjectName("KpiSub")
            lbl_sub.setFixedHeight(16)

            v.addWidget(lbl_title)
            if compact:
                v.addStretch(1)
                lbl_sub.hide()
            v.addWidget(lbl_val)
            v.addWidget(lbl_sub)
            layout.addWidget(cell, 1)

            self._value_labels[key] = lbl_val
            self._sub_labels[key] = lbl_sub

    def set_metric(self, key: str, value: Any, sub: str = "") -> None:
        if key in self._value_labels:
            self._value_labels[key].setText(str(value))
        if key in self._sub_labels:
            self._sub_labels[key].setText(sub if sub else " ")


class PaginationBar(QWidget):
    """Clean Fluent table pagination strip (free widgets only, no Pro dependency)."""

    page_changed = pyqtSignal(int)

    def __init__(self, page_size: int = 15, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page_size = max(1, page_size)
        self.current_page = 1
        self.total_items = 0

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        self.summary_label = CaptionLabel("共 0 条记录", self)
        self.prev_btn = ToolButton(FIF.CARE_LEFT_SOLID, self)
        self.prev_btn.setFixedSize(28, 28)
        self.prev_btn.clicked.connect(self._go_prev)

        self.page_label = CaptionLabel("1 / 1", self)
        self.page_label.setFont(ui_font(9, mono=True))

        self.next_btn = ToolButton(FIF.CARE_RIGHT_SOLID, self)
        self.next_btn.setFixedSize(28, 28)
        self.next_btn.clicked.connect(self._go_next)

        layout.addWidget(self.summary_label)
        layout.addStretch(1)
        layout.addWidget(self.prev_btn)
        layout.addWidget(self.page_label)
        layout.addWidget(self.next_btn)
        self._sync_ui()

    @property
    def total_pages(self) -> int:
        return max(1, (self.total_items + self.page_size - 1) // self.page_size)

    def set_total(self, total: int, reset_page: bool = False) -> None:
        self.total_items = max(0, total)
        if reset_page:
            self.current_page = 1
        elif self.current_page > self.total_pages:
            self.current_page = self.total_pages
        self._sync_ui()

    def slice_items(self, items: list[Any]) -> list[Any]:
        start = (self.current_page - 1) * self.page_size
        return items[start : start + self.page_size]

    def _sync_ui(self) -> None:
        tp = self.total_pages
        self.summary_label.setText(f"共 {self.total_items} 条记录 · 每页 {self.page_size} 条")
        self.page_label.setText(f"{self.current_page} / {tp}")
        self.prev_btn.setEnabled(self.current_page > 1)
        self.next_btn.setEnabled(self.current_page < tp)

    def _go_prev(self) -> None:
        if self.current_page > 1:
            self.current_page -= 1
            self._sync_ui()
            self.page_changed.emit(self.current_page)

    def _go_next(self) -> None:
        if self.current_page < self.total_pages:
            self.current_page += 1
            self._sync_ui()
            self.page_changed.emit(self.current_page)


@contextmanager
def freeze_table(table: QWidget):
    """Temporarily suspend repaints while rebuilding table rows/cell widgets.

    If updates are already disabled (e.g. inherited from an outer freeze_table on a
    parent container), do not call setUpdatesEnabled(False) again: Qt marks the child
    with WA_ForceUpdatesDisabled and leaves it permanently unpainted after the parent
    re-enables updates.
    """
    if not table.updatesEnabled():
        yield
        return
    table.setUpdatesEnabled(False)
    try:
        yield
    finally:
        table.setUpdatesEnabled(True)


def make_cell_button(
    text: str,
    parent: QWidget | None = None,
    *,
    tooltip: str = "",
    height: int = 26,
) -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName("CellActionBtn")
    btn.setFixedHeight(height)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def make_cell_icon_button(
    icon: Any,
    parent: QWidget | None = None,
    *,
    tooltip: str = "",
    size: int = 28,
    icon_size: int = 15,
) -> QToolButton:
    btn = QToolButton(parent)
    btn.setObjectName("CellIconBtn")
    btn.setProperty("_fluent_icon", icon)
    btn.setProperty("_fluent_icon_size", icon_size)
    btn.setIcon(cached_fluent_icon(icon, icon_size))
    btn.setIconSize(QSize(icon_size, icon_size))
    btn.setFixedSize(size, size)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def refresh_cell_icon_button(btn: QToolButton) -> None:
    """Re-apply theme-aware cached Fluent icon on pooled table icon buttons."""
    icon = btn.property("_fluent_icon")
    if icon is None:
        return
    size = int(btn.property("_fluent_icon_size") or 15)
    btn.setIcon(cached_fluent_icon(icon, size))


def make_cell_checkbox(parent: QWidget | None = None, *, tooltip: str = "") -> QCheckBox:
    chk = QCheckBox("", parent)
    chk.setObjectName("CellCheckBox")
    chk.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        chk.setToolTip(tooltip)
    return chk


def make_cell_combo(
    items: list[tuple[str, Any]],
    current_data: Any,
    parent: QWidget | None = None,
) -> QComboBox:
    combo = QComboBox(parent)
    combo.setObjectName("CellCombo")
    selected_idx = -1
    for idx, (label, data) in enumerate(items):
        combo.addItem(label, data)
        if data == current_data:
            selected_idx = idx
    if selected_idx >= 0:
        combo.setCurrentIndex(selected_idx)
    return combo


def make_crud_cell(
    on_edit: Callable[..., Any],
    on_del: Callable[..., Any],
    parent: QWidget | None = None,
    *,
    edit_tip: str = "编辑",
    del_tip: str = "删除",
) -> QWidget:
    box = QWidget(parent)
    box.setObjectName("TableCellWrap")
    lay = QHBoxLayout(box)
    lay.setContentsMargins(4, 2, 4, 2)
    lay.setSpacing(6)
    b_edit = make_cell_icon_button(FIF.EDIT, box, tooltip=edit_tip)
    b_edit.clicked.connect(on_edit)
    b_del = make_cell_icon_button(FIF.DELETE, box, tooltip=del_tip)
    b_del.clicked.connect(on_del)
    lay.addWidget(b_edit)
    lay.addWidget(b_del)
    lay.addStretch(1)
    return box

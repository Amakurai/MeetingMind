"""Organization & Business Ledger Interface (组织与台账管理) — Orgs, Rooms, Participants, Meetings, Minutes & Action Items."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    TableWidget,
    TitleLabel,
    isDarkTheme,
)

from qt_frontend.api_client import ApiError, BackendClient, run_parallel
from qt_frontend.dialogs.admin_dialogs import (
    _AdminActionEditDialog,
    _AgentDefinitionsDialog,  # noqa: F401 - re-exported for backward compatibility
    _AgentRunDetailDialog,  # noqa: F401 - re-exported for backward compatibility
    _MinutesReviewDialog,
    _OrgEditDialog,
    _ParticipantEditDialog,
    _RoomEditDialog,
)
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    MEETING_STATUS_LABELS,
    MINUTES_STATUS_LABELS,
    PRIORITY_LABELS,
    SCENE_LABELS,
    format_datetime,
)
from qt_frontend.ui_utils import (
    MetricLedger,
    PaginationBar,
    WorkerPool,
    confirm_dialog,
    format_error,
    freeze_table,
    make_cell_button,
    make_cell_checkbox,
    make_cell_icon_button,
    make_crud_cell,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)


class AdminInterface(QWidget):
    """Focused Organization Master Data & Cross-Meeting Business Ledger."""

    open_meeting_requested = pyqtSignal(int)
    meeting_deleted = pyqtSignal(int)

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("adminInterface")
        self._client = client
        self._workers = WorkerPool()
        self.delete_guard: Callable[[int], bool] | None = None

        self._orgs: list[dict[str, Any]] = []
        self._rooms: list[dict[str, Any]] = []
        self._participants: list[dict[str, Any]] = []
        self._meetings: list[dict[str, Any]] = []
        self._minutes: list[dict[str, Any]] = []
        self._actions: list[dict[str, Any]] = []
        self._templates: list[dict[str, Any]] = []
        self._settings: dict[str, Any] = {}
        self._action_checks: list[tuple[int, QCheckBox]] = []
        self._fetch_id = 0
        self._loaded_once = False
        self._loaded_mutation_seq: int | None = None
        self._last_loaded_at = 0.0
        self._in_flight_mutation_seq: int | None = None
        self._dirty_tabs: set[int] = set()
        self._rendered_snapshots: dict[int, Any] = {}
        self._tab_builders: dict[int, str] = {
            0: "_build_org_tab",
            1: "_build_room_tab",
            2: "_build_part_tab",
            3: "_build_meeting_tab",
            4: "_build_minutes_tab",
            5: "_build_actions_tab",
        }
        self._built_tabs: set[int] = set()
        self._building_tabs: set[int] = set()

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("后台管理", self))
        sub = CaptionLabel(
            "统一完成组织管理、会议室管理、参会人管理、会议管理、纪要管理与待办事项管理，支持完整增删改查、批量操作与导入导出。",
            self,
        )
        sub.setWordWrap(True)
        t_col.addWidget(sub)
        hdr.addLayout(t_col, 1)
        self.refresh_btn = PushButton(FIF.SYNC, "刷新全部数据", self)
        self.refresh_btn.clicked.connect(self.refresh_data)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        # 6-cell Unified KPI Ledger
        self.ledger = MetricLedger(
            [
                ("organizations", "组织管理"),
                ("rooms", "会议室管理"),
                ("participants", "参会人管理"),
                ("meetings", "会议管理"),
                ("minutes", "纪要管理"),
                ("action_items", "待办事项管理"),
            ],
            self,
            compact=True,
        )
        root.addWidget(self.ledger)

        self.pivot = SegmentedWidget(self)
        tab_defs = [
            ("orgs", "组织管理", 0),
            ("rooms", "会议室管理", 1),
            ("participants", "参会人管理", 2),
            ("meetings", "会议管理", 3),
            ("minutes", "纪要管理", 4),
            ("actions", "待办事项管理", 5),
        ]
        for key, label, idx in tab_defs:
            self.pivot.addItem(
                routeKey=key,
                text=label,
                onClick=lambda _=False, i=idx: self.stack.setCurrentIndex(i),
            )
        self.pivot.setCurrentItem("orgs")
        root.addWidget(self.pivot)

        self.stack = QStackedWidget(self)
        for idx in range(len(self._tab_builders)):
            if idx == 0:
                self.stack.addWidget(self._build_org_tab())
                self._built_tabs.add(idx)
            else:
                placeholder = QWidget(self.stack)
                placeholder_layout = QVBoxLayout(placeholder)
                placeholder_layout.setContentsMargins(0, 0, 0, 0)
                self.stack.addWidget(placeholder)
        self.stack.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.stack, 1)

    def switch_to_tab(self, key: str) -> None:
        mapping = {
            "orgs": 0,
            "rooms": 1,
            "participants": 2,
            "meetings": 3,
            "minutes": 4,
            "actions": 5,
        }
        if key in mapping:
            self.pivot.setCurrentItem(key)
            self.stack.setCurrentIndex(mapping[key])

    def _ensure_tab_built(self, idx: int) -> bool:
        """Build a management tab into its placeholder on first visit."""
        if idx not in self._tab_builders:
            return True
        if idx in self._built_tabs or idx in self._building_tabs:
            return idx in self._built_tabs
        self._building_tabs.add(idx)
        try:
            placeholder = self.stack.widget(idx)
            page = getattr(self, self._tab_builders[idx])()
            placeholder.layout().addWidget(page)
            self._built_tabs.add(idx)
            return True
        finally:
            self._building_tabs.discard(idx)

    # ---- Helper to build standard CRUD table tabs ----
    @staticmethod
    def _cell(text: str, *, tooltip: str | None = None) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        tip = text if tooltip is None else tooltip
        if tip and tip != "—":
            item.setToolTip(tip)
        return item

    def _make_table(
        self,
        headers: list[str],
        action_width: int = 104,
        col_widths: list[int | None] | None = None,
    ) -> TableWidget:
        tbl = TableWidget()
        tbl.setColumnCount(len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.verticalHeader().setVisible(False)
        tbl.setBorderVisible(True)
        tbl.setBorderRadius(10)
        tbl.setAlternatingRowColors(True)
        tbl.setShowGrid(False)
        tbl.setWordWrap(False)
        tbl.setMinimumHeight(110)
        h = tbl.horizontalHeader()
        if col_widths is not None:
            for i, width in enumerate(col_widths):
                if width is None:
                    h.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
                else:
                    h.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
                    tbl.setColumnWidth(i, width)
        else:
            h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
            tbl.setColumnWidth(0, 210)
            for i in range(1, len(headers) - 1):
                mode = (
                    QHeaderView.ResizeMode.Stretch
                    if i == len(headers) - 3 and len(headers) >= 5
                    else QHeaderView.ResizeMode.Interactive
                )
                h.setSectionResizeMode(i, mode)
                if mode != QHeaderView.ResizeMode.Stretch:
                    tbl.setColumnWidth(i, 156 if i == len(headers) - 2 else 128)
        h.setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(len(headers) - 1, action_width)
        return tbl

    def _build_org_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.org_search = SearchLineEdit(w)
        self.org_search.setPlaceholderText("搜索组织名称或编码…")
        self.org_search.setFixedWidth(260)
        self.org_search.textChanged.connect(lambda: self._render_orgs(True))
        btn = PrimaryPushButton(FIF.ADD, "新增组织", w)
        btn.clicked.connect(lambda: self._edit_org(None))
        top.addWidget(self.org_search)
        top.addStretch(1)
        top.addWidget(btn)
        lay.addLayout(top)
        self.org_table = self._make_table(
            ["组织名称", "编码", "上级组织", "简介", "创建时间", "操作"],
            action_width=96,
            col_widths=[180, 108, 148, None, 146],
        )
        self.org_pager = PaginationBar(15, w)
        self.org_pager.page_changed.connect(lambda _: self._render_orgs(False))
        lay.addWidget(self.org_table, 1)
        lay.addWidget(self.org_pager)
        return w

    def _build_room_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.room_search = SearchLineEdit(w)
        self.room_search.setPlaceholderText("搜索会议室名称或位置…")
        self.room_search.setFixedWidth(260)
        self.room_search.textChanged.connect(lambda: self._render_rooms(True))
        btn = PrimaryPushButton(FIF.ADD, "新增会议室", w)
        btn.clicked.connect(lambda: self._edit_room(None))
        top.addWidget(self.room_search)
        top.addStretch(1)
        top.addWidget(btn)
        lay.addLayout(top)
        self.room_table = self._make_table(
            ["会议室名称", "位置", "容量", "设备", "状态", "归属组织", "操作"],
            action_width=96,
            col_widths=[172, 134, 86, None, 92, 148],
        )
        self.room_pager = PaginationBar(15, w)
        self.room_pager.page_changed.connect(lambda _: self._render_rooms(False))
        lay.addWidget(self.room_table, 1)
        lay.addWidget(self.room_pager)
        return w

    def _build_part_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.part_search = SearchLineEdit(w)
        self.part_search.setPlaceholderText("搜索姓名、邮箱、角色或部门…")
        self.part_search.setFixedWidth(260)
        self.part_search.textChanged.connect(lambda: self._render_parts(True))
        csv_btn = PushButton(FIF.UP, "CSV 批量导入", w)
        csv_btn.setToolTip("导入包含 name,email,role_title,department,aliases,expertise 列的 CSV 文件")
        csv_btn.clicked.connect(self._import_participants_csv)
        btn = PrimaryPushButton(FIF.ADD, "新增参会人", w)
        btn.clicked.connect(lambda: self._edit_part(None))
        top.addWidget(self.part_search)
        top.addStretch(1)
        top.addWidget(csv_btn)
        top.addWidget(btn)
        lay.addLayout(top)
        self.part_table = self._make_table(
            ["姓名", "邮箱", "角色/职级", "部门", "所属组织", "擅长领域", "操作"],
            action_width=96,
            col_widths=[122, 198, 146, 128, 138, None],
        )
        self.part_pager = PaginationBar(15, w)
        self.part_pager.page_changed.connect(lambda _: self._render_parts(False))
        lay.addWidget(self.part_table, 1)
        lay.addWidget(self.part_pager)
        return w

    def _build_meeting_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.mtg_st_filter = ComboBox(w)
        self.mtg_st_filter.addItem("全部状态", userData="")
        for c, l in MEETING_STATUS_LABELS.items():
            self.mtg_st_filter.addItem(l, userData=c)
        self.mtg_st_filter.setFixedWidth(120)
        self.mtg_st_filter.currentIndexChanged.connect(lambda: self._render_meetings(True))
        self.mtg_search = SearchLineEdit(w)
        self.mtg_search.setPlaceholderText("搜索会议标题或会议室…")
        self.mtg_search.setFixedWidth(260)
        self.mtg_search.textChanged.connect(lambda: self._render_meetings(True))
        btn = PrimaryPushButton(FIF.ADD, "新建会议", w)
        btn.clicked.connect(lambda: self._edit_meeting(None))
        top.addWidget(self.mtg_st_filter)
        top.addWidget(self.mtg_search)
        top.addStretch(1)
        top.addWidget(btn)
        lay.addLayout(top)
        self.mtg_table = self._make_table(
            ["会议标题", "场景", "状态", "组织/会议室", "排期时间", "转写/待办", "操作"],
            action_width=156,
            col_widths=[None, 104, 92, 206, 146, 112],
        )
        self.mtg_pager = PaginationBar(15, w)
        self.mtg_pager.page_changed.connect(lambda _: self._render_meetings(False))
        lay.addWidget(self.mtg_table, 1)
        lay.addWidget(self.mtg_pager)
        return w

    def _build_minutes_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.min_st_filter = ComboBox(w)
        self.min_st_filter.addItem("全部状态", userData="")
        for c, l in MINUTES_STATUS_LABELS.items():
            self.min_st_filter.addItem(l, userData=c)
        self.min_st_filter.setFixedWidth(120)
        self.min_st_filter.currentIndexChanged.connect(lambda: self._render_minutes(True))
        self.min_search = SearchLineEdit(w)
        self.min_search.setPlaceholderText("搜索纪要或会议标题…")
        self.min_search.setFixedWidth(260)
        self.min_search.textChanged.connect(lambda: self._render_minutes(True))
        add_min_btn = PrimaryPushButton(FIF.ADD, "新增纪要", w)
        add_min_btn.clicked.connect(self._create_minutes)
        top.addWidget(self.min_st_filter)
        top.addWidget(self.min_search)
        top.addStretch(1)
        top.addWidget(add_min_btn)
        lay.addLayout(top)
        self.min_table = self._make_table(
            ["纪要标题", "所属会议", "当前版本", "状态", "更新时间", "操作"],
            action_width=232,
            col_widths=[None, 200, 92, 92, 146],
        )
        self.min_pager = PaginationBar(15, w)
        self.min_pager.page_changed.connect(lambda _: self._render_minutes(False))
        lay.addWidget(self.min_table, 1)
        lay.addWidget(self.min_pager)
        return w

    def _build_actions_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.act_st_filter = ComboBox(w)
        self.act_st_filter.addItem("全部状态", userData="")
        for c, l in ACTION_STATUS_LABELS.items():
            self.act_st_filter.addItem(l, userData=c)
        self.act_st_filter.setFixedWidth(110)
        self.act_st_filter.currentIndexChanged.connect(lambda: self._render_actions(True))
        self.act_prio_filter = ComboBox(w)
        self.act_prio_filter.addItem("全部优先级", userData="")
        for c, l in PRIORITY_LABELS.items():
            self.act_prio_filter.addItem(l, userData=c)
        self.act_prio_filter.setFixedWidth(110)
        self.act_prio_filter.currentIndexChanged.connect(lambda: self._render_actions(True))
        self.act_search = SearchLineEdit(w)
        self.act_search.setPlaceholderText("搜索待办标题或负责人…")
        self.act_search.setFixedWidth(200)
        self.act_search.textChanged.connect(lambda: self._render_actions(True))
        b_conf = PushButton(FIF.ACCEPT, "批量确认", w)
        b_conf.clicked.connect(lambda: self._batch_actions("confirmed"))
        b_done = PushButton(FIF.COMPLETED, "批量完成", w)
        b_done.clicked.connect(lambda: self._batch_actions("completed"))
        b_exp = PushButton(FIF.DOWNLOAD, "导出 CSV", w)
        b_exp.clicked.connect(self._export_actions_csv)
        b_add = PrimaryPushButton(FIF.ADD, "新增待办", w)
        b_add.clicked.connect(lambda: self._edit_action(None))
        top.addWidget(self.act_st_filter)
        top.addWidget(self.act_prio_filter)
        top.addWidget(self.act_search)
        top.addStretch(1)
        top.addWidget(b_conf)
        top.addWidget(b_done)
        top.addWidget(b_exp)
        top.addWidget(b_add)
        lay.addLayout(top)
        self.act_table = self._make_table(
            ["选", "待办标题", "所属会议", "负责人", "优先级", "状态", "截止日期", "操作"],
            action_width=104,
            col_widths=[40, None, 178, 96, 86, 94, 114],
        )
        self.act_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(0, 40)
        self.act_pager = PaginationBar(15, w)
        self.act_pager.page_changed.connect(lambda _: self._render_actions(False))
        lay.addWidget(self.act_table, 1)
        lay.addWidget(self.act_pager)
        return w

    # =========================================================================
    # Refresh & Render Modules
    # =========================================================================
    def refresh_if_stale(self, ttl_sec: float = 15.0) -> None:
        cur_seq = self._client.mutation_seq
        if (
            self._loaded_once
            and self._loaded_mutation_seq == cur_seq
            and (time.monotonic() - self._last_loaded_at) < ttl_sec
        ):
            return
        if self._in_flight_mutation_seq is not None and self._in_flight_mutation_seq == cur_seq:
            return
        self.refresh_data()

    def _on_tab_changed(self, idx: int) -> None:
        self._ensure_tab_built(idx)
        self._render_tab_if_dirty(idx)

    def _render_tab_if_dirty(self, idx: int) -> None:
        if idx not in self._dirty_tabs:
            return
        renderers = {
            0: self._render_orgs,
            1: self._render_rooms,
            2: self._render_parts,
            3: self._render_meetings,
            4: self._render_minutes,
            5: self._render_actions,
        }
        fn = renderers.get(idx)
        if fn is not None and self._ensure_tab_built(idx):
            self._dirty_tabs.discard(idx)
            fn(False)

    def refresh_data(self) -> None:
        self.refresh_btn.setEnabled(False)
        self._fetch_id += 1
        request_id = self._fetch_id
        req_seq = self._client.mutation_seq
        self._in_flight_mutation_seq = req_seq

        def _fetch():
            return run_parallel(
                self._client.get_dashboard,
                self._client.list_organizations,
                self._client.list_rooms,
                self._client.list_participants,
                self._client.list_meetings,
                self._client.list_admin_minutes,
                self._client.list_action_items,
                self._client.list_templates,
                self._client.get_settings,
            )

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            dash, orgs, rooms, parts, meetings, mins, actions, tpls, settings = res
            self._loaded_once = True
            self._loaded_mutation_seq = req_seq
            self._last_loaded_at = time.monotonic()
            self._orgs = orgs
            self._rooms = rooms
            self._participants = parts
            self._meetings = meetings
            self._minutes = mins
            self._actions = actions
            self._templates = tpls
            self._settings = settings

            self.ledger.set_metric("organizations", dash.get("organizations", 0))
            self.ledger.set_metric("rooms", dash.get("rooms", 0))
            self.ledger.set_metric("participants", dash.get("participants", 0))
            self.ledger.set_metric("meetings", dash.get("meetings", 0))
            self.ledger.set_metric("minutes", dash.get("minutes", 0))
            self.ledger.set_metric(
                "action_items",
                dash.get("action_items", 0),
                sub=f"待确认 {dash.get('pending_action_items', 0)}",
            )

            self._dirty_tabs = {0, 1, 2, 3, 4, 5}
            self._render_tab_if_dirty(self.stack.currentIndex())

        def _err(e) -> None:
            if request_id != self._fetch_id:
                return
            toast_error(self, "刷新后台管理数据失败", format_error(e))

        def _done() -> None:
            if request_id == self._fetch_id:
                self._in_flight_mutation_seq = None
                self.refresh_btn.setEnabled(True)

        self._workers.run(_fetch, on_ok=_ok, on_err=_err, on_finally=_done)

    def reapply_theme(self) -> None:
        self._rendered_snapshots.clear()
        self._dirty_tabs = {0, 1, 2, 3, 4, 5}
        if self._loaded_once:
            self._render_tab_if_dirty(self.stack.currentIndex())

    # ---- Table Renderers ----
    def _render_orgs(self, reset: bool) -> None:
        q = self.org_search.text().strip().lower()
        id_map = {int(o["id"]): str(o.get("name") or "") for o in self._orgs}
        rows = [
            o
            for o in self._orgs
            if not q or q in str(o.get("name") or "").lower() or q in str(o.get("code") or "").lower()
        ]
        self.org_pager.set_total(len(rows), reset_page=reset)
        page = self.org_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    o.get("id"),
                    o.get("name"),
                    o.get("code"),
                    o.get("parent_id"),
                    id_map.get(int(o["parent_id"]), "顶级组织") if o.get("parent_id") else "顶级组织",
                    o.get("description"),
                    o.get("created_at"),
                )
                for o in page
            ),
        )
        if self._rendered_snapshots.get(0) == snap:
            return
        self._rendered_snapshots[0] = snap
        with freeze_table(self.org_table):
            self.org_table.setRowCount(0)
            self.org_table.setRowCount(len(page))
            for i, o in enumerate(page):
                self.org_table.setRowHeight(i, 40)
                desc_full = str(o.get("description") or "")
                self.org_table.setItem(i, 0, self._cell(str(o.get("name") or "")))
                self.org_table.setItem(i, 1, self._cell(str(o.get("code") or "")))
                pid = o.get("parent_id")
                self.org_table.setItem(i, 2, self._cell(id_map.get(int(pid), "顶级组织") if pid else "顶级组织"))
                self.org_table.setItem(i, 3, self._cell(desc_full or "—", tooltip=desc_full))
                self.org_table.setItem(i, 4, self._cell(format_datetime(o.get("created_at"))))
                self.org_table.setCellWidget(
                    i,
                    5,
                    make_crud_cell(
                        lambda _=False, x=o: self._edit_org(x),
                        lambda _=False, x=o: self._del_org(x),
                        self.org_table,
                    ),
                )

    def _render_rooms(self, reset: bool) -> None:
        q = self.room_search.text().strip().lower()
        rows = [
            r
            for r in self._rooms
            if not q or q in str(r.get("name") or "").lower() or q in str(r.get("location") or "").lower()
        ]
        self.room_pager.set_total(len(rows), reset_page=reset)
        page = self.room_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    r.get("id"),
                    r.get("name"),
                    r.get("location"),
                    r.get("capacity"),
                    r.get("equipment"),
                    r.get("status"),
                    r.get("organization_name"),
                )
                for r in page
            ),
        )
        if self._rendered_snapshots.get(1) == snap:
            return
        self._rendered_snapshots[1] = snap
        st_map = {"available": "可用", "occupied": "使用中", "maintenance": "维护中"}
        with freeze_table(self.room_table):
            self.room_table.setRowCount(0)
            self.room_table.setRowCount(len(page))
            for i, r in enumerate(page):
                self.room_table.setRowHeight(i, 40)
                eq_full = str(r.get("equipment") or "—")
                self.room_table.setItem(i, 0, self._cell(str(r.get("name") or "")))
                self.room_table.setItem(i, 1, self._cell(str(r.get("location") or "—")))
                self.room_table.setItem(i, 2, self._cell(f"{r.get('capacity', 10)} 人"))
                self.room_table.setItem(i, 3, self._cell(eq_full, tooltip=eq_full))
                self.room_table.setItem(i, 4, self._cell(st_map.get(str(r.get("status")), str(r.get("status")))))
                self.room_table.setItem(i, 5, self._cell(str(r.get("organization_name") or "公共")))
                self.room_table.setCellWidget(
                    i,
                    6,
                    make_crud_cell(
                        lambda _=False, x=r: self._edit_room(x),
                        lambda _=False, x=r: self._del_room(x),
                        self.room_table,
                    ),
                )

    def _render_parts(self, reset: bool) -> None:
        q = self.part_search.text().strip().lower()
        rows = [
            p
            for p in self._participants
            if not q
            or q in str(p.get("name") or "").lower()
            or q in str(p.get("email") or "").lower()
            or q in str(p.get("role_title") or "").lower()
        ]
        self.part_pager.set_total(len(rows), reset_page=reset)
        page = self.part_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    p.get("id"),
                    p.get("name"),
                    p.get("email"),
                    p.get("role_title"),
                    p.get("department"),
                    p.get("organization_name"),
                    p.get("expertise"),
                )
                for p in page
            ),
        )
        if self._rendered_snapshots.get(2) == snap:
            return
        self._rendered_snapshots[2] = snap
        with freeze_table(self.part_table):
            self.part_table.setRowCount(0)
            self.part_table.setRowCount(len(page))
            for i, p in enumerate(page):
                self.part_table.setRowHeight(i, 40)
                exp_full = str(p.get("expertise") or "—")
                self.part_table.setItem(i, 0, self._cell(str(p.get("name") or "")))
                self.part_table.setItem(i, 1, self._cell(str(p.get("email") or "—")))
                self.part_table.setItem(i, 2, self._cell(str(p.get("role_title") or "—")))
                self.part_table.setItem(i, 3, self._cell(str(p.get("department") or "—")))
                self.part_table.setItem(i, 4, self._cell(str(p.get("organization_name") or "—")))
                self.part_table.setItem(i, 5, self._cell(exp_full, tooltip=exp_full))
                self.part_table.setCellWidget(
                    i,
                    6,
                    make_crud_cell(
                        lambda _=False, x=p: self._edit_part(x),
                        lambda _=False, x=p: self._del_part(x),
                        self.part_table,
                    ),
                )

    def _render_meetings(self, reset: bool) -> None:
        q = self.mtg_search.text().strip().lower()
        st_f = str(self.mtg_st_filter.currentData() or "")
        rows = [
            m
            for m in self._meetings
            if (not st_f or m.get("status") == st_f)
            and (not q or q in str(m.get("title") or "").lower() or q in str(m.get("room_name") or "").lower())
        ]
        self.mtg_pager.set_total(len(rows), reset_page=reset)
        page = self.mtg_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    m.get("id"),
                    m.get("title"),
                    m.get("scene_type"),
                    m.get("status"),
                    m.get("organization_name"),
                    m.get("room_name"),
                    m.get("scheduled_start"),
                    m.get("transcript_count"),
                    m.get("action_item_count"),
                )
                for m in page
            ),
        )
        if self._rendered_snapshots.get(3) == snap:
            return
        self._rendered_snapshots[3] = snap
        with freeze_table(self.mtg_table):
            self.mtg_table.setRowCount(0)
            self.mtg_table.setRowCount(len(page))
            for i, m in enumerate(page):
                self.mtg_table.setRowHeight(i, 42)
                mid = int(m["id"])
                org_room = " / ".join(x for x in [m.get("organization_name"), m.get("room_name")] if x) or "—"
                self.mtg_table.setItem(i, 0, self._cell(str(m.get("title") or "")))
                self.mtg_table.setItem(i, 1, self._cell(SCENE_LABELS.get(str(m.get("scene_type")), "")))
                self.mtg_table.setItem(i, 2, self._cell(MEETING_STATUS_LABELS.get(str(m.get("status")), "")))
                self.mtg_table.setItem(i, 3, self._cell(org_room))
                self.mtg_table.setItem(i, 4, self._cell(format_datetime(m.get("scheduled_start"))))
                self.mtg_table.setItem(
                    i,
                    5,
                    self._cell(f"{m.get('transcript_count', 0)}句 / {m.get('action_item_count', 0)}待办"),
                )

                box = QWidget(self.mtg_table)
                box.setObjectName("TableCellWrap")
                bl = QHBoxLayout(box)
                bl.setContentsMargins(4, 2, 4, 2)
                bl.setSpacing(4)
                go = make_cell_button("工作台", box, height=26)
                go.clicked.connect(lambda _=False, x=mid: self.open_meeting_requested.emit(x))
                be = make_cell_icon_button(FIF.EDIT, box, tooltip="编辑")
                be.clicked.connect(lambda _=False, x=mid: self._edit_meeting(x))
                bd = make_cell_icon_button(FIF.DELETE, box, tooltip="删除")
                bd.clicked.connect(lambda _=False, x=mid, t=str(m.get("title") or ""): self._del_meeting(x, t))
                bl.addWidget(go)
                bl.addWidget(be)
                bl.addWidget(bd)
                self.mtg_table.setCellWidget(i, 6, box)

    def _render_minutes(self, reset: bool) -> None:
        q = self.min_search.text().strip().lower()
        st_f = str(self.min_st_filter.currentData() or "")
        rows = [
            m
            for m in self._minutes
            if (not st_f or m.get("status") == st_f)
            and (
                not q
                or q in str(m.get("title") or "").lower()
                or q in str(m.get("meeting_title") or "").lower()
            )
        ]
        self.min_pager.set_total(len(rows), reset_page=reset)
        page = self.min_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    m.get("id"),
                    m.get("meeting_id"),
                    m.get("title"),
                    m.get("meeting_title"),
                    m.get("current_version"),
                    m.get("status"),
                    m.get("updated_at"),
                )
                for m in page
            ),
        )
        if self._rendered_snapshots.get(4) == snap:
            return
        self._rendered_snapshots[4] = snap
        with freeze_table(self.min_table):
            self.min_table.setRowCount(0)
            self.min_table.setRowCount(len(page))
            for i, m in enumerate(page):
                self.min_table.setRowHeight(i, 42)
                self.min_table.setItem(i, 0, self._cell(str(m.get("title") or "")))
                self.min_table.setItem(
                    i, 1, self._cell(str(m.get("meeting_title") or f"会议 #{m.get('meeting_id')}"))
                )
                self.min_table.setItem(i, 2, self._cell(f"v{m.get('current_version', 1)}"))
                self.min_table.setItem(
                    i, 3, self._cell(MINUTES_STATUS_LABELS.get(str(m.get("status")), str(m.get("status"))))
                )
                self.min_table.setItem(i, 4, self._cell(format_datetime(m.get("updated_at"))))
                box = QWidget(self.min_table)
                box.setObjectName("TableCellWrap")
                bl = QHBoxLayout(box)
                bl.setContentsMargins(4, 2, 4, 2)
                bl.setSpacing(4)
                go = make_cell_button("工作台", box, height=26)
                go.clicked.connect(lambda _=False, mid=int(m["meeting_id"]): self.open_meeting_requested.emit(mid))
                rev = make_cell_button("编辑", box, height=26)
                rev.clicked.connect(lambda _=False, x=m: self._review_minutes(x))
                arch = make_cell_button("入库", box, height=26)
                arch.clicked.connect(lambda _=False, mid=int(m["meeting_id"]): self._archive_minutes(mid))
                bd = make_cell_icon_button(FIF.DELETE, box, tooltip="删除")
                bd.clicked.connect(lambda _=False, x=m: self._del_minutes(x))
                bl.addWidget(go)
                bl.addWidget(rev)
                bl.addWidget(arch)
                bl.addWidget(bd)
                self.min_table.setCellWidget(i, 5, box)

    def _render_actions(self, reset: bool) -> None:
        q = self.act_search.text().strip().lower()
        st_f = str(self.act_st_filter.currentData() or "")
        prio_f = str(self.act_prio_filter.currentData() or "")
        rows = [
            a
            for a in self._actions
            if (not st_f or a.get("status") == st_f)
            and (not prio_f or a.get("priority") == prio_f)
            and (
                not q
                or q in str(a.get("title") or "").lower()
                or q in str(a.get("assignee_name") or "").lower()
            )
        ]
        self.act_pager.set_total(len(rows), reset_page=reset)
        page = self.act_pager.slice_items(rows)
        snap = (
            isDarkTheme(),
            tuple(
                (
                    a.get("id"),
                    a.get("title"),
                    a.get("meeting_title"),
                    a.get("meeting_id"),
                    a.get("assignee_name"),
                    a.get("priority"),
                    a.get("status"),
                    a.get("due_date"),
                )
                for a in page
            ),
        )
        if self._rendered_snapshots.get(5) == snap:
            return
        self._rendered_snapshots[5] = snap
        self._action_checks = []
        with freeze_table(self.act_table):
            self.act_table.setRowCount(0)
            self.act_table.setRowCount(len(page))
            for i, a in enumerate(page):
                self.act_table.setRowHeight(i, 40)
                aid = int(a["id"])
                cb = QWidget(self.act_table)
                cb.setObjectName("TableCellWrap")
                chk = make_cell_checkbox(cb)
                cl = QHBoxLayout(cb)
                cl.setContentsMargins(8, 0, 0, 0)
                cl.addWidget(chk)
                self._action_checks.append((aid, chk))
                self.act_table.setCellWidget(i, 0, cb)
                self.act_table.setItem(i, 1, QTableWidgetItem(str(a.get("title") or "")))
                self.act_table.setItem(
                    i, 2, QTableWidgetItem(str(a.get("meeting_title") or f"会议 #{a.get('meeting_id')}"))
                )
                self.act_table.setItem(i, 3, QTableWidgetItem(str(a.get("assignee_name") or "未指派")))
                self.act_table.setItem(i, 4, QTableWidgetItem(PRIORITY_LABELS.get(str(a.get("priority")), "")))
                self.act_table.setItem(i, 5, QTableWidgetItem(ACTION_STATUS_LABELS.get(str(a.get("status")), "")))
                self.act_table.setItem(i, 6, QTableWidgetItem(str(a.get("due_date") or "—")))
                self.act_table.setCellWidget(
                    i,
                    7,
                    make_crud_cell(
                        lambda _=False, x=a: self._edit_action(x),
                        lambda _=False, x=a: self._del_action(x),
                        self.act_table,
                    ),
                )

    @staticmethod
    def _crud_btns(on_edit, on_del) -> QWidget:
        return make_crud_cell(on_edit, on_del)

    # ---- CRUD Handlers ----
    def _edit_org(self, org: dict[str, Any] | None) -> None:
        dlg = _OrgEditDialog(self._orgs, org=org, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_organization if org else self._client.create_organization
        args = (int(org["id"]), dlg.get_payload()) if org else (dlg.get_payload(),)
        self._workers.run(
            fn,
            *args,
            on_ok=lambda _: (toast_success(self, "组织信息已保存"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _del_org(self, org: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除组织", f"确定删除组织“{org.get('name')}”吗？", yes_text="删除"):
            self._workers.run(
                self._client.delete_organization,
                int(org["id"]),
                on_ok=lambda _: (toast_success(self, "已删除组织"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _edit_room(self, room: dict[str, Any] | None) -> None:
        dlg = _RoomEditDialog(self._orgs, room=room, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_room if room else self._client.create_room
        args = (int(room["id"]), dlg.get_payload()) if room else (dlg.get_payload(),)
        self._workers.run(
            fn,
            *args,
            on_ok=lambda _: (toast_success(self, "会议室信息已保存"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _del_room(self, room: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除会议室", f"确定删除会议室“{room.get('name')}”吗？", yes_text="删除"):
            self._workers.run(
                self._client.delete_room,
                int(room["id"]),
                on_ok=lambda _: (toast_success(self, "已删除会议室"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _edit_part(self, p: dict[str, Any] | None) -> None:
        dlg = _ParticipantEditDialog(self._orgs, p=p, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_participant if p else self._client.create_participant
        args = (int(p["id"]), dlg.get_payload()) if p else (dlg.get_payload(),)
        self._workers.run(
            fn,
            *args,
            on_ok=lambda _: (toast_success(self, "参会人已保存"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _del_part(self, p: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除参会人", f"确定删除参会人“{p.get('name')}”吗？", yes_text="删除"):
            self._workers.run(
                self._client.delete_participant,
                int(p["id"]),
                on_ok=lambda _: (toast_success(self, "已删除参会人"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _import_participants_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择参会人 CSV 文件", "", "CSV 文件 (*.csv);;所有文件 (*)"
        )
        if not path:
            return
        file_path = Path(path)
        try:
            raw = file_path.read_bytes()
        except Exception as exc:
            toast_error(self, "读取文件失败", str(exc))
            return
        default_org = int(self._orgs[0]["id"]) if self._orgs else None
        self._workers.run(
            self._client.import_participants_csv,
            file_path.name,
            raw,
            default_org,
            on_ok=lambda r: (
                toast_success(
                    self,
                    "参会人 CSV 导入完成",
                    f"新增 {r.get('created', 0)} 人，更新 {r.get('updated', 0)} 人，跳过 {r.get('skipped', 0)} 行",
                ),
                self.refresh_data(),
            ),
            on_err=lambda e: toast_error(self, "导入失败", format_error(e)),
        )

    def _edit_meeting(self, meeting_id: int | None) -> None:
        def _open(meeting_obj: dict[str, Any] | None) -> None:
            dlg = MeetingEditDialog(
                self._client,
                orgs=self._orgs,
                rooms=self._rooms,
                participants=self._participants,
                templates=self._templates,
                settings=self._settings,
                meeting=meeting_obj,
                parent=self.window(),
            )
            if dlg.exec():
                payload, _ = dlg.get_payload()
                self._submit_meeting_save(meeting_id, payload)

        if meeting_id is not None:
            self._workers.run(self._client.get_meeting, meeting_id, on_ok=_open)
        else:
            _open(None)

    def _submit_meeting_save(self, meeting_id: int | None, payload: dict[str, Any]) -> None:
        fn = self._client.update_meeting if meeting_id is not None else self._client.create_meeting
        args = (meeting_id, payload) if meeting_id is not None else (payload,)

        def _err(exc: Any) -> None:
            if isinstance(exc, ApiError) and exc.status_code == 409 and not payload.get("force_schedule"):
                if confirm_dialog(
                    self, "会议室排期冲突", f"{exc}\n\n是否强制覆盖冲突并保存？", yes_text="强制保存"
                ):
                    retry = dict(payload)
                    retry["force_schedule"] = True
                    self._submit_meeting_save(meeting_id, retry)
                    return
            toast_error(self, "保存会议失败", format_error(exc))

        self._workers.run(
            fn,
            *args,
            on_ok=lambda _: (toast_success(self, "会议已保存"), self.refresh_data()),
            on_err=_err,
        )

    def _del_meeting(self, mid: int, title: str) -> None:
        if self.delete_guard is not None and not self.delete_guard(mid):
            return
        if confirm_dialog(self, "删除会议", f"确定删除会议“{title}”吗？", yes_text="删除"):

            def _deleted(_: Any) -> None:
                toast_success(self, "已删除会议")
                self.meeting_deleted.emit(int(mid))
                self.refresh_data()

            self._workers.run(
                self._client.delete_meeting,
                mid,
                on_ok=_deleted,
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _create_minutes(self) -> None:
        existing_mids = {int(doc["meeting_id"]) for doc in self._minutes if doc.get("meeting_id") is not None}
        available = [m for m in self._meetings if int(m["id"]) not in existing_mids]
        if not available:
            toast_info(self, "所有会议均已有纪要文档", "如需修改请直接点击对应行的「编辑」按钮。")
            return
        dlg = _MinutesReviewDialog(None, self.window(), meetings=available)
        if dlg.exec():
            self._workers.run(
                self._client.create_admin_minutes,
                dlg.get_payload(),
                on_ok=lambda _: (toast_success(self, "会议纪要已创建"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "创建纪要失败", format_error(e)),
            )

    def _review_minutes(self, doc: dict[str, Any]) -> None:
        dlg = _MinutesReviewDialog(doc, self.window())
        if dlg.exec():
            self._workers.run(
                self._client.update_admin_minutes,
                int(doc["id"]),
                dlg.get_payload(),
                on_ok=lambda _: (toast_success(self, "纪要已保存更新"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "更新失败", format_error(e)),
            )

    def _archive_minutes(self, meeting_id: int) -> None:
        self._workers.run(
            self._client.archive_minutes_to_knowledge,
            meeting_id,
            on_ok=lambda _: toast_success(self, "已固化为知识库文档"),
            on_err=lambda e: toast_error(self, "归档失败", format_error(e)),
        )

    def _del_minutes(self, doc: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除纪要", f"确定删除纪要“{doc.get('title')}”吗？", yes_text="删除"):
            self._workers.run(
                self._client.delete_admin_minutes,
                int(doc["id"]),
                on_ok=lambda _: (toast_success(self, "已删除纪要"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _edit_action(self, item: dict[str, Any] | None) -> None:
        if not self._meetings:
            toast_warning(self, "请先创建至少一场会议")
            return
        dlg = _AdminActionEditDialog(self._meetings, item=item, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_action_item if item else self._client.create_action_item
        args = (int(item["id"]), dlg.get_payload()) if item else (dlg.get_payload(),)
        self._workers.run(
            fn,
            *args,
            on_ok=lambda _: (toast_success(self, "待办已保存"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _del_action(self, item: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除待办", f"确定删除待办“{item.get('title')}”吗？", yes_text="删除"):
            self._workers.run(
                self._client.delete_action_item,
                int(item["id"]),
                on_ok=lambda _: (toast_success(self, "已删除待办"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
            )

    def _batch_actions(self, target_status: str) -> None:
        ids = [aid for aid, chk in self._action_checks if chk.isChecked()]
        if not ids:
            toast_info(self, "请先勾选待办事项")
            return
        self._workers.run(
            self._client.batch_confirm_action_items,
            ids,
            target_status,
            pending_only=target_status == "confirmed",
            on_ok=lambda r: (
                toast_success(self, f"已批量更新 {r.get('updated_count', len(ids))} 项待办"),
                self.refresh_data(),
            ),
            on_err=lambda e: toast_error(self, "批量操作失败", format_error(e)),
        )

    def _export_actions_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "导出待办事项 CSV", "action_items.csv", "CSV 文件 (*.csv)"
        )
        if not path:
            return
        st_f = str(self.act_st_filter.currentData() or "") or None
        prio_f = str(self.act_prio_filter.currentData() or "") or None

        def _save(raw: bytes) -> None:
            Path(path).write_bytes(raw)
            toast_success(self, "待办事项已导出", path)

        self._workers.run(
            lambda: self._client.export_action_items_csv(status=st_f, priority=prio_f),
            on_ok=_save,
            on_err=lambda e: toast_error(self, "导出 CSV 失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

"""Meetings Lobby (会议大厅) — KPI Ledger, Scene/Status Filters, High-Density Fluent Table & CRUD."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    CaptionLabel,
    ComboBox,
    DropDownPushButton,
    FluentIcon as FIF,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SearchLineEdit,
    SegmentedWidget,
    TableWidget,
    TitleLabel,
    isDarkTheme,
)

from qt_frontend.api_client import ApiError, BackendClient, run_parallel
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.meeting_flow import asr_available, sample_recording
from qt_frontend.theme import (
    LANG_LABELS,
    MEETING_STATUS_LABELS,
    SCENE_LABELS,
    format_datetime,
    format_seconds,
    make_tag,
)
from qt_frontend.ui_utils import (
    MetricLedger,
    PaginationBar,
    WorkerPool,
    confirm_dialog,
    format_error,
    freeze_table,
    make_cell_button,
    make_cell_icon_button,
    refresh_cell_icon_button,
    toast_error,
    toast_success,
    toast_warning,
)


class MeetingsInterface(QWidget):
    """Primary native Fluent Meetings Lobby."""

    meeting_selected = pyqtSignal(int)
    sample_requested = pyqtSignal(str)
    meeting_deleted = pyqtSignal(int)
    open_settings_requested = pyqtSignal()

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("meetingsInterface")
        self._client = client
        self._workers = WorkerPool()
        self.delete_guard: Callable[[int], bool] | None = None
        self._meetings: list[dict[str, Any]] = []
        self._scene_filter = ""
        self._status_filter = ""
        self._fetch_id = 0
        self._settings: dict[str, Any] = {}
        self._loaded_once = False
        self._loaded_mutation_seq: int | None = None
        self._last_loaded_at = 0.0
        self._in_flight_mutation_seq: int | None = None
        self._last_render_snapshot: Any = None
        self._meeting_rows: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        # Top header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("会议中心", self))
        t_col.addWidget(
            CaptionLabel(
                "管理全部会议，双击或点击「进入」打开会议工作台完成转写、纪要、双语与待办流程。",
                self,
            )
        )
        hdr.addLayout(t_col, 1)

        # Compact dropdown for optional sample runs (no bulky banner)
        self.sample_menu_btn = DropDownPushButton(FIF.PLAY, "快速体验", self)
        sample_menu = RoundMenu(parent=self.sample_menu_btn)
        self._sample_text_action = Action(FIF.DOCUMENT, "用示例文字体验", sample_menu)
        self._sample_text_action.triggered.connect(lambda: self.sample_requested.emit("text"))
        self._sample_audio_action = Action(FIF.MICROPHONE, "识别示例录音 (25秒)", sample_menu)
        self._sample_audio_action.triggered.connect(lambda: self.sample_requested.emit("audio"))
        self._sample_audio_action.setEnabled(False)
        sample_menu.addAction(self._sample_text_action)
        sample_menu.addAction(self._sample_audio_action)
        self.sample_menu_btn.setMenu(sample_menu)

        # Compatibility handles used by automated self-checks (demo_check.py)
        self.sample_text_btn = PushButton(FIF.DOCUMENT, "用示例文字体验", self)
        self.sample_text_btn.clicked.connect(lambda: self.sample_requested.emit("text"))
        self.sample_text_btn.hide()
        self.sample_audio_btn = PrimaryPushButton(FIF.PLAY, "识别示例录音", self)
        self.sample_audio_btn.clicked.connect(lambda: self.sample_requested.emit("audio"))
        self.sample_audio_btn.setEnabled(False)
        self.sample_audio_btn.hide()

        self.refresh_btn = PushButton(FIF.SYNC, "刷新", self)
        self.refresh_btn.clicked.connect(self.refresh_data)
        self.new_btn = PrimaryPushButton(FIF.ADD, "新建会议", self)
        self.new_btn.clicked.connect(self.open_create_dialog)
        hdr.addWidget(self.sample_menu_btn)
        hdr.addWidget(self.refresh_btn)
        hdr.addWidget(self.new_btn)
        root.addLayout(hdr)

        # Unified 4-cell KPI ledger
        self.ledger = MetricLedger(
            [
                ("meetings", "会议总数"),
                ("minutes", "已生成纪要"),
                ("pending", "待确认事项"),
                ("knowledge", "知识库文档"),
            ],
            self, compact=True,
        )
        root.addWidget(self.ledger)

        # Filter bar
        filt = QHBoxLayout()
        filt.setSpacing(10)

        self.scene_seg = SegmentedWidget(self)
        self.scene_seg.addItem("all", "全部场景", lambda: self._set_scene(""))
        self.scene_seg.addItem("meeting", "项目会议", lambda: self._set_scene("meeting"))
        self.scene_seg.addItem("classroom", "课程培训", lambda: self._set_scene("classroom"))
        self.scene_seg.addItem("interview", "客户访谈", lambda: self._set_scene("interview"))
        self.scene_seg.setCurrentItem("all")

        self.status_combo = ComboBox(self)
        self.status_combo.addItem("全部状态", userData="")
        for code, lbl in MEETING_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)
        self.status_combo.setFixedWidth(128)
        self.status_combo.currentIndexChanged.connect(self._on_status_changed)

        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("搜索会议标题、主持人或会议室…")
        self.search_edit.setMaximumWidth(280)
        self.search_edit.setMinimumWidth(170)
        self.search_edit.textChanged.connect(self._apply_table_filter)

        filt.addWidget(self.scene_seg)
        filt.addWidget(self.status_combo)
        filt.addStretch(1)
        filt.addWidget(self.search_edit)
        root.addLayout(filt)

        # High-density Fluent Table
        self.table = TableWidget(self)
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["会议标题", "场景", "状态", "语种", "组织 / 会议室", "会议时间", "会议进度", "操作"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(10)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.cellDoubleClicked.connect(self._on_row_double_clicked)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 88)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 78)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(3, 104)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(4, 168)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 140)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(6, 146)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(7, 144)
        root.addWidget(self.table, 1)
        self.no_result = CaptionLabel("", self)
        self.no_result.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.no_result.hide()
        root.addWidget(self.no_result)

        self.pagination = PaginationBar(page_size=15, parent=self)
        self.pagination.page_changed.connect(lambda _: self._render_page())
        root.addWidget(self.pagination)

        self._filtered: list[dict[str, Any]] = []

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Hide secondary columns on compact windows so title and primary actions stay visible.
        if hasattr(self, "table"):
            self.table.setColumnHidden(4, self.width() < 1330)
            self.table.setColumnHidden(3, self.width() < 1140)
            self.table.setColumnHidden(1, self.width() < 945)
            self.table.setColumnHidden(5, self.width() < 850)
            self.ledger.setVisible(self.height() >= 600)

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

    def apply_settings(self, settings: dict[str, Any]) -> None:
        self._settings = dict(settings or {})
        ready = asr_available(self._settings) and sample_recording().is_file()
        self.sample_audio_btn.setEnabled(ready)
        self._sample_audio_action.setEnabled(ready)
        self.sample_audio_btn.setToolTip(
            "用当前配置的语音识别服务处理 25 秒示例录音"
            if ready
            else "请先在左侧「模型与设置」接入豆包语音或 OpenAI 语音服务"
        )

    def refresh_data(self) -> None:
        self.refresh_btn.setEnabled(False)
        self._fetch_id += 1
        request_id = self._fetch_id
        req_seq = self._client.mutation_seq
        self._in_flight_mutation_seq = req_seq
        scene, status = self._scene_filter, self._status_filter

        def _fetch():
            return run_parallel(
                self._client.get_dashboard,
                lambda: self._client.list_meetings(
                    scene_type=scene or None,
                    status=status or None,
                ),
                self._client.get_settings,
            )

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            self._loaded_once = True
            self._loaded_mutation_seq = req_seq
            self._last_loaded_at = time.monotonic()
            dash, meetings, settings = res
            self.apply_settings(settings)
            total_m = int(dash.get("meetings", 0) or 0)
            total_min = int(dash.get("minutes", 0) or 0)
            cov = int(round((total_min / total_m) * 100)) if total_m > 0 else 0
            self.ledger.set_metric("meetings", total_m, sub="多场景统一管理")
            self.ledger.set_metric("minutes", total_min, sub=f"纪要覆盖率 {cov}%")
            self.ledger.set_metric(
                "pending",
                dash.get("pending_action_items", 0),
                sub=f"共 {dash.get('action_items', 0)} 项待办",
            )
            self.ledger.set_metric(
                "knowledge",
                dash.get("knowledge_documents", 0),
                sub=f"术语 {dash.get('glossary_terms', 0)} · 模板 {dash.get('templates', 0)}",
            )
            self._meetings = meetings
            self._apply_table_filter()

        def _err(e) -> None:
            if request_id != self._fetch_id:
                return
            toast_error(self, "加载会议列表失败", format_error(e))

        def _done() -> None:
            if request_id == self._fetch_id:
                self._in_flight_mutation_seq = None
                self.refresh_btn.setEnabled(True)

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=_err,
            on_finally=_done,
        )

    def _set_scene(self, scene: str) -> None:
        self._scene_filter = scene
        self.refresh_data()

    def _on_status_changed(self) -> None:
        self._status_filter = str(self.status_combo.currentData() or "")
        self.refresh_data()

    def _apply_table_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        if not q:
            self._filtered = list(self._meetings)
        else:
            self._filtered = [
                m
                for m in self._meetings
                if q in str(m.get("title") or "").lower()
                or q in str(m.get("host_name") or "").lower()
                or q in str(m.get("room_name") or "").lower()
                or q in str(m.get("organization_name") or "").lower()
            ]
        self.pagination.set_total(len(self._filtered), reset_page=True)
        self._render_page()

    def _render_page(self) -> None:
        rows = self.pagination.slice_items(self._filtered)
        self.no_result.setText("没有匹配的会议，请调整筛选条件。" if self._meetings or self._scene_filter or self._status_filter
                               else "还没有会议。可以新建会议，也可以用上方示例开始。")
        self.no_result.setVisible(not rows)
        snapshot = (
            isDarkTheme(),
            tuple(
                (
                    m.get("id"), m.get("title"), m.get("scene_type"), m.get("status"),
                    m.get("language"), m.get("target_language"), m.get("organization_name"),
                    m.get("room_name"), m.get("host_name"), m.get("scheduled_start"),
                    m.get("created_at"), m.get("transcript_count"), m.get("action_item_count"),
                    m.get("has_minutes"), m.get("audio_file_path"), m.get("audio_duration_sec"),
                )
                for m in rows
            ),
        )
        if snapshot == self._last_render_snapshot:
            return
        self._last_render_snapshot = snapshot
        # Keep a small reusable row pool. Search and paging then only patch text
        # and tags instead of destroying/recreating ~5 widgets on every keystroke.
        with freeze_table(self.table):
            self.table.clearSelection()
            for idx, m in enumerate(rows):
                self.table.setRowHeight(idx, 48)
                mid = int(m["id"])
                row = self._ensure_meeting_row(idx)

                row["title"].setText(str(m.get("title") or ""))
                row["title"].setData(Qt.ItemDataRole.UserRole, mid)
                row["title"].setToolTip(
                    str(m.get("title") or "") + (f"\n主持人：{m['host_name']}" if m.get("host_name") else "")
                )

                scene = str(m.get("scene_type") or "meeting")
                self._set_row_tag(
                    row["scene"],
                    SCENE_LABELS.get(scene, scene),
                    "accent" if scene == "meeting" else "neutral",
                )

                st = str(m.get("status") or "scheduled")
                tone = {"completed": "success", "in_progress": "accent", "archived": "neutral"}.get(st, "warning")
                self._set_row_tag(row["status"], MEETING_STATUS_LABELS.get(st, st), tone)

                src_code = str(m.get("language") or "zh").upper()
                tgt_code = str(m.get("target_language") or "en").upper()
                row["language"].setText(f"{src_code} → {tgt_code}")

                org_room = " / ".join(x for x in [m.get("organization_name"), m.get("room_name")] if x) or "未指定"
                row["org_room"].setText(org_room)

                row["time"].setText(format_datetime(m.get("scheduled_start") or m.get("created_at")))
                row["time"].setToolTip("排期时间" if m.get("scheduled_start") else "创建时间")

                t_cnt = int(m.get("transcript_count") or 0)
                a_cnt = int(m.get("action_item_count") or 0)
                has_min = "有纪要" if m.get("has_minutes") else "无纪要"
                dur = format_seconds(m.get("audio_duration_sec")) if m.get("audio_file_path") else ""
                meta = f"{t_cnt} 句 · {has_min} · {a_cnt} 待办" + (f" · {dur}" if dur else "")
                progress = f"已生成 · {a_cnt} 项" if m.get("has_minutes") else (
                    f"转写 {t_cnt} 句" if t_cnt else ("已存录音" if m.get("audio_file_path") else "待录入")
                )
                row["progress"].setText(progress)
                row["progress"].setToolTip(meta)
                row["open_btn"].setProperty("meeting_id", mid)
                row["edit_btn"].setProperty("meeting_id", mid)
                row["del_btn"].setProperty("meeting_id", mid)
                row["del_btn"].setProperty("meeting_title", str(m.get("title") or ""))
                self.table.setRowHidden(idx, False)
            for idx in range(len(rows), len(self._meeting_rows)):
                self.table.setRowHidden(idx, True)

    def _ensure_meeting_row(self, idx: int) -> dict[str, Any]:
        while len(self._meeting_rows) <= idx:
            row_idx = len(self._meeting_rows)
            self.table.insertRow(row_idx)
            title = QTableWidgetItem()
            language = QTableWidgetItem()
            language.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            scene = make_tag("", "neutral")
            status = make_tag("", "neutral")
            act = QWidget(self.table)
            act.setObjectName("TableCellWrap")
            act_lay = QHBoxLayout(act)
            act_lay.setContentsMargins(6, 4, 6, 4)
            act_lay.setSpacing(4)
            open_btn = make_cell_button("进入", act, height=28)
            edit_btn = make_cell_icon_button(FIF.EDIT, act, tooltip="编辑会议信息")
            del_btn = make_cell_icon_button(FIF.DELETE, act, tooltip="删除会议")
            open_btn.clicked.connect(
                lambda _=False, b=open_btn: self.meeting_selected.emit(int(b.property("meeting_id")))
            )
            edit_btn.clicked.connect(
                lambda _=False, b=edit_btn: self.open_edit_dialog(int(b.property("meeting_id")))
            )
            del_btn.clicked.connect(
                lambda _=False, b=del_btn: self._delete_meeting(
                    int(b.property("meeting_id")),
                    str(b.property("meeting_title") or ""),
                )
            )
            act_lay.addWidget(open_btn)
            act_lay.addWidget(edit_btn)
            act_lay.addWidget(del_btn)

            row = {
                "title": title,
                "scene": scene,
                "status": status,
                "language": language,
                "org_room": QTableWidgetItem(),
                "time": QTableWidgetItem(),
                "progress": QTableWidgetItem(),
                "open_btn": open_btn,
                "edit_btn": edit_btn,
                "del_btn": del_btn,
            }
            self.table.setItem(row_idx, 0, title)
            self.table.setCellWidget(row_idx, 1, self._wrap_cell(scene))
            self.table.setCellWidget(row_idx, 2, self._wrap_cell(status))
            self.table.setItem(row_idx, 3, language)
            self.table.setItem(row_idx, 4, row["org_room"])
            self.table.setItem(row_idx, 5, row["time"])
            self.table.setItem(row_idx, 6, row["progress"])
            self.table.setCellWidget(row_idx, 7, act)
            self._meeting_rows.append(row)
        return self._meeting_rows[idx]

    @staticmethod
    def _set_row_tag(label: QWidget, text: str, tone: str) -> None:
        if label.text() != text:
            label.setText(text)
        if label.property("tagTone") != tone:
            label.setProperty("tagTone", tone)
            label.style().unpolish(label)
            label.style().polish(label)
            label.update()

    def reapply_theme(self) -> None:
        self._last_render_snapshot = None
        for row in self._meeting_rows:
            refresh_cell_icon_button(row["edit_btn"])
            refresh_cell_icon_button(row["del_btn"])
        if self._filtered:
            self._render_page()

    @staticmethod
    def _wrap_cell(widget: QWidget) -> QWidget:
        box = QWidget()
        box.setObjectName("TableCellWrap")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(widget)
        return box

    def _on_row_double_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            mid = item.data(Qt.ItemDataRole.UserRole)
            if mid is not None:
                self.meeting_selected.emit(int(mid))

    def _load_dialog_lookups(self, meeting_id: int | None, on_ready) -> None:
        def _fetch():
            calls = [
                self._client.list_organizations,
                self._client.list_rooms,
                self._client.list_participants,
                self._client.list_templates,
                self._client.get_settings,
            ]
            if meeting_id is not None:
                calls.append(lambda: self._client.get_meeting(meeting_id))
            results = run_parallel(*calls)
            if meeting_id is None:
                results.append(None)
            return results

        self._workers.run(
            _fetch,
            on_ok=on_ready,
            on_err=lambda e: toast_error(self, "加载表单选项失败", format_error(e)),
        )

    def open_create_dialog(self) -> None:
        def _ready(data) -> None:
            orgs, rooms, parts, tpls, settings, _ = data
            dlg = MeetingEditDialog(
                self._client,
                orgs=orgs,
                rooms=rooms,
                participants=parts,
                templates=tpls,
                settings=settings,
                meeting=None,
                parent=self.window(),
            )
            if dlg.exec():
                payload, _pids = dlg.get_payload()
                self._submit_create(payload)

        self._load_dialog_lookups(None, _ready)

    def _submit_create(self, payload: dict[str, Any]) -> None:
        def _ok(created: dict[str, Any]) -> None:
            toast_success(self, "会议已创建", str(created.get("title") or ""))
            self.refresh_data()
            if created.get("id"):
                self.meeting_selected.emit(int(created["id"]))

        def _err(exc: Any) -> None:
            if isinstance(exc, ApiError) and exc.status_code == 409 and not payload.get("force_schedule"):
                if confirm_dialog(
                    self,
                    "会议室排期冲突",
                    f"{exc}\n\n是否强制覆盖冲突并继续创建该会议？",
                    yes_text="强制创建",
                ):
                    retry = dict(payload)
                    retry["force_schedule"] = True
                    self._submit_create(retry)
                    return
            toast_error(self, "创建会议失败", format_error(exc))

        self._workers.run(self._client.create_meeting, payload, on_ok=_ok, on_err=_err)

    def open_edit_dialog(self, meeting_id: int) -> None:
        def _ready(data) -> None:
            orgs, rooms, parts, tpls, settings, meeting = data
            dlg = MeetingEditDialog(
                self._client,
                orgs=orgs,
                rooms=rooms,
                participants=parts,
                templates=tpls,
                settings=settings,
                meeting=meeting,
                parent=self.window(),
            )
            if dlg.exec():
                payload, _pids = dlg.get_payload()
                self._submit_update(meeting_id, payload)

        self._load_dialog_lookups(meeting_id, _ready)

    def _submit_update(self, meeting_id: int, payload: dict[str, Any]) -> None:
        def _ok(_res: dict[str, Any]) -> None:
            toast_success(self, "会议信息已更新")
            self.refresh_data()

        def _err(exc: Any) -> None:
            if isinstance(exc, ApiError) and exc.status_code == 409 and not payload.get("force_schedule"):
                if confirm_dialog(
                    self,
                    "会议室排期冲突",
                    f"{exc}\n\n是否强制覆盖冲突并保存修改？",
                    yes_text="强制保存",
                ):
                    retry = dict(payload)
                    retry["force_schedule"] = True
                    self._submit_update(meeting_id, retry)
                    return
            toast_error(self, "更新会议失败", format_error(exc))

        self._workers.run(self._client.update_meeting, meeting_id, payload, on_ok=_ok, on_err=_err)

    def _delete_meeting(self, meeting_id: int, title: str) -> None:
        if self.delete_guard is not None and not self.delete_guard(meeting_id):
            return
        if not confirm_dialog(
            self,
            "删除会议",
            f"确定要删除会议“{title}”及其所有转写、纪要和待办记录吗？此操作不可撤销。",
            yes_text="删除",
        ):
            return

        def _deleted(_: Any) -> None:
            toast_success(self, "已删除会议", title)
            self.meeting_deleted.emit(int(meeting_id))
            self.refresh_data()

        self._workers.run(
            self._client.delete_meeting,
            meeting_id,
            on_ok=_deleted,
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

"""Meetings Lobby (会议大厅) — KPI Ledger, Scene/Status Filters, High-Density Fluent Table & CRUD."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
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
    StrongBodyLabel,
    TableWidget,
    TitleLabel,
    TransparentToolButton,
)

from qt_frontend.api_client import ApiError, BackendClient
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.meeting_flow import asr_available, engine_description, sample_recording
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
    toast_error,
    toast_success,
    toast_warning,
)


class MeetingsInterface(QWidget):
    """Primary native Fluent Meetings Lobby."""

    meeting_selected = pyqtSignal(int)
    sample_requested = pyqtSignal(str)

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("meetingsInterface")
        self._client = client
        self._workers = WorkerPool()
        self._meetings: list[dict[str, Any]] = []
        self._scene_filter = ""
        self._status_filter = ""
        self._fetch_id = 0
        self._settings: dict[str, Any] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        # Top header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(TitleLabel("会议大厅", self))
        self.engine_label = CaptionLabel("正在检查语音与翻译配置…", self)
        title_col.addWidget(self.engine_label)
        hdr.addLayout(title_col, 1)

        self.refresh_btn = PushButton(FIF.SYNC, "刷新", self)
        self.refresh_btn.clicked.connect(self.refresh_data)
        self.new_btn = PrimaryPushButton(FIF.ADD, "新建会议", self)
        self.new_btn.clicked.connect(self.open_create_dialog)
        hdr.addWidget(self.refresh_btn)
        hdr.addWidget(self.new_btn)
        root.addLayout(hdr)

        example = QFrame(self)
        example.setObjectName("StartExample")
        row = QHBoxLayout(example)
        row.setContentsMargins(18, 14, 18, 14)
        row.setSpacing(10)
        copy = QVBoxLayout()
        copy.setSpacing(5)
        copy.addWidget(StrongBodyLabel("试一场会议  ·  双语字幕课堂测试", example))
        self.example_note = CaptionLabel("用 20 秒合成录音或示例文字新建会议，体验从转写到确认待办的流程。", example)
        self.example_note.setWordWrap(True)
        copy.addWidget(self.example_note)
        row.addLayout(copy, 1)
        self.sample_text_btn = PushButton(FIF.DOCUMENT, "用示例文字", example)
        self.sample_audio_btn = PrimaryPushButton(FIF.PLAY, "识别示例录音", example)
        self.sample_text_btn.clicked.connect(lambda: self.sample_requested.emit("text"))
        self.sample_audio_btn.clicked.connect(lambda: self.sample_requested.emit("audio"))
        self.sample_audio_btn.setEnabled(False)
        row.addWidget(self.sample_text_btn)
        row.addWidget(self.sample_audio_btn)
        root.addWidget(example)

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
        self.scene_seg.addItem("classroom", "高校课堂", lambda: self._set_scene("classroom"))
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
        self.table.setColumnWidth(3, 88)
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
        # Keep the title and the entry button in view on classroom projectors.
        if hasattr(self, "table"):
            self.table.setColumnHidden(4, self.width() < 1330)
            self.table.setColumnHidden(3, self.width() < 1140)
            self.table.setColumnHidden(1, self.width() < 945)
            self.table.setColumnHidden(5, self.width() < 850)
            self.ledger.setVisible(self.height() >= 600)

    def refresh_data(self) -> None:
        self.refresh_btn.setEnabled(False)
        self._fetch_id += 1
        request_id = self._fetch_id
        scene, status = self._scene_filter, self._status_filter

        def _fetch():
            dash = self._client.get_dashboard()
            meetings = self._client.list_meetings(
                scene_type=scene or None,
                status=status or None,
            )
            return dash, meetings, self._client.get_settings()

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            dash, meetings, self._settings = res
            self.engine_label.setText(engine_description(self._settings))
            ready = asr_available(self._settings) and sample_recording().is_file()
            self.sample_audio_btn.setEnabled(ready)
            self.sample_audio_btn.setToolTip("用当前识别服务处理 20 秒合成录音" if ready else "需要示例录音和可用的语音识别服务")
            self.example_note.setText(
                "用 20 秒合成录音或示例文字新建会议。按 F1 查看操作和讲解示例。"
                if ready else "语音识别或示例音频不可用。用示例文字可直接体验纪要生成和待办确认。"
            )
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

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "加载会议列表失败", format_error(e)),
            on_finally=lambda: self.refresh_btn.setEnabled(True),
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
        # Reset to 0 rows first so Qt cleanly destroys previous cellWidgets (prevents ghost badges on theme switch)
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for idx, m in enumerate(rows):
            self.table.setRowHeight(idx, 48)
            mid = int(m["id"])

            title_item = QTableWidgetItem(str(m.get("title") or ""))
            title_item.setData(Qt.ItemDataRole.UserRole, mid)
            title_item.setToolTip(
                str(m.get("title") or "") + (f"\n主持人：{m['host_name']}" if m.get("host_name") else "")
            )
            self.table.setItem(idx, 0, title_item)

            scene = str(m.get("scene_type") or "meeting")
            self.table.setCellWidget(
                idx, 1, self._wrap_cell(make_tag(SCENE_LABELS.get(scene, scene), "accent" if scene == "meeting" else "neutral"))
            )

            st = str(m.get("status") or "scheduled")
            tone = {"completed": "success", "in_progress": "accent", "archived": "neutral"}.get(st, "warning")
            self.table.setCellWidget(idx, 2, self._wrap_cell(make_tag(MEETING_STATUS_LABELS.get(st, st), tone)))

            src_code = str(m.get("language") or "zh").upper()
            tgt_code = str(m.get("target_language") or "en").upper()
            lang_item = QTableWidgetItem(f"{src_code} → {tgt_code}")
            lang_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(idx, 3, lang_item)

            org_room = " / ".join(x for x in [m.get("organization_name"), m.get("room_name")] if x) or "未指定"
            self.table.setItem(idx, 4, QTableWidgetItem(org_room))

            time_item = QTableWidgetItem(format_datetime(m.get("scheduled_start") or m.get("created_at")))
            time_item.setToolTip("排期时间" if m.get("scheduled_start") else "创建时间")
            self.table.setItem(idx, 5, time_item)

            t_cnt = int(m.get("transcript_count") or 0)
            a_cnt = int(m.get("action_item_count") or 0)
            has_min = "有纪要" if m.get("has_minutes") else "无纪要"
            dur = format_seconds(m.get("audio_duration_sec")) if m.get("audio_file_path") else ""
            meta = f"{t_cnt} 句 · {has_min} · {a_cnt} 待办" + (f" · {dur}" if dur else "")
            progress = f"已生成 · {a_cnt} 项" if m.get("has_minutes") else (
                f"转写 {t_cnt} 句" if t_cnt else ("已存录音" if m.get("audio_file_path") else "待录入")
            )
            progress_item = QTableWidgetItem(progress)
            progress_item.setToolTip(meta)
            self.table.setItem(idx, 6, progress_item)

            # Action buttons cell
            act = QWidget(self.table)
            act.setObjectName("TableCellWrap")
            act_lay = QHBoxLayout(act)
            act_lay.setContentsMargins(6, 4, 6, 4)
            act_lay.setSpacing(4)
            open_btn = PushButton("进入", act)
            open_btn.setFixedHeight(28)
            open_btn.clicked.connect(lambda _=False, x=mid: self.meeting_selected.emit(x))
            edit_btn = TransparentToolButton(FIF.EDIT, act)
            edit_btn.setToolTip("编辑会议信息")
            edit_btn.clicked.connect(lambda _=False, x=mid: self.open_edit_dialog(x))
            del_btn = TransparentToolButton(FIF.DELETE, act)
            del_btn.setToolTip("删除会议")
            del_btn.clicked.connect(lambda _=False, x=mid, t=str(m.get("title") or ""): self._delete_meeting(x, t))
            act_lay.addWidget(open_btn)
            act_lay.addWidget(edit_btn)
            act_lay.addWidget(del_btn)
            self.table.setCellWidget(idx, 7, act)

    def reapply_theme(self) -> None:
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
            orgs = self._client.list_organizations()
            rooms = self._client.list_rooms()
            parts = self._client.list_participants()
            tpls = self._client.list_templates()
            settings = self._client.get_settings()
            meeting = self._client.get_meeting(meeting_id) if meeting_id is not None else None
            return orgs, rooms, parts, tpls, settings, meeting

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
        if not confirm_dialog(
            self,
            "删除会议",
            f"确定要删除会议“{title}”及其所有转写、纪要和待办记录吗？此操作不可撤销。",
            yes_text="删除",
        ):
            return
        self._workers.run(
            self._client.delete_meeting,
            meeting_id,
            on_ok=lambda _: (toast_success(self, "已删除会议", title), self.refresh_data()),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

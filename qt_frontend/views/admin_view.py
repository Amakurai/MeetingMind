"""Admin & Data Insights Center (后台管理与数据分析) — 6-KPI Ledger, 3 QPainter Charts & 8 Management Modules."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QScrollArea,
    QStackedWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    MessageBoxBase,
    PasswordLineEdit,
    SegmentedWidget,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
    TransparentToolButton,
    isDarkTheme,
)

from qt_frontend.api_client import ApiError, BackendClient
from qt_frontend.dialogs.meeting_dialog import MeetingEditDialog
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    AGENT_TASK_LABELS,
    CHART_PALETTE_DARK,
    CHART_PALETTE_LIGHT,
    LANG_LABELS,
    MEETING_STATUS_LABELS,
    MINUTES_STATUS_LABELS,
    PRIORITY_LABELS,
    SCENE_LABELS,
    apply_dialog_qss,
    apply_surface_qss,
    format_datetime,
    format_seconds,
    make_tag,
    render_markdown_html,
    safe_json_list,
    ui_font,
)
from qt_frontend.ui_utils import (
    MetricLedger,
    PaginationBar,
    WorkerPool,
    confirm_dialog,
    format_error,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)
from qt_frontend.widgets.charts import DonutChartWidget, HorizontalBarsWidget


class _OrgEditDialog(MessageBoxBase):
    def __init__(self, orgs: list[dict[str, Any]], org: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑组织机构" if org else "新增组织机构", self))
        form = QFormLayout()
        self.name_edit = LineEdit(self)
        self.code_edit = LineEdit(self)
        self.parent_combo = ComboBox(self)
        self.parent_combo.addItem("顶级组织（无上级）", userData=None)
        cur_id = int(org["id"]) if org else None
        for o in orgs:
            if int(o["id"]) != cur_id:
                self.parent_combo.addItem(str(o.get("name") or ""), userData=int(o["id"]))
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(74)
        form.addRow("组织名称 *", self.name_edit)
        form.addRow("组织编码 *", self.code_edit)
        form.addRow("上级组织", self.parent_combo)
        form.addRow("组织简介", self.desc_edit)
        self.viewLayout.addLayout(form)
        if org:
            self.name_edit.setText(str(org.get("name") or ""))
            self.code_edit.setText(str(org.get("code") or ""))
            for i in range(self.parent_combo.count()):
                if self.parent_combo.itemData(i) == org.get("parent_id"):
                    self.parent_combo.setCurrentIndex(i)
                    break
            self.desc_edit.setPlainText(str(org.get("description") or ""))
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.name_edit.text().strip() and self.code_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "name": self.name_edit.text().strip(),
            "code": self.code_edit.text().strip(),
            "parent_id": self.parent_combo.currentData(),
            "description": self.desc_edit.toPlainText().strip(),
        }


class _RoomEditDialog(MessageBoxBase):
    def __init__(self, orgs: list[dict[str, Any]], room: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑会议室" if room else "新增会议室", self))
        form = QFormLayout()
        self.name_edit = LineEdit(self)
        self.loc_edit = LineEdit(self)
        self.cap_spin = SpinBox(self)
        self.cap_spin.setRange(1, 500)
        self.cap_spin.setValue(12)
        self.equip_edit = LineEdit(self)
        self.status_combo = ComboBox(self)
        for c, l in (("available", "可用"), ("occupied", "使用中"), ("maintenance", "维护中")):
            self.status_combo.addItem(l, userData=c)
        self.org_combo = ComboBox(self)
        self.org_combo.addItem("公共共享", userData=None)
        for o in orgs:
            self.org_combo.addItem(str(o.get("name") or ""), userData=int(o["id"]))
        form.addRow("会议室名称 *", self.name_edit)
        form.addRow("所在位置", self.loc_edit)
        form.addRow("容纳人数", self.cap_spin)
        form.addRow("硬件设备", self.equip_edit)
        form.addRow("当前状态", self.status_combo)
        form.addRow("所属组织", self.org_combo)
        self.viewLayout.addLayout(form)
        if room:
            self.name_edit.setText(str(room.get("name") or ""))
            self.loc_edit.setText(str(room.get("location") or ""))
            self.cap_spin.setValue(int(room.get("capacity") or 10))
            self.equip_edit.setText(str(room.get("equipment") or ""))
            for cb, val in ((self.status_combo, room.get("status")), (self.org_combo, room.get("organization_id"))):
                for i in range(cb.count()):
                    if cb.itemData(i) == val:
                        cb.setCurrentIndex(i)
                        break
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.name_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "name": self.name_edit.text().strip(),
            "location": self.loc_edit.text().strip(),
            "capacity": int(self.cap_spin.value()),
            "equipment": self.equip_edit.text().strip(),
            "status": self.status_combo.currentData() or "available",
            "organization_id": self.org_combo.currentData(),
        }


class _ParticipantEditDialog(MessageBoxBase):
    def __init__(self, orgs: list[dict[str, Any]], p: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑参会人员" if p else "新增参会人员", self))
        form = QFormLayout()
        self.name_edit = LineEdit(self)
        self.email_edit = LineEdit(self)
        self.role_edit = LineEdit(self)
        self.dept_edit = LineEdit(self)
        self.aliases_edit = LineEdit(self)
        self.exp_edit = LineEdit(self)
        self.org_combo = ComboBox(self)
        self.org_combo.addItem("不限定组织", userData=None)
        for o in orgs:
            self.org_combo.addItem(str(o.get("name") or ""), userData=int(o["id"]))
        form.addRow("姓名 *", self.name_edit)
        form.addRow("邮箱", self.email_edit)
        form.addRow("角色/职级", self.role_edit)
        form.addRow("部门", self.dept_edit)
        form.addRow("称呼别名", self.aliases_edit)
        form.addRow("擅长领域", self.exp_edit)
        form.addRow("所属组织", self.org_combo)
        self.viewLayout.addLayout(form)
        if p:
            self.name_edit.setText(str(p.get("name") or ""))
            self.email_edit.setText(str(p.get("email") or ""))
            self.role_edit.setText(str(p.get("role_title") or ""))
            self.dept_edit.setText(str(p.get("department") or ""))
            self.aliases_edit.setText(str(p.get("aliases") or ""))
            self.exp_edit.setText(str(p.get("expertise") or ""))
            for i in range(self.org_combo.count()):
                if self.org_combo.itemData(i) == p.get("organization_id"):
                    self.org_combo.setCurrentIndex(i)
                    break
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.name_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "name": self.name_edit.text().strip(),
            "email": self.email_edit.text().strip(),
            "role_title": self.role_edit.text().strip(),
            "department": self.dept_edit.text().strip(),
            "aliases": self.aliases_edit.text().strip(),
            "expertise": self.exp_edit.text().strip(),
            "organization_id": self.org_combo.currentData(),
        }


class _MinutesReviewDialog(MessageBoxBase):
    def __init__(self, doc: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel(f"纪要审阅与发布 — {doc.get('title', '')}", self))
        row = QHBoxLayout()
        row.addWidget(CaptionLabel("流转状态：", self))
        self.status_combo = ComboBox(self)
        for c, l in MINUTES_STATUS_LABELS.items():
            self.status_combo.addItem(l, userData=c)
        for i in range(self.status_combo.count()):
            if self.status_combo.itemData(i) == doc.get("status"):
                self.status_combo.setCurrentIndex(i)
                break
        row.addWidget(self.status_combo)
        row.addStretch(1)
        row.addWidget(CaptionLabel(f"当前版本 v{doc.get('current_version', 1)}", self))
        self.viewLayout.addLayout(row)

        browser = QTextBrowser(self)
        browser.setObjectName("MarkdownViewer")
        browser.setMinimumHeight(340)
        browser.setHtml(render_markdown_html(str(doc.get("markdown_content") or "")))
        self.viewLayout.addWidget(browser)

        self.yesButton.setText("更新状态")
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(680)
        apply_dialog_qss(self.widget)

    def selected_status(self) -> str:
        return str(self.status_combo.currentData() or "draft")


class _AdminActionEditDialog(MessageBoxBase):
    def __init__(self, meetings: list[dict[str, Any]], item: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑待办事项" if item else "新增待办事项", self))
        form = QFormLayout()
        self.meeting_combo = ComboBox(self)
        for m in meetings:
            self.meeting_combo.addItem(str(m.get("title") or f"会议 #{m['id']}"), userData=int(m["id"]))
        self.title_edit = LineEdit(self)
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(74)
        self.assignee_edit = LineEdit(self)
        self.due_edit = LineEdit(self)
        self.due_edit.setPlaceholderText("YYYY-MM-DD")
        self.prio_combo = ComboBox(self)
        for c, l in PRIORITY_LABELS.items():
            self.prio_combo.addItem(l, userData=c)
        self.st_combo = ComboBox(self)
        for c, l in ACTION_STATUS_LABELS.items():
            self.st_combo.addItem(l, userData=c)
        form.addRow("所属会议", self.meeting_combo)
        form.addRow("事项标题 *", self.title_edit)
        form.addRow("详细说明", self.desc_edit)
        form.addRow("负责人", self.assignee_edit)
        form.addRow("截止日期", self.due_edit)
        form.addRow("优先级", self.prio_combo)
        form.addRow("状态", self.st_combo)
        self.viewLayout.addLayout(form)
        if item:
            self.meeting_combo.setEnabled(False)
            self.title_edit.setText(str(item.get("title") or ""))
            self.desc_edit.setPlainText(str(item.get("description") or ""))
            self.assignee_edit.setText(str(item.get("assignee_name") or ""))
            self.due_edit.setText(str(item.get("due_date") or ""))
            for cb, v in (
                (self.meeting_combo, item.get("meeting_id")),
                (self.prio_combo, item.get("priority")),
                (self.st_combo, item.get("status")),
            ):
                for i in range(cb.count()):
                    if cb.itemData(i) == v:
                        cb.setCurrentIndex(i)
                        break
        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(520)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.title_edit.text().strip() and self.meeting_combo.currentData() is not None)

    def get_payload(self) -> dict[str, Any]:
        return {
            "meeting_id": int(self.meeting_combo.currentData()),
            "title": self.title_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
            "assignee_name": self.assignee_edit.text().strip(),
            "due_date": self.due_edit.text().strip() or None,
            "priority": self.prio_combo.currentData() or "medium",
            "status": self.st_combo.currentData() or "pending_confirm",
        }


class _AgentDefinitionsDialog(QDialog):
    """Inspect the backend's actual bilingual templates and registered schemas."""

    def __init__(self, prompts, tools, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("提示词与工具")
        self._prompts, self._tools = prompts, tools
        self._is_tool = False
        apply_surface_qss(self)
        screen = self.screen().availableGeometry()
        self.resize(min(800, screen.width() - 24), min(632, screen.height() - 48))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(SubtitleLabel("提示词与工具", self))
        head.addStretch(1)
        self.mode = SegmentedWidget(self)
        self.mode.addItem("prompts", f"提示词 ({len(prompts)})", lambda: self._list(False))
        self.mode.addItem("tools", f"工具 ({len(tools)})", lambda: self._list(True))
        self.mode.setCurrentItem("prompts")
        head.addWidget(self.mode)
        layout.addLayout(head)
        hint = CaptionLabel("以下为后端注册的定义。要看某场会议实际执行了哪些步骤，请返回审计列表查看「轨迹」。", self)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        self.choose = ComboBox(self)
        self.choose.setMinimumWidth(300)
        self.lang = ComboBox(self)
        self.lang.addItems(["中文", "English"])
        row.addWidget(self.choose, 1)
        row.addWidget(self.lang)
        layout.addLayout(row)
        self.viewer = QTextBrowser(self)
        self.viewer.setObjectName("MarkdownViewer")
        layout.addWidget(self.viewer, 1)
        self.choose.currentIndexChanged.connect(self._display)
        self.lang.currentIndexChanged.connect(self._display)
        done = PrimaryPushButton("返回审计", self)
        done.clicked.connect(self.accept)
        layout.addWidget(done, 0, Qt.AlignmentFlag.AlignRight)
        self._list(False)

    def _list(self, tools: bool) -> None:
        self._is_tool = tools
        self.lang.setVisible(not tools)
        self.choose.blockSignals(True)
        self.choose.clear()
        for i, entry in enumerate(self._tools if tools else self._prompts, 1):
            self.choose.addItem(f"{i:02d}    {entry['name']}")
        self.choose.blockSignals(False)
        self._display()

    def _display(self, *_args) -> None:
        index = self.choose.currentIndex()
        if index < 0:
            self.viewer.clear()
            return
        if self._is_tool:
            tool = self._tools[index]
            self.viewer.setPlainText(tool["description"] + "\n\n参数定义\n\n" +
                                     json.dumps(tool.get("parameters", {}), indent=2, ensure_ascii=False))
        else:
            prompt = self._prompts[index]
            suffix = "_en" if self.lang.currentIndex() == 1 else ""
            content = (
                f"**{prompt['description']}**\n\n"
                f"输入字段　{'、'.join(prompt.get('variables') or [])}\n\n"
                f"输出格式　{prompt.get('output_format', '文本')}\n\n"
                "### 系统提示词\n\n" + prompt.get("system" + suffix, prompt["system"]) +
                "\n\n### 用户提示词模板\n\n" + prompt.get("user" + suffix, prompt["user"])
            )
            self.viewer.setHtml(render_markdown_html(content))


class _AgentRunDetailDialog(MessageBoxBase):
    def __init__(self, run: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        task = AGENT_TASK_LABELS.get(str(run.get("task_type") or ""), str(run.get("task_type") or ""))
        self.viewLayout.addWidget(SubtitleLabel(f"Agent 执行详情 — {task}", self))
        self.viewLayout.addWidget(
            CaptionLabel(
                f"状态：{run.get('status')} · 会议：{run.get('meeting_title') or '全局'} · 时间：{format_datetime(run.get('created_at'))}",
                self,
            )
        )
        traces = run.get("tool_traces") or safe_json_list(run.get("tool_traces_json"))
        md_lines = [
            f"### 输入摘要\n\n{run.get('input_summary') or '—'}",
            f"### 输出摘要\n\n{run.get('output_summary') or '—'}",
            f"### 工具调用轨迹 ({len(traces)} 步)",
        ]
        for idx, tr in enumerate(traces, 1):
            md_lines.append(
                f"{idx}. **{tr.get('label') or tr.get('tool') or tr.get('step') or 'step'}** — 状态：`{tr.get('status', 'ok')}`"
                + (f" ({tr.get('duration_ms')} ms)" if tr.get("duration_ms") is not None else "")
                + (f"\n   - {tr.get('summary') or tr.get('detail')}" if (tr.get("summary") or tr.get("detail")) else "")
            )
        viewer = QTextBrowser(self)
        viewer.setObjectName("MarkdownViewer")
        viewer.setMinimumHeight(300)
        viewer.setHtml(render_markdown_html("\n\n".join(md_lines)))
        self.viewLayout.addWidget(viewer)
        self.yesButton.setText("关闭")
        self.cancelButton.setVisible(False)
        self.widget.setMinimumWidth(620)
        apply_dialog_qss(self.widget)


class AdminInterface(QWidget):
    """Native Windows 11 Fluent Admin & Data Insights Center."""

    open_meeting_requested = pyqtSignal(int)
    demo_reset_completed = pyqtSignal()

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("adminInterface")
        self._client = client
        self._workers = WorkerPool()

        self._orgs: list[dict[str, Any]] = []
        self._rooms: list[dict[str, Any]] = []
        self._participants: list[dict[str, Any]] = []
        self._meetings: list[dict[str, Any]] = []
        self._minutes: list[dict[str, Any]] = []
        self._actions: list[dict[str, Any]] = []
        self._runs: list[dict[str, Any]] = []
        self._templates: list[dict[str, Any]] = []
        self._settings: dict[str, Any] = {}
        self._analytics: dict[str, Any] = {}
        self._health: dict[str, Any] = {}
        self._action_checks: list[tuple[int, CheckBox]] = []

        container = self
        root = QVBoxLayout(container)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("后台管理", container))
        t_col.addWidget(CaptionLabel("管理会议资料与人员，查看任务处理记录和模型配置。", container))
        hdr.addLayout(t_col, 1)
        self.refresh_btn = PushButton(FIF.SYNC, "刷新全部数据", container)
        self.refresh_btn.clicked.connect(self.refresh_data)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        # 6-cell Unified KPI Ledger
        self.ledger = MetricLedger(
            [
                ("organizations", "组织机构"),
                ("rooms", "会议室"),
                ("participants", "参会人员"),
                ("meetings", "会议总数"),
                ("minutes", "会议纪要"),
                ("action_items", "待办事项"),
            ],
            container, compact=True,
        )
        root.addWidget(self.ledger)

        # 3 Balanced QPainter Data Visualization Cards (Zero Dead Whitespace)
        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)

        # Card 1: Scene Donut + Micro-ledger
        c1 = CardWidget(container)
        c1_lay = QVBoxLayout(c1)
        c1_lay.setContentsMargins(14, 12, 14, 12)
        c1_lay.setSpacing(8)
        c1_hdr = QHBoxLayout()
        c1_hdr.addWidget(StrongBodyLabel("会议场景分布", c1))
        c1_hdr.addStretch(1)
        self.c1_meta = CaptionLabel("", c1)
        c1_hdr.addWidget(self.c1_meta)
        c1_lay.addLayout(c1_hdr)
        self.scene_donut = DonutChartWidget("场会议", c1)
        c1_lay.addWidget(self.scene_donut, 1)
        self.c1_footer = CaptionLabel("", c1)
        self.c1_footer.setWordWrap(True)
        c1_lay.addWidget(self.c1_footer)
        charts_row.addWidget(c1, 1)

        # Card 2: Action Status & Priority Bars
        c2 = CardWidget(container)
        c2_lay = QVBoxLayout(c2)
        c2_lay.setContentsMargins(14, 12, 14, 12)
        c2_lay.setSpacing(8)
        c2_hdr = QHBoxLayout()
        c2_hdr.addWidget(StrongBodyLabel("待办流转与优先级分布", c2))
        c2_hdr.addStretch(1)
        self.c2_meta = CaptionLabel("", c2)
        c2_hdr.addWidget(self.c2_meta)
        c2_lay.addLayout(c2_hdr)
        self.action_bars = HorizontalBarsWidget(c2)
        c2_lay.addWidget(self.action_bars, 1)
        self.c2_prio = CaptionLabel("", c2)
        c2_lay.addWidget(self.c2_prio)
        charts_row.addWidget(c2, 1)

        # Card 3: Room Utilization & Org Activity
        c3 = CardWidget(container)
        c3_lay = QVBoxLayout(c3)
        c3_lay.setContentsMargins(14, 12, 14, 12)
        c3_lay.setSpacing(8)
        c3_lay.addWidget(StrongBodyLabel("会议室排期与组织活跃度", c3))
        self.activity_bars = HorizontalBarsWidget(c3)
        c3_lay.addWidget(self.activity_bars, 1)
        self.c3_footer = CaptionLabel("", c3)
        c3_lay.addWidget(self.c3_footer)
        charts_row.addWidget(c3, 1)

        charts = QWidget(container)
        charts_row.setContentsMargins(0, 8, 0, 0)
        charts.setLayout(charts_row)

        self.pivot = SegmentedWidget(container)
        tab_defs = [
            ("orgs", "组织", 0),
            ("rooms", "会议室", 1),
            ("participants", "参会人", 2),
            ("meetings", "会议", 3),
            ("minutes", "纪要", 4),
            ("actions", "待办事项", 5),
            ("runs", "Agent 审计", 6),
            ("analytics", "统计图表", 8),
            ("settings", "系统设置", 7),
        ]
        for key, label, idx in tab_defs:
            self.pivot.addItem(routeKey=key, text=label, onClick=lambda _=False, i=idx: self.stack.setCurrentIndex(i))
        self.pivot.setCurrentItem("orgs")
        root.addWidget(self.pivot)

        self.stack = QStackedWidget(container)
        self._build_org_tab()
        self._build_room_tab()
        self._build_part_tab()
        self._build_meeting_tab()
        self._build_minutes_tab()
        self._build_actions_tab()
        self._build_runs_tab()
        self._build_settings_tab()
        self.stack.addWidget(charts)
        root.addWidget(self.stack, 1)

    # ---- Helper to build standard CRUD table tabs ----
    def _make_table(self, headers: list[str], action_width: int = 110) -> TableWidget:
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
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        tbl.setColumnWidth(0, 210)
        for i in range(1, len(headers) - 1):
            mode = QHeaderView.ResizeMode.Stretch if i == len(headers) - 3 and len(headers) >= 5 else QHeaderView.ResizeMode.Interactive
            h.setSectionResizeMode(i, mode)
            if mode != QHeaderView.ResizeMode.Stretch:
                tbl.setColumnWidth(i, 156 if i == len(headers) - 2 else 128)
        h.setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(len(headers) - 1, action_width)
        return tbl

    def _build_org_tab(self) -> None:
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
        self.org_table = self._make_table(["组织名称", "编码", "上级组织", "简介", "创建时间", "操作"])
        self.org_pager = PaginationBar(15, w)
        self.org_pager.page_changed.connect(lambda _: self._render_orgs(False))
        lay.addWidget(self.org_table, 1)
        lay.addWidget(self.org_pager)
        self.stack.addWidget(w)

    def _build_room_tab(self) -> None:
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
        self.room_table = self._make_table(["会议室名称", "位置", "容量", "设备", "状态", "归属组织", "操作"])
        self.room_pager = PaginationBar(15, w)
        self.room_pager.page_changed.connect(lambda _: self._render_rooms(False))
        lay.addWidget(self.room_table, 1)
        lay.addWidget(self.room_pager)
        self.stack.addWidget(w)

    def _build_part_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.part_search = SearchLineEdit(w)
        self.part_search.setPlaceholderText("搜索姓名、邮箱、角色或部门…")
        self.part_search.setFixedWidth(260)
        self.part_search.textChanged.connect(lambda: self._render_parts(True))
        btn = PrimaryPushButton(FIF.ADD, "新增参会人", w)
        btn.clicked.connect(lambda: self._edit_part(None))
        top.addWidget(self.part_search)
        top.addStretch(1)
        top.addWidget(btn)
        lay.addLayout(top)
        self.part_table = self._make_table(["姓名", "邮箱", "角色/职级", "部门", "所属组织", "擅长领域", "操作"])
        self.part_pager = PaginationBar(15, w)
        self.part_pager.page_changed.connect(lambda _: self._render_parts(False))
        lay.addWidget(self.part_table, 1)
        lay.addWidget(self.part_pager)
        self.stack.addWidget(w)

    def _build_meeting_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        self.mtg_search = SearchLineEdit(w)
        self.mtg_search.setPlaceholderText("搜索会议标题或会议室…")
        self.mtg_search.setFixedWidth(260)
        self.mtg_search.textChanged.connect(lambda: self._render_meetings(True))
        btn = PrimaryPushButton(FIF.ADD, "新建会议", w)
        btn.clicked.connect(lambda: self._edit_meeting(None))
        top.addWidget(self.mtg_search)
        top.addStretch(1)
        top.addWidget(btn)
        lay.addLayout(top)
        self.mtg_table = self._make_table(["会议标题", "场景", "状态", "组织/会议室", "排期时间", "转写/待办", "操作"], action_width=156)
        self.mtg_pager = PaginationBar(15, w)
        self.mtg_pager.page_changed.connect(lambda _: self._render_meetings(False))
        lay.addWidget(self.mtg_table, 1)
        lay.addWidget(self.mtg_pager)
        self.stack.addWidget(w)

    def _build_minutes_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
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
        top.addWidget(self.min_st_filter)
        top.addWidget(self.min_search)
        top.addStretch(1)
        lay.addLayout(top)
        self.min_table = self._make_table(["纪要标题", "所属会议", "当前版本", "状态", "更新时间", "操作"], action_width=176)
        self.min_pager = PaginationBar(15, w)
        self.min_pager.page_changed.connect(lambda _: self._render_minutes(False))
        lay.addWidget(self.min_table, 1)
        lay.addWidget(self.min_pager)
        self.stack.addWidget(w)

    def _build_actions_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.act_st_filter = ComboBox(w)
        self.act_st_filter.addItem("全部状态", userData="")
        for c, l in ACTION_STATUS_LABELS.items():
            self.act_st_filter.addItem(l, userData=c)
        self.act_st_filter.setFixedWidth(116)
        self.act_st_filter.currentIndexChanged.connect(lambda: self._render_actions(True))
        self.act_search = SearchLineEdit(w)
        self.act_search.setPlaceholderText("搜索待办标题或负责人…")
        self.act_search.setFixedWidth(220)
        self.act_search.textChanged.connect(lambda: self._render_actions(True))
        b_conf = PushButton(FIF.ACCEPT, "批量确认", w)
        b_conf.clicked.connect(lambda: self._batch_actions("confirmed"))
        b_done = PushButton(FIF.COMPLETED, "批量完成", w)
        b_done.clicked.connect(lambda: self._batch_actions("completed"))
        b_add = PrimaryPushButton(FIF.ADD, "新增待办", w)
        b_add.clicked.connect(lambda: self._edit_action(None))
        top.addWidget(self.act_st_filter)
        top.addWidget(self.act_search)
        top.addStretch(1)
        top.addWidget(b_conf)
        top.addWidget(b_done)
        top.addWidget(b_add)
        lay.addLayout(top)
        self.act_table = self._make_table(["选", "待办标题", "所属会议", "负责人", "优先级", "状态", "截止日期", "操作"])
        self.act_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.act_table.setColumnWidth(0, 40)
        self.act_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.act_pager = PaginationBar(15, w)
        self.act_pager.page_changed.connect(lambda _: self._render_actions(False))
        lay.addWidget(self.act_table, 1)
        lay.addWidget(self.act_pager)
        self.stack.addWidget(w)

    def _build_runs_tab(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.run_type_filter = ComboBox(w)
        self.run_type_filter.addItem("全部任务类型", userData="")
        for c, l in AGENT_TASK_LABELS.items():
            self.run_type_filter.addItem(l, userData=c)
        self.run_type_filter.setFixedWidth(156)
        self.run_type_filter.currentIndexChanged.connect(lambda: self._render_runs(True))
        self.run_search = SearchLineEdit(w)
        self.run_search.setPlaceholderText("搜索会议、输入或输出摘要…")
        self.run_search.setFixedWidth(260)
        self.run_search.textChanged.connect(lambda: self._render_runs(True))
        top.addWidget(self.run_type_filter)
        top.addWidget(self.run_search)
        top.addStretch(1)
        self.definitions_btn = PushButton(FIF.DOCUMENT, "提示词与工具", w)
        self.definitions_btn.clicked.connect(self._open_definitions)
        top.addWidget(self.definitions_btn)
        lay.addLayout(top)
        self.run_table = self._make_table(["任务类型", "关联会议", "状态", "输出摘要", "工具步数", "执行时间", "详情"], action_width=90)
        self.run_pager = PaginationBar(15, w)
        self.run_pager.page_changed.connect(lambda _: self._render_runs(False))
        lay.addWidget(self.run_table, 1)
        lay.addWidget(self.run_pager)
        self.stack.addWidget(w)

    def _open_definitions(self) -> None:
        def display(data):
            dialog = _AgentDefinitionsDialog(*data, parent=self.window())
            dialog.exec()
            dialog.deleteLater()
        self.definitions_btn.setEnabled(False)
        self._workers.run(self._client.get_agent_definitions, on_ok=display,
                          on_err=lambda e: toast_error(self, "无法加载提示词", format_error(e)),
                          on_finally=lambda: self.definitions_btn.setEnabled(True))

    def _build_settings_tab(self) -> None:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.setSpacing(14)

        # Left card: LLM / Embedding / ASR / Defaults
        left = CardWidget(w)
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(16, 14, 16, 14)
        l_lay.setSpacing(10)
        l_lay.addWidget(StrongBodyLabel("大模型、向量检索与语音识别 (ASR) 配置", left))

        form = QFormLayout()
        form.setSpacing(8)
        self.llm_url = LineEdit(left)
        self.llm_model = LineEdit(left)
        self.llm_key = PasswordLineEdit(left)
        self.llm_key.setPlaceholderText("留空保持现有密钥不变")

        self.emb_url = LineEdit(left)
        self.emb_model = LineEdit(left)
        self.emb_key = PasswordLineEdit(left)
        self.emb_key.setPlaceholderText("留空复用 LLM 密钥或使用本地 Hybrid 索引")

        self.asr_mode = ComboBox(left)
        for c, l in (
            ("local", "本地默认 / 内置离线引擎"),
            ("faster_whisper", "本地 Faster-Whisper 离线模型"),
            ("openai_whisper", "云端 OpenAI Whisper 兼容 API"),
        ):
            self.asr_mode.addItem(l, userData=c)
        self.asr_url = LineEdit(left)
        self.asr_model = LineEdit(left)
        self.asr_key = PasswordLineEdit(left)
        self.asr_key.setPlaceholderText("留空保持现有 ASR 密钥")

        lang_row = QHBoxLayout()
        self.def_src_lang = ComboBox(left)
        self.def_tgt_lang = ComboBox(left)
        for c in ("zh", "en", "ja"):
            self.def_src_lang.addItem(LANG_LABELS[c], userData=c)
            self.def_tgt_lang.addItem(LANG_LABELS[c], userData=c)
        lang_row.addWidget(self.def_src_lang, 1)
        lang_row.addWidget(CaptionLabel("→", left))
        lang_row.addWidget(self.def_tgt_lang, 1)

        form.addRow("LLM Base URL", self.llm_url)
        form.addRow("LLM Model", self.llm_model)
        form.addRow("LLM API Key", self.llm_key)
        form.addRow("Embedding URL", self.emb_url)
        form.addRow("Embedding Model", self.emb_model)
        form.addRow("Embedding Key", self.emb_key)
        form.addRow("ASR 引擎模式", self.asr_mode)
        form.addRow("ASR Base URL", self.asr_url)
        form.addRow("ASR Model", self.asr_model)
        form.addRow("ASR API Key", self.asr_key)
        form.addRow("默认同传语种", lang_row)
        l_lay.addLayout(form)

        btn_row1 = QHBoxLayout()
        btn_row1.setSpacing(8)
        self.save_cfg_btn = PrimaryPushButton(FIF.SAVE, "保存系统设置", left)
        self.save_cfg_btn.clicked.connect(self._save_settings)
        self.clear_keys_btn = PushButton("清空已存密钥", left)
        self.clear_keys_btn.clicked.connect(self._clear_api_keys)
        btn_row1.addWidget(self.save_cfg_btn)
        btn_row1.addWidget(self.clear_keys_btn)
        btn_row1.addStretch(1)
        l_lay.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(8)
        self.test_llm_btn = PushButton("测试 LLM", left)
        self.test_llm_btn.clicked.connect(lambda: self._test_conn("llm"))
        self.test_emb_btn = PushButton("测试 Embedding", left)
        self.test_emb_btn.clicked.connect(lambda: self._test_conn("embedding"))
        self.test_asr_btn = PushButton("测试 ASR", left)
        self.test_asr_btn.clicked.connect(lambda: self._test_conn("asr"))
        btn_row2.addWidget(self.test_llm_btn)
        btn_row2.addWidget(self.test_emb_btn)
        btn_row2.addWidget(self.test_asr_btn)
        btn_row2.addStretch(1)
        l_lay.addLayout(btn_row2)
        self.conn_result_lbl = CaptionLabel("", left)
        self.conn_result_lbl.setWordWrap(True)
        l_lay.addWidget(self.conn_result_lbl)

        # Right card: Local Data Directory, SQLite WAL Backup & Demo Reset
        right = CardWidget(w)
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(16, 14, 16, 14)
        r_lay.setSpacing(10)
        r_lay.addWidget(StrongBodyLabel("本地桌面引擎与数据运维", right))
        self.db_info_lbl = CaptionLabel("", right)
        self.db_info_lbl.setWordWrap(True)
        self.db_info_lbl.setFont(ui_font(9, mono=True))
        r_lay.addWidget(self.db_info_lbl)

        b_dir = PushButton(FIF.FOLDER, "打开本地数据目录", right)
        b_dir.clicked.connect(self._open_data_dir)
        b_bak = PushButton(FIF.SAVE_COPY, "一键热备 SQLite 数据库 (WAL 安全)", right)
        b_bak.clicked.connect(self._backup_sqlite_db)
        b_rst = PushButton(FIF.SYNC, "初始化 / 重置默认演示数据", right)
        b_rst.clicked.connect(self._reset_demo_data)
        r_lay.addWidget(b_dir)
        r_lay.addWidget(b_bak)
        r_lay.addWidget(b_rst)
        r_lay.addStretch(1)

        lay.addWidget(left, 65)
        lay.addWidget(right, 35)
        settings_scroll = QScrollArea(self.stack)
        settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setWidget(w)
        self.stack.addWidget(settings_scroll)

    # =========================================================================
    # Refresh & Render All Modules
    # =========================================================================
    def refresh_data(self) -> None:
        self.refresh_btn.setEnabled(False)

        def _fetch():
            return (
                self._client.health(),
                self._client.get_dashboard(),
                self._client.get_admin_analytics(),
                self._client.list_organizations(),
                self._client.list_rooms(),
                self._client.list_participants(),
                self._client.list_meetings(),
                self._client.list_admin_minutes(),
                self._client.list_action_items(),
                self._client.list_admin_agent_runs(limit=120),
                self._client.list_templates(),
                self._client.get_settings(),
            )

        def _ok(res) -> None:
            (
                health,
                dash,
                analytics,
                orgs,
                rooms,
                parts,
                meetings,
                mins,
                actions,
                runs,
                tpls,
                settings,
            ) = res
            self._health = health or {}
            self._analytics = analytics or {}
            self._orgs = orgs
            self._rooms = rooms
            self._participants = parts
            self._meetings = meetings
            self._minutes = mins
            self._actions = actions
            self._runs = runs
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

            self._render_charts()
            self._render_orgs(False)
            self._render_rooms(False)
            self._render_parts(False)
            self._render_meetings(False)
            self._render_minutes(False)
            self._render_actions(False)
            self._render_runs(False)
            self._render_settings()

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "刷新后台数据失败", format_error(e)),
            on_finally=lambda: self.refresh_btn.setEnabled(True),
        )

    def _render_charts(self) -> None:
        a = self._analytics
        pal = CHART_PALETTE_DARK if isDarkTheme() else CHART_PALETTE_LIGHT

        # 1. Scene Donut
        scenes = [
            (str(it.get("label") or SCENE_LABELS.get(str(it.get("scene_type")), "")), int(it.get("count") or 0))
            for it in (a.get("meetings_by_scene") or [])
        ]
        self.scene_donut.set_data(scenes, pal)
        tr_cnt = int(a.get("total_transcript_segments") or 0)
        dur = format_seconds(a.get("total_audio_duration_sec"))
        bi_cnt = int(a.get("bilingual_translated_segments") or 0)
        self.c1_meta.setText(f"转写 {tr_cnt} 句 · 音频 {dur}")
        self.c1_footer.setText(
            f"含录音 {a.get('meetings_with_audio_count', 0)} 场 · 已翻译 {bi_cnt} 句"
        )

        # 2. Action Status Bars
        st_items = a.get("action_items_by_status") or []
        total_act = max(1, sum(int(x.get("count") or 0) for x in st_items))
        bar_rows = []
        for idx, it in enumerate(st_items):
            cnt = int(it.get("count") or 0)
            lbl = str(it.get("label") or ACTION_STATUS_LABELS.get(str(it.get("status")), str(it.get("status"))))
            pct = int(round((cnt / total_act) * 100))
            bar_rows.append((lbl, f"{cnt} ({pct}%)", cnt / total_act, pal[idx % len(pal)]))
        self.action_bars.set_rows(bar_rows)
        self.c2_meta.setText(f"总计 {sum(int(x.get('count') or 0) for x in st_items)} 项")
        prios = a.get("action_items_by_priority") or []
        prio_txt = "  ·  ".join(
            f"{PRIORITY_LABELS.get(str(p.get('priority')), str(p.get('priority')))}: {p.get('count', 0)}" for p in prios
        )
        self.c2_prio.setText(f"优先级分布：{prio_txt}" if prio_txt else "")

        # 3. Room Utilization & Org Activity
        rooms = sorted(a.get("room_utilization") or [], key=lambda x: int(x.get("meeting_count") or 0), reverse=True)[:4]
        orgs = sorted(a.get("org_activity") or [], key=lambda x: int(x.get("meeting_count") or 0), reverse=True)[:3]
        max_cnt = max([1] + [int(r.get("meeting_count") or 0) for r in rooms] + [int(o.get("meeting_count") or 0) for o in orgs])
        act_rows = []
        for r in rooms:
            mc = int(r.get("meeting_count") or 0)
            act_rows.append((f"[会议室] {r.get('room_name', '')}", f"{mc} 场", mc / max_cnt, pal[1]))
        for o in orgs:
            mc = int(o.get("meeting_count") or 0)
            pc = int(o.get("participant_count") or 0)
            act_rows.append((f"[组织] {o.get('organization_name', '')}", f"{mc}会 / {pc}人", mc / max_cnt, pal[0]))
        self.activity_bars.set_rows(act_rows[:6])
        runs_by = a.get("agent_runs_by_type") or []
        self.c3_footer.setText(f"累计 Agent 调度：{sum(int(x.get('count') or 0) for x in runs_by)} 次")

    def repaint_charts(self) -> None:
        if self._analytics:
            self._render_charts()
        self.scene_donut.update()
        self.action_bars.update()
        self.activity_bars.update()

    # ---- Table Renderers ----
    def _render_orgs(self, reset: bool) -> None:
        q = self.org_search.text().strip().lower()
        id_map = {int(o["id"]): str(o.get("name") or "") for o in self._orgs}
        rows = [o for o in self._orgs if not q or q in str(o.get("name") or "").lower() or q in str(o.get("code") or "").lower()]
        self.org_pager.set_total(len(rows), reset_page=reset)
        page = self.org_pager.slice_items(rows)
        self.org_table.setRowCount(0)
        self.org_table.setRowCount(len(page))
        for i, o in enumerate(page):
            self.org_table.setRowHeight(i, 40)
            self.org_table.setItem(i, 0, QTableWidgetItem(str(o.get("name") or "")))
            self.org_table.setItem(i, 1, QTableWidgetItem(str(o.get("code") or "")))
            pid = o.get("parent_id")
            self.org_table.setItem(i, 2, QTableWidgetItem(id_map.get(int(pid), "顶级组织") if pid else "顶级组织"))
            self.org_table.setItem(i, 3, QTableWidgetItem(str(o.get("description") or "")[:48]))
            self.org_table.setItem(i, 4, QTableWidgetItem(format_datetime(o.get("created_at"))))
            self.org_table.setCellWidget(i, 5, self._crud_btns(lambda _=False, x=o: self._edit_org(x), lambda _=False, x=o: self._del_org(x)))

    def _render_rooms(self, reset: bool) -> None:
        q = self.room_search.text().strip().lower()
        rows = [r for r in self._rooms if not q or q in str(r.get("name") or "").lower() or q in str(r.get("location") or "").lower()]
        self.room_pager.set_total(len(rows), reset_page=reset)
        page = self.room_pager.slice_items(rows)
        self.room_table.setRowCount(0)
        self.room_table.setRowCount(len(page))
        st_map = {"available": "可用", "occupied": "使用中", "maintenance": "维护中"}
        for i, r in enumerate(page):
            self.room_table.setRowHeight(i, 40)
            self.room_table.setItem(i, 0, QTableWidgetItem(str(r.get("name") or "")))
            self.room_table.setItem(i, 1, QTableWidgetItem(str(r.get("location") or "—")))
            self.room_table.setItem(i, 2, QTableWidgetItem(f"{r.get('capacity', 10)} 人"))
            self.room_table.setItem(i, 3, QTableWidgetItem(str(r.get("equipment") or "—")[:34]))
            self.room_table.setItem(i, 4, QTableWidgetItem(st_map.get(str(r.get("status")), str(r.get("status")))))
            self.room_table.setItem(i, 5, QTableWidgetItem(str(r.get("organization_name") or "公共")))
            self.room_table.setCellWidget(i, 6, self._crud_btns(lambda _=False, x=r: self._edit_room(x), lambda _=False, x=r: self._del_room(x)))

    def _render_parts(self, reset: bool) -> None:
        q = self.part_search.text().strip().lower()
        rows = [
            p for p in self._participants
            if not q or q in str(p.get("name") or "").lower() or q in str(p.get("email") or "").lower() or q in str(p.get("role_title") or "").lower()
        ]
        self.part_pager.set_total(len(rows), reset_page=reset)
        page = self.part_pager.slice_items(rows)
        self.part_table.setRowCount(0)
        self.part_table.setRowCount(len(page))
        for i, p in enumerate(page):
            self.part_table.setRowHeight(i, 40)
            self.part_table.setItem(i, 0, QTableWidgetItem(str(p.get("name") or "")))
            self.part_table.setItem(i, 1, QTableWidgetItem(str(p.get("email") or "—")))
            self.part_table.setItem(i, 2, QTableWidgetItem(str(p.get("role_title") or "—")))
            self.part_table.setItem(i, 3, QTableWidgetItem(str(p.get("department") or "—")))
            self.part_table.setItem(i, 4, QTableWidgetItem(str(p.get("organization_name") or "—")))
            self.part_table.setItem(i, 5, QTableWidgetItem(str(p.get("expertise") or "—")[:34]))
            self.part_table.setCellWidget(i, 6, self._crud_btns(lambda _=False, x=p: self._edit_part(x), lambda _=False, x=p: self._del_part(x)))

    def _render_meetings(self, reset: bool) -> None:
        q = self.mtg_search.text().strip().lower()
        rows = [m for m in self._meetings if not q or q in str(m.get("title") or "").lower() or q in str(m.get("room_name") or "").lower()]
        self.mtg_pager.set_total(len(rows), reset_page=reset)
        page = self.mtg_pager.slice_items(rows)
        self.mtg_table.setRowCount(0)
        self.mtg_table.setRowCount(len(page))
        for i, m in enumerate(page):
            self.mtg_table.setRowHeight(i, 42)
            mid = int(m["id"])
            self.mtg_table.setItem(i, 0, QTableWidgetItem(str(m.get("title") or "")))
            self.mtg_table.setItem(i, 1, QTableWidgetItem(SCENE_LABELS.get(str(m.get("scene_type")), "")))
            self.mtg_table.setItem(i, 2, QTableWidgetItem(MEETING_STATUS_LABELS.get(str(m.get("status")), "")))
            self.mtg_table.setItem(i, 3, QTableWidgetItem(" / ".join(x for x in [m.get("organization_name"), m.get("room_name")] if x) or "—"))
            self.mtg_table.setItem(i, 4, QTableWidgetItem(format_datetime(m.get("scheduled_start"))))
            self.mtg_table.setItem(i, 5, QTableWidgetItem(f"{m.get('transcript_count', 0)}句 / {m.get('action_item_count', 0)}待办"))

            box = QWidget()
            box.setObjectName("TableCellWrap")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(4, 2, 4, 2)
            bl.setSpacing(4)
            go = PushButton("工作台", box)
            go.setFixedHeight(26)
            go.clicked.connect(lambda _=False, x=mid: self.open_meeting_requested.emit(x))
            be = TransparentToolButton(FIF.EDIT, box)
            be.clicked.connect(lambda _=False, x=mid: self._edit_meeting(x))
            bd = TransparentToolButton(FIF.DELETE, box)
            bd.clicked.connect(lambda _=False, x=mid, t=str(m.get("title") or ""): self._del_meeting(x, t))
            bl.addWidget(go)
            bl.addWidget(be)
            bl.addWidget(bd)
            self.mtg_table.setCellWidget(i, 6, box)

    def _render_minutes(self, reset: bool) -> None:
        q = self.min_search.text().strip().lower()
        st_f = str(self.min_st_filter.currentData() or "")
        rows = [
            m for m in self._minutes
            if (not st_f or m.get("status") == st_f)
            and (not q or q in str(m.get("title") or "").lower() or q in str(m.get("meeting_title") or "").lower())
        ]
        self.min_pager.set_total(len(rows), reset_page=reset)
        page = self.min_pager.slice_items(rows)
        self.min_table.setRowCount(0)
        self.min_table.setRowCount(len(page))
        for i, m in enumerate(page):
            self.min_table.setRowHeight(i, 42)
            self.min_table.setItem(i, 0, QTableWidgetItem(str(m.get("title") or "")))
            self.min_table.setItem(i, 1, QTableWidgetItem(str(m.get("meeting_title") or f"会议 #{m.get('meeting_id')}")))
            self.min_table.setItem(i, 2, QTableWidgetItem(f"v{m.get('current_version', 1)}"))
            self.min_table.setItem(i, 3, QTableWidgetItem(MINUTES_STATUS_LABELS.get(str(m.get("status")), str(m.get("status")))))
            self.min_table.setItem(i, 4, QTableWidgetItem(format_datetime(m.get("updated_at"))))
            box = QWidget()
            box.setObjectName("TableCellWrap")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(4, 2, 4, 2)
            bl.setSpacing(4)
            rev = PushButton("审阅", box)
            rev.setFixedHeight(26)
            rev.clicked.connect(lambda _=False, x=m: self._review_minutes(x))
            arch = PushButton("入库", box)
            arch.setFixedHeight(26)
            arch.clicked.connect(lambda _=False, mid=int(m["meeting_id"]): self._archive_minutes(mid))
            bd = TransparentToolButton(FIF.DELETE, box)
            bd.clicked.connect(lambda _=False, x=m: self._del_minutes(x))
            bl.addWidget(rev)
            bl.addWidget(arch)
            bl.addWidget(bd)
            self.min_table.setCellWidget(i, 5, box)

    def _render_actions(self, reset: bool) -> None:
        q = self.act_search.text().strip().lower()
        st_f = str(self.act_st_filter.currentData() or "")
        rows = [
            a for a in self._actions
            if (not st_f or a.get("status") == st_f)
            and (not q or q in str(a.get("title") or "").lower() or q in str(a.get("assignee_name") or "").lower())
        ]
        self.act_pager.set_total(len(rows), reset_page=reset)
        page = self.act_pager.slice_items(rows)
        self._action_checks = []
        self.act_table.setRowCount(0)
        self.act_table.setRowCount(len(page))
        for i, a in enumerate(page):
            self.act_table.setRowHeight(i, 40)
            aid = int(a["id"])
            chk = CheckBox("", self.act_table)
            cb = QWidget()
            cb.setObjectName("TableCellWrap")
            cl = QHBoxLayout(cb)
            cl.setContentsMargins(8, 0, 0, 0)
            cl.addWidget(chk)
            self._action_checks.append((aid, chk))
            self.act_table.setCellWidget(i, 0, cb)
            self.act_table.setItem(i, 1, QTableWidgetItem(str(a.get("title") or "")))
            self.act_table.setItem(i, 2, QTableWidgetItem(str(a.get("meeting_title") or f"会议 #{a.get('meeting_id')}")))
            self.act_table.setItem(i, 3, QTableWidgetItem(str(a.get("assignee_name") or "未指派")))
            self.act_table.setItem(i, 4, QTableWidgetItem(PRIORITY_LABELS.get(str(a.get("priority")), "")))
            self.act_table.setItem(i, 5, QTableWidgetItem(ACTION_STATUS_LABELS.get(str(a.get("status")), "")))
            self.act_table.setItem(i, 6, QTableWidgetItem(str(a.get("due_date") or "—")))
            self.act_table.setCellWidget(i, 7, self._crud_btns(lambda _=False, x=a: self._edit_action(x), lambda _=False, x=a: self._del_action(x)))

    def _render_runs(self, reset: bool) -> None:
        q = self.run_search.text().strip().lower()
        tp_f = str(self.run_type_filter.currentData() or "")
        rows = [
            r for r in self._runs
            if (not tp_f or r.get("task_type") == tp_f)
            and (
                not q
                or q in str(r.get("meeting_title") or "").lower()
                or q in str(r.get("output_summary") or "").lower()
                or q in str(r.get("input_summary") or "").lower()
            )
        ]
        self.run_pager.set_total(len(rows), reset_page=reset)
        page = self.run_pager.slice_items(rows)
        self.run_table.setRowCount(0)
        self.run_table.setRowCount(len(page))
        for i, r in enumerate(page):
            self.run_table.setRowHeight(i, 40)
            tt = str(r.get("task_type") or "")
            self.run_table.setItem(i, 0, QTableWidgetItem(AGENT_TASK_LABELS.get(tt, tt)))
            self.run_table.setItem(i, 1, QTableWidgetItem(str(r.get("meeting_title") or "全局")))
            self.run_table.setItem(i, 2, QTableWidgetItem(str(r.get("status") or "")))
            self.run_table.setItem(i, 3, QTableWidgetItem(str(r.get("output_summary") or "")[:64]))
            traces = r.get("tool_traces") or safe_json_list(r.get("tool_traces_json"))
            self.run_table.setItem(i, 4, QTableWidgetItem(f"{len(traces)} 步"))
            self.run_table.setItem(i, 5, QTableWidgetItem(format_datetime(r.get("created_at"))))
            btn = PushButton("轨迹", self.run_table)
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _=False, x=r: _AgentRunDetailDialog(x, self.window()).exec())
            self.run_table.setCellWidget(i, 6, btn)

    def _render_settings(self) -> None:
        s = self._settings
        self.llm_url.setText(str(s.get("llm_base_url") or ""))
        self.llm_model.setText(str(s.get("llm_model") or ""))
        self.llm_key.clear()
        self.llm_key.setPlaceholderText("已配置 LLM 密钥（留空保持不变）" if s.get("has_llm_api_key") else "未配置密钥，使用本地规则提取纪要")

        self.emb_url.setText(str(s.get("embedding_base_url") or ""))
        self.emb_model.setText(str(s.get("embedding_model") or ""))
        self.emb_key.clear()
        self.emb_key.setPlaceholderText("已配置 Embedding 密钥（留空不变）" if s.get("has_embedding_api_key") else "留空则自动回退本地 Hybrid RAG")

        raw_mode = str(s.get("asr_mode") or "local").strip().lower()
        norm_mode = (
            "openai_whisper"
            if raw_mode in {"api", "whisper_api", "openai", "whisper", "external", "openai_whisper"}
            else "faster_whisper"
            if raw_mode in {"faster-whisper", "local_whisper", "faster_whisper"}
            else "local"
        )
        for i in range(self.asr_mode.count()):
            if self.asr_mode.itemData(i) == norm_mode:
                self.asr_mode.setCurrentIndex(i)
                break
        self.asr_url.setText(str(s.get("asr_base_url") or ""))
        self.asr_model.setText(str(s.get("asr_model") or ""))
        self.asr_key.clear()
        self.asr_key.setPlaceholderText("已配置 ASR 密钥（留空不变）" if s.get("has_asr_api_key") else "云端 ASR API Key")

        for cb, k in ((self.def_src_lang, "default_language"), (self.def_tgt_lang, "default_target_language")):
            for i in range(cb.count()):
                if cb.itemData(i) == s.get(k):
                    cb.setCurrentIndex(i)
                    break

        db_path = self._locate_db_path()
        ver = str(self._health.get("app_version") or self._health.get("version") or "2.4.0")
        db_bytes = int(self._health.get("db_size_bytes") or 0)
        if db_bytes <= 0 and db_path and db_path.exists():
            db_bytes = db_path.stat().st_size
        kb = db_bytes / 1024.0
        if db_path:
            # Insert zero-width break spaces after path separators so long Windows paths wrap inside the card
            wrapped_path = str(db_path).replace("\\", "\\\u200b").replace("/", "/\u200b")
            self.db_info_lbl.setToolTip(str(db_path))
            self.db_info_lbl.setText(
                f"应用版本：v{ver}\n数据库文件：{wrapped_path}\n当前体积：{kb:.1f} KB\n离线引擎：内置就绪"
            )
        else:
            self.db_info_lbl.setToolTip("")
            self.db_info_lbl.setText(f"应用版本：v{ver}\n本地 SQLite 数据库运行正常。")

    @staticmethod
    def _crud_btns(on_edit, on_del) -> QWidget:
        box = QWidget()
        box.setObjectName("TableCellWrap")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(6)
        be = TransparentToolButton(FIF.EDIT, box)
        be.clicked.connect(on_edit)
        bd = TransparentToolButton(FIF.DELETE, box)
        bd.clicked.connect(on_del)
        lay.addWidget(be)
        lay.addWidget(bd)
        lay.addStretch(1)
        return box

    # ---- CRUD Handlers ----
    def _edit_org(self, org: dict[str, Any] | None) -> None:
        dlg = _OrgEditDialog(self._orgs, org=org, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_organization if org else self._client.create_organization
        args = (int(org["id"]), dlg.get_payload()) if org else (dlg.get_payload(),)
        self._workers.run(fn, *args, on_ok=lambda _: (toast_success(self, "组织信息已保存"), self.refresh_data()), on_err=lambda e: toast_error(self, "保存失败", format_error(e)))

    def _del_org(self, org: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除组织", f"确定删除组织“{org.get('name')}”吗？", yes_text="删除"):
            self._workers.run(self._client.delete_organization, int(org["id"]), on_ok=lambda _: (toast_success(self, "已删除组织"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

    def _edit_room(self, room: dict[str, Any] | None) -> None:
        dlg = _RoomEditDialog(self._orgs, room=room, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_room if room else self._client.create_room
        args = (int(room["id"]), dlg.get_payload()) if room else (dlg.get_payload(),)
        self._workers.run(fn, *args, on_ok=lambda _: (toast_success(self, "会议室信息已保存"), self.refresh_data()), on_err=lambda e: toast_error(self, "保存失败", format_error(e)))

    def _del_room(self, room: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除会议室", f"确定删除会议室“{room.get('name')}”吗？", yes_text="删除"):
            self._workers.run(self._client.delete_room, int(room["id"]), on_ok=lambda _: (toast_success(self, "已删除会议室"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

    def _edit_part(self, p: dict[str, Any] | None) -> None:
        dlg = _ParticipantEditDialog(self._orgs, p=p, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_participant if p else self._client.create_participant
        args = (int(p["id"]), dlg.get_payload()) if p else (dlg.get_payload(),)
        self._workers.run(fn, *args, on_ok=lambda _: (toast_success(self, "参会人已保存"), self.refresh_data()), on_err=lambda e: toast_error(self, "保存失败", format_error(e)))

    def _del_part(self, p: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除参会人", f"确定删除参会人“{p.get('name')}”吗？", yes_text="删除"):
            self._workers.run(self._client.delete_participant, int(p["id"]), on_ok=lambda _: (toast_success(self, "已删除参会人"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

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
                if confirm_dialog(self, "会议室排期冲突", f"{exc}\n\n是否强制覆盖冲突并保存？", yes_text="强制保存"):
                    retry = dict(payload)
                    retry["force_schedule"] = True
                    self._submit_meeting_save(meeting_id, retry)
                    return
            toast_error(self, "保存会议失败", format_error(exc))

        self._workers.run(fn, *args, on_ok=lambda _: (toast_success(self, "会议已保存"), self.refresh_data()), on_err=_err)

    def _del_meeting(self, mid: int, title: str) -> None:
        if confirm_dialog(self, "删除会议", f"确定删除会议“{title}”吗？", yes_text="删除"):
            self._workers.run(self._client.delete_meeting, mid, on_ok=lambda _: (toast_success(self, "已删除会议"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

    def _review_minutes(self, doc: dict[str, Any]) -> None:
        dlg = _MinutesReviewDialog(doc, self.window())
        if dlg.exec():
            self._workers.run(
                self._client.update_admin_minutes,
                int(doc["id"]),
                {"status": dlg.selected_status()},
                on_ok=lambda _: (toast_success(self, "纪要状态已更新"), self.refresh_data()),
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
            self._workers.run(self._client.delete_admin_minutes, int(doc["id"]), on_ok=lambda _: (toast_success(self, "已删除纪要"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

    def _edit_action(self, item: dict[str, Any] | None) -> None:
        if not self._meetings:
            toast_warning(self, "请先创建至少一场会议")
            return
        dlg = _AdminActionEditDialog(self._meetings, item=item, parent=self.window())
        if not dlg.exec():
            return
        fn = self._client.update_action_item if item else self._client.create_action_item
        args = (int(item["id"]), dlg.get_payload()) if item else (dlg.get_payload(),)
        self._workers.run(fn, *args, on_ok=lambda _: (toast_success(self, "待办已保存"), self.refresh_data()), on_err=lambda e: toast_error(self, "保存失败", format_error(e)))

    def _del_action(self, item: dict[str, Any]) -> None:
        if confirm_dialog(self, "删除待办", f"确定删除待办“{item.get('title')}”吗？", yes_text="删除"):
            self._workers.run(self._client.delete_action_item, int(item["id"]), on_ok=lambda _: (toast_success(self, "已删除待办"), self.refresh_data()), on_err=lambda e: toast_error(self, "删除失败", format_error(e)))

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
            on_ok=lambda r: (toast_success(self, f"已批量更新 {r.get('updated_count', len(ids))} 项待办"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "批量操作失败", format_error(e)),
        )

    # ---- Settings & Local Maintenance ----
    def _build_settings_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "llm_base_url": self.llm_url.text().strip(),
            "llm_model": self.llm_model.text().strip(),
            "embedding_base_url": self.emb_url.text().strip(),
            "embedding_model": self.emb_model.text().strip(),
            "asr_mode": self.asr_mode.currentData() or "local",
            "asr_base_url": self.asr_url.text().strip(),
            "asr_model": self.asr_model.text().strip(),
            "default_language": self.def_src_lang.currentData() or "zh",
            "default_target_language": self.def_tgt_lang.currentData() or "en",
        }
        if self.llm_key.text().strip():
            payload["llm_api_key"] = self.llm_key.text().strip()
        if self.emb_key.text().strip():
            payload["embedding_api_key"] = self.emb_key.text().strip()
        if self.asr_key.text().strip():
            payload["asr_api_key"] = self.asr_key.text().strip()
        return payload

    def _save_settings(self) -> None:
        self.save_cfg_btn.setEnabled(False)
        self._workers.run(
            self._client.update_settings,
            self._build_settings_payload(),
            on_ok=lambda s: (setattr(self, "_settings", s), self._render_settings(), toast_success(self, "系统设置已保存")),
            on_err=lambda e: toast_error(self, "保存设置失败", format_error(e)),
            on_finally=lambda: self.save_cfg_btn.setEnabled(True),
        )

    def _test_conn(self, target: str) -> None:
        payload = self._build_settings_payload()
        payload["target"] = target
        self.conn_result_lbl.setText(f"正在检测 {target.upper()} 连通性…")

        def _ok(res: dict[str, Any]) -> None:
            ok = bool(res.get("ok"))
            msg = str(res.get("message") or ("连通正常" if ok else "连通异常"))
            self.conn_result_lbl.setText(f"[{target.upper()}] {msg}")
            if ok:
                toast_success(self, f"{target.upper()} 连通性检测通过", msg)
            else:
                toast_warning(self, f"{target.upper()} 检测提示", msg)

        self._workers.run(
            self._client.test_connection,
            payload,
            on_ok=_ok,
            on_err=lambda e: (self.conn_result_lbl.setText(format_error(e)), toast_error(self, "连通检测失败", format_error(e))),
        )

    def _clear_api_keys(self) -> None:
        if not confirm_dialog(
            self,
            "清空已存 API 密钥",
            "确定清除本地保存的 LLM、Embedding 与 ASR API Key 吗？（清除后将自动回退本地离线智能引擎）",
            yes_text="确认清空",
        ):
            return
        self._workers.run(
            self._client.update_settings,
            {"llm_api_key": "", "embedding_api_key": "", "asr_api_key": ""},
            on_ok=lambda s: (setattr(self, "_settings", s), self._render_settings(), toast_success(self, "已清空所有外部 API 密钥")),
            on_err=lambda e: toast_error(self, "清空密钥失败", format_error(e)),
        )

    def _locate_db_path(self) -> Path | None:
        health_dir = str(self._health.get("data_dir") or "").strip()
        if health_dir:
            return Path(health_dir) / "meetingmind.db"
        env_url = os.environ.get("MEETINGMIND_DATABASE_URL", "")
        if env_url.startswith("sqlite:///"):
            return Path(env_url.replace("sqlite:///", "", 1))
        data_dir = os.environ.get("MEETINGMIND_DATA_DIR", "").strip()
        if data_dir:
            return Path(data_dir) / "data" / "meetingmind.db"
        if getattr(sys, "frozen", False):
            local_app = os.environ.get("LOCALAPPDATA", "").strip() or str(Path.home() / "AppData" / "Local")
            return Path(local_app) / "MeetingMind" / "data" / "meetingmind.db"
        return Path(__file__).resolve().parents[2] / "backend" / "data" / "meetingmind.db"

    def _open_data_dir(self) -> None:
        db = self._locate_db_path()
        folder = db.parent if db else Path.cwd()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))
        except Exception as exc:
            toast_warning(self, "无法打开目录", str(exc))

    def _backup_sqlite_db(self) -> None:
        db = self._locate_db_path()
        if not db or not db.exists():
            toast_warning(self, "未找到本地 SQLite 数据库文件")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest, _ = QFileDialog.getSaveFileName(self, "热备 SQLite 数据库", f"meetingmind_backup_{stamp}.db", "SQLite DB (*.db)")
        if not dest:
            return
        try:
            src_conn = sqlite3.connect(str(db))
            dst_conn = sqlite3.connect(dest)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            toast_success(self, "数据库热备成功", Path(dest).name)
        except Exception:
            shutil.copy2(db, dest)
            toast_success(self, "数据库备份完成", Path(dest).name)

    def _reset_demo_data(self) -> None:
        if not confirm_dialog(
            self,
            "恢复默认演示数据",
            "此操作将清空当前数据库并重建完整的企业会议、高校课堂与访谈演示库。确定继续吗？",
            yes_text="确认重置",
        ):
            return
        self._workers.run(
            self._client.reset_demo_data,
            on_ok=lambda r: (
                toast_success(self, "演示数据已重置", str(r.get("message") or "")),
                self.refresh_data(),
                self.demo_reset_completed.emit(),
            ),
            on_err=lambda e: toast_error(self, "重置失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

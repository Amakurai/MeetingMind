"""Dialogs used by the Admin & Analytics Console view."""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, ComboBox, LineEdit, MessageBoxBase, PlainTextEdit,
    PrimaryPushButton, PushButton, SegmentedWidget, SpinBox, SubtitleLabel, TableWidget,
)

from qt_frontend.theme import (
    ACTION_STATUS_LABELS, AGENT_TASK_LABELS, MINUTES_STATUS_LABELS,
    PRIORITY_LABELS, apply_dialog_qss, apply_surface_qss, format_datetime,
    render_markdown_html, safe_json_list, ui_font,
)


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
    """Create or edit/review a meeting minutes document inside Admin Management."""

    def __init__(
        self,
        doc: dict[str, Any] | None,
        parent: QWidget | None = None,
        *,
        meetings: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._doc = doc
        is_edit = doc is not None
        self.viewLayout.addWidget(
            SubtitleLabel(
                f"编辑与审阅纪要 — {doc.get('title', '')}" if is_edit else "新建会议纪要",
                self,
            )
        )

        form = QFormLayout()
        self.meeting_combo = ComboBox(self)
        if not is_edit:
            for m in meetings or []:
                self.meeting_combo.addItem(
                    f"#{m['id']}  {m.get('title') or ''}",
                    userData=int(m["id"]),
                )
            self.meeting_combo.currentIndexChanged.connect(self._sync_default_title)
            form.addRow("所属会议 *", self.meeting_combo)

        self.title_edit = LineEdit(self)
        self.title_edit.setPlaceholderText("例如：Q3 项目评审会议纪要")
        self.status_combo = ComboBox(self)
        for c, l in MINUTES_STATUS_LABELS.items():
            self.status_combo.addItem(l, userData=c)

        self.summary_edit = PlainTextEdit(self)
        self.summary_edit.setPlaceholderText("填写会议核心摘要…")
        self.summary_edit.setFixedHeight(74)

        self.md_edit = PlainTextEdit(self)
        self.md_edit.setPlaceholderText("填写或修订 Markdown 格式会议纪要正文…")
        self.md_edit.setMinimumHeight(180)

        form.addRow("纪要标题 *", self.title_edit)
        form.addRow("流转状态", self.status_combo)
        form.addRow("核心摘要", self.summary_edit)
        form.addRow("纪要正文", self.md_edit)
        self.viewLayout.addLayout(form)

        if is_edit and doc is not None:
            self.title_edit.setText(str(doc.get("title") or ""))
            self.summary_edit.setPlainText(str(doc.get("summary") or ""))
            self.md_edit.setPlainText(str(doc.get("markdown_content") or ""))
            for i in range(self.status_combo.count()):
                if self.status_combo.itemData(i) == doc.get("status"):
                    self.status_combo.setCurrentIndex(i)
                    break
            meeting_label = doc.get("meeting_title") or f"会议 #{doc.get('meeting_id')}"
            ver_hint = CaptionLabel(
                f"当前版本：v{doc.get('current_version', 1)} · 所属会议：{meeting_label}"
                "（保存正文变更将自动递增版本号）",
                self,
            )
            ver_hint.setWordWrap(True)
            self.viewLayout.addWidget(ver_hint)
        else:
            self._sync_default_title()

        self.yesButton.setText("保存纪要" if is_edit else "创建纪要")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(680)
        apply_dialog_qss(self.widget)

    def _sync_default_title(self) -> None:
        if self._doc is not None:
            return
        if self.title_edit.text().strip():
            return
        txt = self.meeting_combo.currentText()
        if "  " in txt:
            self.title_edit.setText(f"{txt.split('  ', 1)[1].strip()} - 会议纪要")

    def validate(self) -> bool:
        if not self.title_edit.text().strip():
            return False
        if self._doc is None and self.meeting_combo.currentData() is None:
            return False
        return True

    def selected_status(self) -> str:
        return str(self.status_combo.currentData() or "draft")

    def get_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "title": self.title_edit.text().strip(),
            "summary": self.summary_edit.toPlainText().strip(),
            "markdown_content": self.md_edit.toPlainText(),
            "status": self.selected_status(),
            "change_note": "后台管理维护纪要",
        }
        if self._doc is None:
            payload["meeting_id"] = int(self.meeting_combo.currentData())
        return payload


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
        viewer.setMinimumHeight(180)
        viewer.setHtml(render_markdown_html("\n\n".join(md_lines)))
        self.viewLayout.addWidget(viewer)
        self.yesButton.setText("关闭")
        self.cancelButton.setVisible(False)
        self.widget.setMinimumWidth(620)
        apply_dialog_qss(self.widget)



# Public class aliases.
OrgEditDialog = _OrgEditDialog
RoomEditDialog = _RoomEditDialog
ParticipantEditDialog = _ParticipantEditDialog
MinutesReviewDialog = _MinutesReviewDialog
AdminActionEditDialog = _AdminActionEditDialog
AgentDefinitionsDialog = _AgentDefinitionsDialog
AgentRunDetailDialog = _AgentRunDetailDialog

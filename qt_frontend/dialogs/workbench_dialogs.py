"""Dialogs used by the Meeting Workbench view."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QFormLayout, QWidget
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, LineEdit, MessageBoxBase, PlainTextEdit, SubtitleLabel,
)

from qt_frontend.theme import ACTION_STATUS_LABELS, PRIORITY_LABELS, apply_dialog_qss


class _ImportTextDialog(MessageBoxBase):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("批量导入会议对话文本", self))
        self.viewLayout.addWidget(CaptionLabel("支持每行“说话人: 内容”或纯文本，自动切分时间戳并入库。", self))
        form = QFormLayout()
        self.speaker_edit = LineEdit(self)
        self.speaker_edit.setText("发言人")
        self.raw_edit = PlainTextEdit(self)
        self.raw_edit.setPlaceholderText("例如：\n张磊: 先过一下仓储系统 v3.4 联调进度。\n李敏: 后端幂等键校验已经完成。")
        self.raw_edit.setMinimumHeight(200)
        self.replace_chk = CheckBox("清空当前已有转写后再导入", self)
        self.translate_chk = CheckBox("导入时自动生成双语译文", self)
        form.addRow("默认说话人", self.speaker_edit)
        form.addRow("对话正文 *", self.raw_edit)
        form.addRow("", self.replace_chk)
        form.addRow("", self.translate_chk)
        self.viewLayout.addLayout(form)
        self.yesButton.setText("开始导入")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.raw_edit.toPlainText().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_edit.toPlainText().strip(),
            "default_speaker": self.speaker_edit.text().strip() or "发言人",
            "replace_existing": bool(self.replace_chk.isChecked()),
            "auto_translate": bool(self.translate_chk.isChecked()),
        }


class _BatchSpeakerDialog(MessageBoxBase):
    def __init__(self, speakers: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("批量替换说话人名称", self))
        form = QFormLayout()
        self.from_combo = ComboBox(self)
        self.from_combo.addItem("全部句段（不限原说话人）", userData=None)
        for sp in sorted({s for s in speakers if s}):
            self.from_combo.addItem(sp, userData=sp)
        self.to_edit = LineEdit(self)
        self.to_edit.setPlaceholderText("目标标准姓名，如：张磊 / 李敏")
        form.addRow("原说话人", self.from_combo)
        form.addRow("替换为 *", self.to_edit)
        self.viewLayout.addLayout(form)
        self.yesButton.setText("批量替换")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(440)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.to_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "from_speaker": self.from_combo.currentData(),
            "to_speaker": self.to_edit.text().strip(),
        }


class _ActionItemEditDialog(MessageBoxBase):
    def __init__(self, meeting_id: int, item: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._meeting_id = meeting_id
        self.viewLayout.addWidget(SubtitleLabel("编辑待办事项" if item else "新增待办事项", self))
        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = LineEdit(self)
        self.title_edit.setPlaceholderText("清晰的行动项标题")
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(78)
        self.assignee_edit = LineEdit(self)
        self.assignee_edit.setPlaceholderText("负责人姓名")
        self.due_edit = LineEdit(self)
        self.due_edit.setPlaceholderText("YYYY-MM-DD（可选）")
        self.prio_combo = ComboBox(self)
        for code, lbl in PRIORITY_LABELS.items():
            self.prio_combo.addItem(lbl, userData=code)
        self.status_combo = ComboBox(self)
        for code, lbl in ACTION_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)

        form.addRow("事项标题 *", self.title_edit)
        form.addRow("详细说明", self.desc_edit)
        form.addRow("负责人", self.assignee_edit)
        form.addRow("截止日期", self.due_edit)
        form.addRow("优先级", self.prio_combo)
        form.addRow("流转状态", self.status_combo)
        self.viewLayout.addLayout(form)

        if item:
            self.title_edit.setText(str(item.get("title") or ""))
            self.desc_edit.setPlainText(str(item.get("description") or ""))
            self.assignee_edit.setText(str(item.get("assignee_name") or ""))
            self.due_edit.setText(str(item.get("due_date") or ""))
            self._sel(self.prio_combo, item.get("priority") or "medium")
            self._sel(self.status_combo, item.get("status") or "pending_confirm")
        else:
            self._sel(self.prio_combo, "medium")
            self._sel(self.status_combo, "pending_confirm")

        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(480)
        apply_dialog_qss(self.widget)

    @staticmethod
    def _sel(combo: ComboBox, val: Any) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == val:
                combo.setCurrentIndex(i)
                return

    def validate(self) -> bool:
        return bool(self.title_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "meeting_id": self._meeting_id,
            "title": self.title_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
            "assignee_name": self.assignee_edit.text().strip(),
            "due_date": self.due_edit.text().strip() or None,
            "priority": self.prio_combo.currentData() or "medium",
            "status": self.status_combo.currentData() or "pending_confirm",
        }



# Public class aliases.
ImportTextDialog = _ImportTextDialog
BatchSpeakerDialog = _BatchSpeakerDialog
ActionItemEditDialog = _ActionItemEditDialog

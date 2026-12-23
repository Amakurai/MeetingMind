"""Dialogs used by the Meeting Workbench view."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QDialog, QFormLayout, QHBoxLayout, QTextBrowser, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
)

from qt_frontend.api_client import AutonomousAgentStreamWorker, BackendClient
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    PRIORITY_LABELS,
    apply_dialog_qss,
    apply_surface_qss,
    render_markdown_html,
)
from qt_frontend.ui_utils import toast_error, toast_success, toast_warning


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



class _AutonomousAgentDialog(QDialog):
    """Streaming 9-tool Autonomous Meeting Agent dialog with 1-click closed-loop presets."""

    PRESETS: tuple[tuple[str, str], ...] = (
        (
            "一键全链路闭环",
            "一键全链路闭环：整理转写口语、修正专业术语、生成会议纪要、翻译双语内容并起草跟进邮件草稿",
        ),
        (
            "提取待办 + 英文翻译",
            "检索知识库参考资料、提取本场行动待办并翻译为英文",
        ),
        (
            "SQL 统计 + 双语邮件",
            "用 SQL 统计本场与全库待办分布，并起草中英双语跟进邮件",
        ),
    )

    def __init__(
        self,
        client: BackendClient,
        meeting: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._meeting_id = int(meeting["id"])
        self._worker: AutonomousAgentStreamWorker | None = None
        self._live_traces: list[dict[str, Any]] = []
        self.mutated = False
        self.open_in_hub = False

        self.setWindowTitle(f"自主多工具编排 Agent — {meeting.get('title', '')}")
        screen = self.screen().availableGeometry()
        self.resize(min(780, screen.width() - 24), min(600, screen.height() - 48))
        self.setMinimumSize(620, 460)
        apply_surface_qss(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        root.addWidget(SubtitleLabel("自主多工具编排 Agent（9 大工具自主调度）", self))
        hint = CaptionLabel(
            "输入自然语言复合指令，或点击下方一键预设，Agent 将自动编排转写整理、术语纠偏、RAG 检索、纪要生成、待办抽取、双语翻译、只读 SQL 分析与邮件草稿工具。",
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self._preset_btns: list[PushButton] = []
        for label, prompt_text in self.PRESETS:
            btn = PushButton(label, self)
            btn.setToolTip(prompt_text)
            btn.clicked.connect(lambda _=False, p=prompt_text: self.prompt_edit.setPlainText(p))
            preset_row.addWidget(btn)
            self._preset_btns.append(btn)
        preset_row.addStretch(1)
        root.addLayout(preset_row)

        self.prompt_edit = PlainTextEdit(self)
        self.prompt_edit.setPlainText(self.PRESETS[0][1])
        self.prompt_edit.setFixedHeight(78)
        self.prompt_edit.setPlaceholderText("例如：先修正转写术语，再生成纪要、翻译双语并起草跟进邮件…")
        root.addWidget(self.prompt_edit)

        ctl_row = QHBoxLayout()
        ctl_row.setSpacing(8)
        self.status_lbl = StrongBodyLabel("就绪：点击「开始自主执行」实时调度工具", self)
        self.hub_btn = PushButton(FIF.CHAT, "打开独立对话页", self)
        self.hub_btn.setToolTip("切换到独立的「AI Agent」模块，以多轮对话方式继续沟通和执行本场会议任务")
        self.hub_btn.clicked.connect(self._switch_to_hub)
        self.run_btn = PrimaryPushButton(FIF.ROBOT, "开始自主执行", self)
        self.run_btn.clicked.connect(self._start_run)
        self.close_btn = PushButton("关闭", self)
        self.close_btn.clicked.connect(self.close)
        ctl_row.addWidget(self.status_lbl, 1)
        ctl_row.addWidget(self.hub_btn)
        ctl_row.addWidget(self.run_btn)
        ctl_row.addWidget(self.close_btn)
        root.addLayout(ctl_row)

        self.progress = ProgressBar(self)
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        self.result_browser = QTextBrowser(self)
        self.result_browser.setObjectName("MarkdownViewer")
        self.result_browser.setPlainText("执行过程与各工具调用耗时将在此实时呈现。")
        root.addWidget(self.result_browser, 1)

    def _set_running(self, running: bool) -> None:
        self.run_btn.setEnabled(not running)
        self.hub_btn.setEnabled(not running)
        self.prompt_edit.setEnabled(not running)
        for btn in self._preset_btns:
            btn.setEnabled(not running)
        self.progress.setVisible(running)

    def _switch_to_hub(self) -> None:
        self.open_in_hub = True
        self.accept()

    def _start_run(self) -> None:
        instruction = self.prompt_edit.toPlainText().strip()
        if not instruction:
            toast_warning(self, "请输入 Agent 指令")
            return
        if self._worker is not None and self._worker.isRunning():
            return
        self._live_traces = []
        self._set_running(True)
        self.progress.setValue(10)
        self.status_lbl.setText("正在规划并流式调度工具…")
        self.result_browser.setPlainText("正在连接自主编排引擎…")

        worker = AutonomousAgentStreamWorker(self._client.api_base, self._meeting_id, instruction, max_steps=6)
        self._worker = worker
        worker.step_progress.connect(self._on_step)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        worker.start()

    def _on_step(self, _idx: int, trace: dict[str, Any]) -> None:
        step_no = trace.get("step")
        tool_name = trace.get("tool")
        updated = False
        for i, item in enumerate(self._live_traces):
            if item.get("step") == step_no and item.get("tool") == tool_name:
                self._live_traces[i] = trace
                updated = True
                break
        if not updated:
            self._live_traces.append(trace)
        done_cnt = sum(1 for t in self._live_traces if t.get("status") != "running")
        self.progress.setValue(min(92, 15 + done_cnt * 16))
        self.status_lbl.setText(f"{trace.get('label') or tool_name}：{trace.get('summary') or ''}")
        lines = ["### 实时工具调度进度", ""]
        for t in self._live_traces:
            st = "⏳" if t.get("status") == "running" else ("❌" if t.get("status") == "error" else "✅")
            ms = f" ({t.get('duration_ms')} ms)" if t.get("status") != "running" and t.get("duration_ms") is not None else ""
            lines.append(f"- {st} **{t.get('label') or t.get('tool')}**{ms}：{t.get('summary') or ''}")
        self.result_browser.setHtml(render_markdown_html("\n".join(lines)))

    def _on_completed(self, result: dict[str, Any]) -> None:
        self._client.mark_mutated()
        self.mutated = True
        self._set_running(False)
        self.progress.setValue(100)
        tools = result.get("executed_tools") or []
        mode = "LLM Function-Calling" if result.get("mode") == "llm_function_calling" else "离线意图规划器"
        self.status_lbl.setText(f"完成（{mode} · 共执行 {len(tools)} 个工具）")
        lines = [f"### 执行总结（{mode}）", "", str(result.get("answer") or "执行完成。"), "", "### 工具调用轨迹", ""]
        for t in result.get("tool_traces") or self._live_traces:
            st = "❌" if t.get("status") == "error" else "✅"
            lines.append(
                f"- {st} `#{t.get('step', '')}` **{t.get('label') or t.get('tool')}** ({t.get('duration_ms', 0)} ms)：{t.get('summary') or ''}"
            )
        self.result_browser.setHtml(render_markdown_html("\n".join(lines)))
        toast_success(self, f"自主 Agent 执行完成（{len(tools)} 步）")

    def _on_failed(self, _code: int, message: str) -> None:
        self._set_running(False)
        self.status_lbl.setText("执行失败")
        self.result_browser.setPlainText(f"自主调度失败：{message}")
        toast_error(self, "自主调度失败", message)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1500)
        super().closeEvent(event)


# Public class aliases.
ImportTextDialog = _ImportTextDialog
BatchSpeakerDialog = _BatchSpeakerDialog
ActionItemEditDialog = _ActionItemEditDialog
AutonomousAgentDialog = _AutonomousAgentDialog

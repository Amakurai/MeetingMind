"""Native Fluent Follow-up Email Draft Generator, Editor, .eml Exporter & mailto Launcher."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    SubtitleLabel,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.theme import apply_surface_qss, make_hline, render_markdown_html
from qt_frontend.ui_utils import (
    WorkerPool,
    confirm_dialog,
    format_error,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)


class EmailDraftDialog(QDialog):
    """Generate, edit, preview, save, delete, export .eml, and launch system mailto for meeting follow-up emails."""

    def __init__(
        self,
        client: BackendClient,
        meeting: dict[str, Any],
        parent: QWidget | None = None,
        *,
        auto_generate: bool = False,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._meeting_id = int(meeting["id"])
        self._workers = WorkerPool()
        self._drafts: list[dict[str, Any]] = []
        self._current_draft_id: int | None = None

        self.setWindowTitle(f"会后跟进邮件草稿 — {meeting.get('title', '')}")
        screen = self.screen().availableGeometry()
        self.resize(min(840, screen.width() - 24), min(660, screen.height() - 48))
        self.setMinimumSize(680, 520)
        apply_surface_qss(self)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        root.addWidget(SubtitleLabel("会后跟进邮件草稿与导出", self))

        # Generation toolbar
        gen_row = QHBoxLayout()
        gen_row.setSpacing(8)
        self.lang_combo = ComboBox(self)
        self.lang_combo.addItem("中文邮件", userData="zh")
        self.lang_combo.addItem("English", userData="en")
        self.lang_combo.addItem("中英双语", userData="bilingual")
        self.lang_combo.setFixedWidth(120)

        self.note_edit = LineEdit(self)
        self.note_edit.setPlaceholderText("附加要求（可选，如：强调本周五前完成联调验收）")

        self.gen_btn = PrimaryPushButton(FIF.ROBOT, "生成邮件草稿", self)
        self.gen_btn.clicked.connect(self._generate_draft)

        gen_row.addWidget(self.lang_combo)
        gen_row.addWidget(self.note_edit, 1)
        gen_row.addWidget(self.gen_btn)
        root.addLayout(gen_row)

        # Participant quick-add email chips
        part_emails: list[tuple[str, str]] = []
        for mp in meeting.get("participants") or []:
            info = mp.get("participant") if isinstance(mp.get("participant"), dict) else mp
            em = str((info or {}).get("email") or "").strip()
            nm = str((info or {}).get("name") or "").strip()
            if em:
                part_emails.append((nm or em, em))
        if part_emails:
            chip_row = QHBoxLayout()
            chip_row.setSpacing(6)
            chip_row.addWidget(CaptionLabel("快捷添加参会人邮箱：", self))
            for name, email in part_emails[:6]:
                btn = PushButton(f"+ {name}", self)
                btn.setFixedHeight(26)
                btn.setToolTip(email)
                btn.clicked.connect(lambda _=False, em=email: self._append_recipient(em))
                chip_row.addWidget(btn)
            chip_row.addStretch(1)
            root.addLayout(chip_row)

        root.addWidget(make_hline())

        # Saved drafts selector
        sw_row = QHBoxLayout()
        sw_row.setSpacing(8)
        sw_row.addWidget(CaptionLabel("历史草稿：", self))
        self.draft_combo = ComboBox(self)
        self.draft_combo.setMinimumWidth(260)
        self.draft_combo.currentIndexChanged.connect(self._on_draft_selected)
        self.delete_btn = PushButton(FIF.DELETE, "删除草稿", self)
        self.delete_btn.clicked.connect(self._delete_current_draft)
        sw_row.addWidget(self.draft_combo, 1)
        sw_row.addWidget(self.delete_btn)
        root.addLayout(sw_row)

        # Form fields
        form = QFormLayout()
        form.setSpacing(8)
        self.recipients_edit = LineEdit(self)
        self.recipients_edit.setPlaceholderText("多个收件人邮箱以英文逗号分隔")
        self.subject_edit = LineEdit(self)
        self.subject_edit.setPlaceholderText("邮件主题")
        form.addRow("收件人", self.recipients_edit)
        form.addRow("邮件主题", self.subject_edit)
        root.addLayout(form)

        # Edit / Preview toggle
        mode_row = QHBoxLayout()
        self.mode_seg = SegmentedWidget(self)
        self.mode_seg.addItem("edit", "正文编辑", lambda: self._switch_mode(0))
        self.mode_seg.addItem("preview", "排版预览", lambda: self._switch_mode(1))
        self.mode_seg.setCurrentItem("edit")
        mode_row.addWidget(self.mode_seg)
        mode_row.addStretch(1)
        root.addLayout(mode_row)

        self.body_stack = QStackedWidget(self)
        self.body_edit = PlainTextEdit(self)
        self.body_edit.setPlaceholderText("点击上方“生成邮件草稿”或直接撰写会后跟进邮件正文…")
        self.body_preview = QTextBrowser(self)
        self.body_preview.setObjectName("MarkdownViewer")
        self.body_stack.addWidget(self.body_edit)
        self.body_stack.addWidget(self.body_preview)
        root.addWidget(self.body_stack, 1)

        # Action footer
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.save_btn = PrimaryPushButton(FIF.SAVE, "保存修改", self)
        self.save_btn.clicked.connect(self._save_draft)
        self.eml_btn = PushButton(FIF.DOWNLOAD, "导出 .eml", self)
        self.eml_btn.clicked.connect(self._export_eml)
        self.copy_btn = PushButton(FIF.COPY, "复制全文", self)
        self.copy_btn.clicked.connect(self._copy_text)
        self.mailto_btn = PushButton(FIF.MAIL, "系统邮件客户端打开", self)
        self.mailto_btn.clicked.connect(self._open_mailto)
        self.close_btn = PushButton("关闭", self)
        self.close_btn.clicked.connect(self.close)

        foot.addWidget(self.save_btn)
        foot.addWidget(self.eml_btn)
        foot.addWidget(self.copy_btn)
        foot.addWidget(self.mailto_btn)
        foot.addStretch(1)
        foot.addWidget(self.close_btn)
        root.addLayout(foot)

        self._sync_buttons()
        if auto_generate:
            self._generate_draft()
        else:
            self._load_drafts()

    def _switch_mode(self, idx: int) -> None:
        if idx == 1:
            self.body_preview.setHtml(render_markdown_html(self.body_edit.toPlainText()))
        self.body_stack.setCurrentIndex(idx)

    def _append_recipient(self, email: str) -> None:
        cur = [e.strip() for e in self.recipients_edit.text().split(",") if e.strip()]
        if email not in cur:
            cur.append(email)
            self.recipients_edit.setText(", ".join(cur))

    def _load_drafts(self, select_id: int | None = None) -> None:
        def _ok(drafts: list[dict[str, Any]]) -> None:
            self._drafts = drafts or []
            self.draft_combo.blockSignals(True)
            self.draft_combo.clear()
            for d in self._drafts:
                did = int(d["id"])
                subj = str(d.get("subject") or f"草稿 #{did}")[:44]
                lang = str(d.get("language") or "zh")
                self.draft_combo.addItem(f"[{lang}] {subj}", userData=did)
            self.draft_combo.blockSignals(False)
            if self._drafts:
                idx = 0
                if select_id is not None:
                    for i, d in enumerate(self._drafts):
                        if int(d["id"]) == select_id:
                            idx = i
                            break
                self.draft_combo.setCurrentIndex(idx)
                self._apply_draft(self._drafts[idx])
            else:
                self._current_draft_id = None
                self.recipients_edit.clear()
                self.subject_edit.clear()
                self.body_edit.clear()
                self.body_preview.clear()
                self._sync_buttons()

        self._workers.run(
            self._client.list_email_drafts,
            self._meeting_id,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "加载邮件草稿失败", format_error(e)),
        )

    def _on_draft_selected(self, idx: int) -> None:
        if 0 <= idx < len(self._drafts):
            self._apply_draft(self._drafts[idx])

    def _apply_draft(self, d: dict[str, Any]) -> None:
        self._current_draft_id = int(d["id"])
        rec = d.get("recipients")
        if isinstance(rec, list):
            rec_str = ", ".join(str(x) for x in rec if x)
        else:
            rec_str = str(rec or "")
        self.recipients_edit.setText(rec_str)
        self.subject_edit.setText(str(d.get("subject") or ""))
        body = str(d.get("body_markdown") or d.get("body") or "")
        self.body_edit.setPlainText(body)
        if self.body_stack.currentIndex() == 1:
            self.body_preview.setHtml(render_markdown_html(body))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has = self._current_draft_id is not None
        self.save_btn.setEnabled(has)
        self.eml_btn.setEnabled(has)
        self.delete_btn.setEnabled(has)

    def _generate_draft(self) -> None:
        self.gen_btn.setEnabled(False)
        self.gen_btn.setText("正在生成…")
        recs_str = ", ".join(x.strip() for x in self.recipients_edit.text().split(",") if x.strip())
        payload = {
            "language": self.lang_combo.currentData() or "zh",
            "custom_note": self.note_edit.text().strip(),
            "recipients": recs_str or None,
        }

        def _ok(res: dict[str, Any]) -> None:
            self.mode_seg.setCurrentItem("preview")
            self._switch_mode(1)
            toast_success(self, "已生成草稿，尚未发送")
            self._load_drafts(select_id=int(res["id"]) if res.get("id") else None)

        def _err(e: Any) -> None:
            toast_error(self, "生成邮件草稿失败", format_error(e))

        def _fin() -> None:
            self.gen_btn.setEnabled(True)
            self.gen_btn.setText("生成邮件草稿")

        self._workers.run(
            self._client.generate_email_draft,
            self._meeting_id,
            payload,
            on_ok=_ok,
            on_err=_err,
            on_finally=_fin,
        )

    def _save_draft(self) -> None:
        if self._current_draft_id is None:
            return
        subject = self.subject_edit.text().strip()
        if not subject:
            toast_warning(self, "请填写邮件主题", "邮件主题不能为空。")
            self.subject_edit.setFocus()
            return
        recs_str = ", ".join(x.strip() for x in self.recipients_edit.text().split(",") if x.strip())
        payload = {
            "subject": subject,
            "recipients": recs_str,
            "body_markdown": self.body_edit.toPlainText(),
        }

        def _ok(res: dict[str, Any]) -> None:
            toast_success(self, "已保存草稿修改")
            self._load_drafts(select_id=self._current_draft_id)

        self._workers.run(
            self._client.update_email_draft,
            self._meeting_id,
            self._current_draft_id,
            payload,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
        )

    def _delete_current_draft(self) -> None:
        if self._current_draft_id is None:
            return
        if not confirm_dialog(self, "删除邮件草稿", "确定要删除当前选中的跟进邮件草稿吗？", yes_text="删除"):
            return
        did = self._current_draft_id
        self._workers.run(
            self._client.delete_email_draft,
            self._meeting_id,
            did,
            on_ok=lambda _: (toast_success(self, "已删除草稿"), self._load_drafts()),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def _export_eml(self) -> None:
        if self._current_draft_id is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出标准 EML 邮件文件", f"meeting_{self._meeting_id}_followup.eml", "EML 邮件 (*.eml)"
        )
        if not path:
            return
        did = self._current_draft_id

        def _ok(raw: bytes) -> None:
            Path(path).write_bytes(raw)
            toast_success(self, "导出成功", f"已保存至 {Path(path).name}")

        self._workers.run(
            self._client.export_email_draft_eml,
            self._meeting_id,
            did,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "导出失败", format_error(e)),
        )

    def _copy_text(self) -> None:
        text = f"主题：{self.subject_edit.text().strip()}\n收件人：{self.recipients_edit.text().strip()}\n\n{self.body_edit.toPlainText()}"
        QApplication.clipboard().setText(text)
        toast_info(self, "已复制到剪贴板")

    def _open_mailto(self) -> None:
        to = quote(self.recipients_edit.text().strip(), safe=",@.")
        subj = quote(self.subject_edit.text().strip())
        body = quote(self.body_edit.toPlainText()[:1800])
        url = f"mailto:{to}?subject={subj}&body={body}"
        if not QDesktopServices.openUrl(QUrl(url)):
            toast_warning(self, "未能唤起系统邮件客户端", "请使用“导出 .eml”或“复制全文”。")

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._workers.wait_all(1000)
        super().closeEvent(event)

"""Dialogs used by the Knowledge Base & Hybrid RAG Center view."""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView,
    QTableWidgetItem, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, CheckBox, ComboBox, FluentIcon as FIF, LineEdit, MessageBoxBase,
    PlainTextEdit, PrimaryPushButton, SubtitleLabel, TableWidget,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.theme import SCENE_LABELS, apply_dialog_qss
from qt_frontend.ui_utils import WorkerPool, format_error, freeze_table, toast_error


class _DocEditDialog(MessageBoxBase):
    def __init__(
        self,
        orgs: list[dict[str, Any]],
        doc: dict[str, Any] | None = None,
        default_category: str = "project_doc",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑知识库文档" if doc else "新建知识库文档", self))
        form = QFormLayout()
        form.setSpacing(8)

        self.title_edit = LineEdit(self)
        self.title_edit.setPlaceholderText("文档标题")
        self.cat_combo = ComboBox(self)
        self.cat_combo.addItem("项目资料", userData="project_doc")
        self.cat_combo.addItem("历史纪要", userData="historical_minutes")
        self.cat_combo.addItem("参考资料", userData="reference")

        self.org_combo = ComboBox(self)
        self.org_combo.addItem("通用 / 不限定组织", userData=None)
        for o in orgs:
            self.org_combo.addItem(str(o.get("name") or ""), userData=int(o["id"]))

        self.tags_edit = LineEdit(self)
        self.tags_edit.setPlaceholderText("逗号分隔标签，如：仓储, 接口, 排期")

        self.content_edit = PlainTextEdit(self)
        self.content_edit.setPlaceholderText("文档正文内容（支持 Markdown 或纯文本，保存后自动建入 Hybrid RAG 索引）")
        self.content_edit.setMinimumHeight(200)

        form.addRow("标题 *", self.title_edit)
        form.addRow("分类", self.cat_combo)
        form.addRow("归属组织", self.org_combo)
        form.addRow("标签", self.tags_edit)
        form.addRow("正文内容", self.content_edit)
        self.viewLayout.addLayout(form)

        if doc:
            self.title_edit.setText(str(doc.get("title") or ""))
            self._select_data(self.cat_combo, doc.get("category") or "project_doc")
            self._select_data(self.org_combo, doc.get("organization_id"))
            self.tags_edit.setText(str(doc.get("tags") or ""))
            self.content_edit.setPlainText(str(doc.get("content") or ""))
        else:
            self._select_data(self.cat_combo, default_category)

        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(580)
        apply_dialog_qss(self.widget)

    @staticmethod
    def _select_data(combo: ComboBox, val: Any) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == val:
                combo.setCurrentIndex(i)
                return

    def validate(self) -> bool:
        return bool(self.title_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "title": self.title_edit.text().strip(),
            "category": self.cat_combo.currentData() or "project_doc",
            "organization_id": self.org_combo.currentData(),
            "tags": self.tags_edit.text().strip(),
            "content": self.content_edit.toPlainText(),
        }


class _GlossaryEditDialog(MessageBoxBase):
    def __init__(self, term: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑专业术语" if term else "新增专业术语", self))
        form = QFormLayout()
        form.setSpacing(8)
        self.src_edit = LineEdit(self)
        self.src_edit.setPlaceholderText("标准术语原文，如：仓储管理系统")
        self.tgt_edit = LineEdit(self)
        self.tgt_edit.setPlaceholderText("标准英文/外文译文，如：WMS")
        self.cat_edit = LineEdit(self)
        self.cat_edit.setPlaceholderText("分类，如：供应链与仓储 / 后端与数据库 / 财务与合规")
        self.aliases_edit = LineEdit(self)
        self.aliases_edit.setPlaceholderText("常见口语别名或 ASR 误识别词（逗号分隔）")
        self.desc_edit = PlainTextEdit(self)
        self.desc_edit.setFixedHeight(78)
        form.addRow("标准术语 *", self.src_edit)
        form.addRow("标准译文", self.tgt_edit)
        form.addRow("专业分类", self.cat_edit)
        form.addRow("别名/纠偏词", self.aliases_edit)
        form.addRow("术语说明", self.desc_edit)
        self.viewLayout.addLayout(form)

        if term:
            self.src_edit.setText(str(term.get("source_term") or ""))
            self.tgt_edit.setText(str(term.get("target_term") or ""))
            self.cat_edit.setText(str(term.get("category") or "general"))
            self.aliases_edit.setText(str(term.get("aliases") or ""))
            self.desc_edit.setPlainText(str(term.get("description") or ""))
        else:
            self.cat_edit.setText("general")

        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(520)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.src_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        return {
            "source_term": self.src_edit.text().strip(),
            "target_term": self.tgt_edit.text().strip(),
            "category": self.cat_edit.text().strip() or "general",
            "aliases": self.aliases_edit.text().strip(),
            "description": self.desc_edit.toPlainText().strip(),
        }


class _TemplateEditDialog(MessageBoxBase):
    def __init__(self, tpl: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("编辑会议纪要模板" if tpl else "新增会议纪要模板", self))
        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = LineEdit(self)
        self.scene_combo = ComboBox(self)
        for code, lbl in SCENE_LABELS.items():
            self.scene_combo.addItem(lbl, userData=code)
        self.desc_edit = LineEdit(self)
        self.sections_edit = PlainTextEdit(self)
        self.sections_edit.setPlaceholderText("每行一个章节标题，例如：\n会议背景与目标\n核心讨论结论\n待办与风险跟踪")
        self.sections_edit.setFixedHeight(100)
        self.prompt_edit = PlainTextEdit(self)
        self.prompt_edit.setPlaceholderText("给纪要 Agent 的风格与侧重点指令（可选）")
        self.prompt_edit.setFixedHeight(80)
        self.default_chk = CheckBox("设为该场景默认模板", self)

        form.addRow("模板名称 *", self.name_edit)
        form.addRow("适用场景", self.scene_combo)
        form.addRow("模板简介", self.desc_edit)
        form.addRow("标准章节", self.sections_edit)
        form.addRow("Prompt 指导", self.prompt_edit)
        form.addRow("", self.default_chk)
        self.viewLayout.addLayout(form)

        if tpl:
            self.name_edit.setText(str(tpl.get("name") or ""))
            for i in range(self.scene_combo.count()):
                if self.scene_combo.itemData(i) == tpl.get("scene_type"):
                    self.scene_combo.setCurrentIndex(i)
                    break
            self.desc_edit.setText(str(tpl.get("description") or ""))
            secs = tpl.get("sections") or []
            lines = [s.get("title", str(s)) if isinstance(s, dict) else str(s) for s in secs]
            self.sections_edit.setPlainText("\n".join(lines))
            self.prompt_edit.setPlainText(str(tpl.get("prompt_instructions") or ""))
            self.default_chk.setChecked(bool(tpl.get("is_default")))

        self.yesButton.setText("保存")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(560)
        apply_dialog_qss(self.widget)

    def validate(self) -> bool:
        return bool(self.name_edit.text().strip())

    def get_payload(self) -> dict[str, Any]:
        secs = [line.strip() for line in self.sections_edit.toPlainText().splitlines() if line.strip()]
        return {
            "name": self.name_edit.text().strip(),
            "scene_type": self.scene_combo.currentData() or "meeting",
            "description": self.desc_edit.text().strip(),
            "sections_schema": json.dumps(secs, ensure_ascii=False),
            "prompt_instructions": self.prompt_edit.toPlainText().strip(),
            "is_default": bool(self.default_chk.isChecked()),
        }


class _GlossarySuggestDialog(MessageBoxBase):
    """Smart Glossary Mining dialog powered by POST /api/knowledge/glossary/suggest."""

    def __init__(
        self,
        client: BackendClient,
        meetings: list[dict[str, Any]],
        on_adopted,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._workers = WorkerPool()
        self._on_adopted = on_adopted

        self.viewLayout.addWidget(SubtitleLabel("智能术语挖掘（从会议转写自动提取候选术语）", self))

        row = QHBoxLayout()
        row.setSpacing(8)
        self.meeting_combo = ComboBox(self)
        for m in meetings:
            self.meeting_combo.addItem(str(m.get("title") or f"会议 #{m['id']}"), userData=int(m["id"]))
        self.mine_btn = PrimaryPushButton(FIF.ROBOT, "开始挖掘", self)
        self.mine_btn.clicked.connect(self._run_mine)
        row.addWidget(self.meeting_combo, 1)
        row.addWidget(self.mine_btn)
        self.viewLayout.addLayout(row)

        self.status_lbl = CaptionLabel("选择一场已有转写内容的会议，自动挖掘高频专业术语并一键收录。", self)
        self.viewLayout.addWidget(self.status_lbl)

        self.table = TableWidget(self)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["候选术语", "建议译文", "频次", "上下文片段", "操作"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(180)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 90)
        self.viewLayout.addWidget(self.table)

        self.yesButton.setText("完成")
        self.cancelButton.setVisible(False)
        self.widget.setMinimumWidth(680)
        apply_dialog_qss(self.widget)

    def _run_mine(self) -> None:
        mid = self.meeting_combo.currentData()
        if mid is None:
            return
        self.mine_btn.setEnabled(False)
        self.status_lbl.setText("正在分析会议转写与现有术语库…")

        def _ok(res: dict[str, Any]) -> None:
            sugs = res.get("suggestions") or []
            self.status_lbl.setText(
                f"已分析 {res.get('analyzed_chars', 0)} 字符，挖掘出 {len(sugs)} 个尚未入库的候选术语。"
            )
            with freeze_table(self.table):
                self.table.setRowCount(0)
                self.table.setRowCount(len(sugs))
                for idx, s in enumerate(sugs):
                    self.table.setRowHeight(idx, 40)
                    self.table.setItem(idx, 0, QTableWidgetItem(str(s.get("source_term") or "")))
                    self.table.setItem(idx, 1, QTableWidgetItem(str(s.get("suggested_target_term") or "")))
                    self.table.setItem(idx, 2, QTableWidgetItem(str(s.get("frequency") or 1)))
                    self.table.setItem(idx, 3, QTableWidgetItem(str(s.get("sample_context") or "")[:90]))
                    btn = PrimaryPushButton("收录", self.table)
                    btn.setFixedHeight(26)
                    btn.clicked.connect(lambda _=False, item=s, b=btn: self._adopt(item, b))
                    self.table.setCellWidget(idx, 4, btn)

        self._workers.run(
            self._client.suggest_glossary,
            int(mid),
            12,
            on_ok=_ok,
            on_err=lambda e: self.status_lbl.setText(f"挖掘失败：{format_error(e)}"),
            on_finally=lambda: self.mine_btn.setEnabled(True),
        )

    def _adopt(self, item: dict[str, Any], btn: PrimaryPushButton) -> None:
        btn.setEnabled(False)
        payload = {
            "source_term": item.get("source_term") or "",
            "target_term": item.get("suggested_target_term") or "",
            "category": item.get("category") or "general",
            "aliases": item.get("suggested_aliases") or "",
            "description": item.get("sample_context") or "",
        }

        def _ok(_res) -> None:
            btn.setText("已收录")
            if self._on_adopted:
                self._on_adopted()

        self._workers.run(
            self._client.create_glossary,
            payload,
            on_ok=_ok,
            on_err=lambda e: (btn.setEnabled(True), toast_error(self, "收录失败", format_error(e))),
        )

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._workers.wait_all(1000)
        super().closeEvent(event)


class _KnowledgeChunksDialog(MessageBoxBase):
    """Inspect RAG chunk breakdown & embedding vectorization coverage for a KnowledgeDocument."""

    def __init__(
        self,
        client: BackendClient,
        doc: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._doc = doc
        self._workers = WorkerPool()

        self.viewLayout.addWidget(
            SubtitleLabel(f"文档切片与向量化预览 — {doc.get('title', '')}", self)
        )
        self.meta_lbl = CaptionLabel("正在加载文档分片与向量状态…", self)
        self.meta_lbl.setWordWrap(True)
        self.viewLayout.addWidget(self.meta_lbl)

        self.table = TableWidget(self)
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["分片", "字数", "向量维度", "切片内容预览"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        self.table.setMinimumHeight(200)
        self.table.setMaximumHeight(420)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 62)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 88)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 96)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.viewLayout.addWidget(self.table)

        self.yesButton.setText("关闭")
        self.yesButton.setFixedWidth(120)
        self.cancelButton.setVisible(False)
        self.buttonLayout.insertStretch(0, 1)
        self.widget.setMinimumWidth(720)
        apply_dialog_qss(self.widget)
        self._load_chunks()

    def _load_chunks(self) -> None:
        doc_id = int(self._doc["id"])

        def _ok(res: dict[str, Any]) -> None:
            chunks = res.get("chunks") or []
            total = int(res.get("total_chunks") or len(chunks))
            vec_cnt = int(res.get("vectorized_chunks") or 0)
            provider = str(res.get("embedding_provider") or "local")
            model = str(res.get("embedding_model") or "BM25+TF-IDF")
            self.meta_lbl.setText(
                f"共切分为 {total} 个片段 · 已持久化向量 {vec_cnt}/{total} · "
                f"当前向量引擎：{provider} ({model})"
                + (f" · 原始附件：{res.get('source_filename')}" if res.get("has_attachment") else "")
            )
            with freeze_table(self.table):
                self.table.setRowCount(0)
                self.table.setRowCount(len(chunks))
                for idx, ch in enumerate(chunks):
                    txt = str(ch.get("text") or "").strip()
                    self.table.setItem(idx, 0, QTableWidgetItem(f"#{int(ch.get('index', idx)) + 1}"))
                    self.table.setItem(idx, 1, QTableWidgetItem(f"{int(ch.get('length') or len(txt))} 字"))
                    dim = int(ch.get("embedding_dim") or 0)
                    vec_lbl = f"{dim} 维" if ch.get("has_embedding") and dim > 0 else "稀疏索引"
                    self.table.setItem(idx, 2, QTableWidgetItem(vec_lbl))
                    clean_txt = "\n".join(
                        line.lstrip("#").strip() if line.lstrip().startswith("#") else line
                        for line in txt.splitlines()
                    ).strip()
                    preview = QTableWidgetItem(clean_txt[:320] + ("…" if len(clean_txt) > 320 else ""))
                    preview.setToolTip(txt)
                    self.table.setItem(idx, 3, preview)
                    self.table.setRowHeight(idx, max(54, min(124, 28 + (len(clean_txt[:320]) // 36) * 18)))

        self._workers.run(
            self._client.get_knowledge_doc_chunks,
            doc_id,
            on_ok=_ok,
            on_err=lambda e: self.meta_lbl.setText(f"加载切片失败：{format_error(e)}"),
        )

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._workers.wait_all(800)
        super().closeEvent(event)



# Public class aliases.
DocEditDialog = _DocEditDialog
GlossaryEditDialog = _GlossaryEditDialog
TemplateEditDialog = _TemplateEditDialog
GlossarySuggestDialog = _GlossarySuggestDialog
KnowledgeChunksDialog = _KnowledgeChunksDialog

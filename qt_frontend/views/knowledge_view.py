"""Knowledge Base & Hybrid RAG Center (知识库中心) — Docs, Historical Minutes, Glossary, Templates & RAG Debugger."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    MessageBoxBase,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
    TransparentToolButton,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.theme import (
    MINUTES_STATUS_LABELS,
    RAG_SOURCE_LABELS,
    SCENE_LABELS,
    apply_dialog_qss,
    format_datetime,
    make_tag,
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
        self.tags_edit.setPlaceholderText("逗号分隔标签，如：架构, RAG, 交付")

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
        self.src_edit.setPlaceholderText("标准术语原文，如：混合检索 RAG")
        self.tgt_edit = LineEdit(self)
        self.tgt_edit.setPlaceholderText("标准英文/外文译文，如：Hybrid RAG")
        self.cat_edit = LineEdit(self)
        self.cat_edit.setPlaceholderText("分类，如：AI架构 / 医学影像 / 通用")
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
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(280)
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


class KnowledgeInterface(QWidget):
    """Native Windows 11 Fluent Knowledge Base & Hybrid RAG Center."""

    open_meeting_requested = pyqtSignal(int)

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("knowledgeInterface")
        self._client = client
        self._workers = WorkerPool()

        self._orgs: list[dict[str, Any]] = []
        self._docs: list[dict[str, Any]] = []
        self._minutes: list[dict[str, Any]] = []
        self._glossary: list[dict[str, Any]] = []
        self._templates: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("知识库中心", self))
        t_col.addWidget(CaptionLabel("跨五类资料搜索，查看匹配的原文和来源。", self))
        hdr.addLayout(t_col, 1)

        self.mine_btn = PushButton(FIF.ROBOT, "智能术语挖掘", self)
        self.mine_btn.clicked.connect(self._open_glossary_miner)
        self.reindex_btn = PushButton(FIF.SYNC, "重建 RAG 索引", self)
        self.reindex_btn.clicked.connect(self._reindex_rag)
        self.upload_btn = PrimaryPushButton(FIF.FOLDER_ADD, "上传知识文档", self)
        self.upload_btn.clicked.connect(self._upload_doc_file)
        hdr.addWidget(self.mine_btn)
        hdr.addWidget(self.reindex_btn)
        hdr.addWidget(self.upload_btn)
        root.addLayout(hdr)

        # KPI Ledger
        self.ledger = MetricLedger(
            [
                ("docs", "项目知识文档"),
                ("minutes", "已发布纪要"),
                ("glossary", "专业术语词条"),
                ("chunks", "RAG 索引分片"),
            ],
            self, compact=True,
        )
        root.addWidget(self.ledger)

        # Hybrid RAG Search Debugger Panel
        rag_card = QFrame(self)
        rag_card.setObjectName("SectionPanel")
        rag_lay = QVBoxLayout(rag_card)
        rag_lay.setContentsMargins(14, 10, 14, 10)
        rag_lay.setSpacing(8)

        s_row = QHBoxLayout()
        s_row.setSpacing(8)
        self.rag_input = SearchLineEdit(rag_card)
        self.rag_input.setPlaceholderText("输入关键词搜索资料，例如 MeetingMind 或 会议大脑")
        self.rag_input.returnPressed.connect(self._run_rag_search)

        self.topk_spin = SpinBox(rag_card)
        self.topk_spin.setRange(1, 20)
        self.topk_spin.setValue(6)
        self.topk_spin.setFixedWidth(116)

        self.rag_btn = PrimaryPushButton(FIF.SEARCH, "检索知识库", rag_card)
        self.rag_btn.clicked.connect(self._run_rag_search)
        self.rag_clear_btn = PushButton("收起结果", rag_card)
        self.rag_clear_btn.setVisible(False)
        self.rag_clear_btn.clicked.connect(lambda: self._toggle_rag_results(False))

        s_row.addWidget(self.rag_input, 1)
        s_row.addWidget(CaptionLabel("结果上限", rag_card))
        s_row.addWidget(self.topk_spin)
        s_row.addWidget(self.rag_btn)
        s_row.addWidget(self.rag_clear_btn)
        rag_lay.addLayout(s_row)

        src_row = QHBoxLayout()
        src_row.setSpacing(12)
        src_row.addWidget(CaptionLabel("检索范围：", rag_card))
        self._rag_checks: dict[str, CheckBox] = {}
        for code in ("project_doc", "historical_minutes", "glossary", "participant", "template"):
            chk = CheckBox(RAG_SOURCE_LABELS[code], rag_card)
            chk.setChecked(True)
            self._rag_checks[code] = chk
            src_row.addWidget(chk)
        src_row.addStretch(1)
        self.rag_meta_lbl = CaptionLabel("", rag_card)
        src_row.addWidget(self.rag_meta_lbl)
        rag_lay.addLayout(src_row)

        # Search hits container (hidden until a search executes)
        self.rag_scroll = QScrollArea(rag_card)
        self.rag_scroll.setWidgetResizable(True)
        self.rag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rag_scroll.setMinimumHeight(130)
        self.rag_scroll.setVisible(False)
        self.rag_hits_box = QWidget(self.rag_scroll)
        self.rag_hits_lay = QVBoxLayout(self.rag_hits_box)
        self.rag_hits_lay.setContentsMargins(0, 4, 4, 4)
        self.rag_hits_lay.setSpacing(6)
        self.rag_scroll.setWidget(self.rag_hits_box)
        rag_lay.addWidget(self.rag_scroll)

        self.rag_card = rag_card
        root.addWidget(rag_card)

        # 4-tab Segmented Bar + Stack
        tab_row = QHBoxLayout()
        self.tabs = SegmentedWidget(self)
        self.tabs.addItem("docs", "全部文档", lambda: self.stack.setCurrentIndex(0))
        self.tabs.addItem("minutes", "历史纪要", lambda: self.stack.setCurrentIndex(1))
        self.tabs.addItem("glossary", "专业术语表", lambda: self.stack.setCurrentIndex(2))
        self.tabs.addItem("templates", "会议模板", lambda: self.stack.setCurrentIndex(3))
        self.tabs.setCurrentItem("docs")

        self.filter_edit = SearchLineEdit(self)
        self.filter_edit.setPlaceholderText("过滤当前列表…")
        self.filter_edit.setFixedWidth(240)
        self.filter_edit.textChanged.connect(lambda _txt: self._render_all_tables(reset_page=True))

        self.add_item_btn = PrimaryPushButton(FIF.ADD, "新增记录", self)
        self.add_item_btn.clicked.connect(self._on_add_for_current_tab)

        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        tab_row.addWidget(self.filter_edit)
        tab_row.addWidget(self.add_item_btn)
        root.addLayout(tab_row)

        self.stack = QStackedWidget(self)
        self.docs_table, self.docs_pager = self._build_table_page(["文档标题", "分类", "所属组织", "标签", "更新时间", "操作"])
        self.mins_table, self.mins_pager = self._build_table_page(["纪要标题", "关联会议", "版本", "状态", "更新时间", "操作"])
        self.glos_table, self.glos_pager = self._build_table_page(["标准术语", "标准译文", "类别", "别名/纠偏词", "说明", "操作"])
        self.tpls_table, self.tpls_pager = self._build_table_page(["模板名称", "适用场景", "默认", "标准章节数", "简介", "操作"])
        root.addWidget(self.stack, 1)

    def _build_table_page(self, headers: list[str]) -> tuple[TableWidget, PaginationBar]:
        page = QWidget(self.stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(6)
        tbl = TableWidget(page)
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
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in range(1, len(headers) - 1):
            hdr.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
            tbl.setColumnWidth(i, 156 if i == len(headers) - 2 else 148)
        hdr.setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(len(headers) - 1, 136)
        pager = PaginationBar(page_size=15, parent=page)
        pager.page_changed.connect(lambda _: self._render_all_tables())
        lay.addWidget(tbl, 1)
        lay.addWidget(pager)
        self.stack.addWidget(page)
        return tbl, pager

    def switch_to_tab(self, key: str) -> None:
        self._toggle_rag_results(False)
        mapping = {"docs": 0, "minutes": 1, "glossary": 2, "templates": 3}
        if key in mapping:
            self.tabs.setCurrentItem(key)
            self.stack.setCurrentIndex(mapping[key])

    def refresh_data(self) -> None:
        def _fetch():
            orgs = self._client.list_organizations()
            docs = self._client.list_knowledge_docs()
            mins = self._client.list_admin_minutes()
            glos = self._client.list_glossary()
            tpls = self._client.list_templates()
            stats = self._client.get_knowledge_stats()
            return orgs, docs, mins, glos, tpls, stats

        def _ok(res) -> None:
            orgs, docs, mins, glos, tpls, stats = res
            self._orgs = orgs
            self._docs = docs
            self._minutes = mins
            self._glossary = glos
            self._templates = tpls
            self.ledger.set_metric("docs", len([d for d in docs if d.get("category") != "historical_minutes"]))
            self.ledger.set_metric("minutes", sum(m.get("status") == "published" for m in mins), sub=f"已归档文档 {len([d for d in docs if d.get('category') == 'historical_minutes'])}")
            self.ledger.set_metric("glossary", len(glos))
            chunks = stats.get("total_chunks") or stats.get("chunk_count") or stats.get("indexed_chunks") or 0
            mode = stats.get("scoring_mode") or stats.get("mode") or "Hybrid BM25+TF-IDF"
            self.ledger.set_metric("chunks", chunks, sub=str(mode))
            self._render_all_tables(reset_page=True)

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "加载知识库数据失败", format_error(e)),
        )

    def _render_all_tables(self, reset_page: bool = False) -> None:
        q = self.filter_edit.text().strip().lower()

        # 1. Docs
        docs = [
            d for d in self._docs
            if not q or q in str(d.get("title") or "").lower() or q in str(d.get("tags") or "").lower() or q in str(d.get("content") or "").lower()
        ]
        self.docs_pager.set_total(len(docs), reset_page=reset_page)
        page_docs = self.docs_pager.slice_items(docs)
        self.docs_table.setRowCount(0)
        self.docs_table.setRowCount(len(page_docs))
        for i, d in enumerate(page_docs):
            self.docs_table.setRowHeight(i, 42)
            self.docs_table.setItem(i, 0, QTableWidgetItem(str(d.get("title") or "")))
            cat = str(d.get("category") or "project_doc")
            self.docs_table.setItem(i, 1, QTableWidgetItem(RAG_SOURCE_LABELS.get(cat, cat)))
            self.docs_table.setItem(i, 2, QTableWidgetItem(str(d.get("organization_name") or "全局")))
            self.docs_table.setItem(i, 3, QTableWidgetItem(str(d.get("tags") or "—")))
            self.docs_table.setItem(i, 4, QTableWidgetItem(format_datetime(d.get("updated_at"))))
            self.docs_table.setCellWidget(
                i, 5, self._action_cell(
                    on_edit=lambda _=False, item=d: self._edit_doc(item),
                    on_del=lambda _=False, item=d: self._delete_doc(item),
                )
            )

        # 2. Historical Minutes
        mins = [
            m for m in self._minutes
            if not q or q in str(m.get("title") or "").lower() or q in str(m.get("meeting_title") or "").lower()
        ]
        self.mins_pager.set_total(len(mins), reset_page=reset_page)
        page_mins = self.mins_pager.slice_items(mins)
        self.mins_table.setRowCount(0)
        self.mins_table.setRowCount(len(page_mins))
        for i, m in enumerate(page_mins):
            self.mins_table.setRowHeight(i, 42)
            mid = int(m["meeting_id"])
            self.mins_table.setItem(i, 0, QTableWidgetItem(str(m.get("title") or "")))
            self.mins_table.setItem(i, 1, QTableWidgetItem(str(m.get("meeting_title") or f"会议 #{mid}")))
            self.mins_table.setItem(i, 2, QTableWidgetItem(f"v{m.get('current_version', 1)}"))
            st = str(m.get("status") or "draft")
            self.mins_table.setItem(i, 3, QTableWidgetItem(MINUTES_STATUS_LABELS.get(st, st)))
            self.mins_table.setItem(i, 4, QTableWidgetItem(format_datetime(m.get("updated_at"))))
            box = QWidget(self.mins_table)
            box.setObjectName("TableCellWrap")
            lay = QHBoxLayout(box)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(4)
            go_btn = PushButton("查看", box)
            go_btn.setFixedHeight(26)
            go_btn.clicked.connect(lambda _=False, x=mid: self.open_meeting_requested.emit(x))
            arch_btn = PushButton("归档入库", box)
            arch_btn.setFixedHeight(26)
            arch_btn.clicked.connect(lambda _=False, x=mid: self._archive_minutes(x))
            lay.addWidget(go_btn)
            lay.addWidget(arch_btn)
            self.mins_table.setCellWidget(i, 5, box)

        # 3. Glossary
        glos = [
            g for g in self._glossary
            if not q or q in str(g.get("source_term") or "").lower() or q in str(g.get("target_term") or "").lower() or q in str(g.get("aliases") or "").lower()
        ]
        self.glos_pager.set_total(len(glos), reset_page=reset_page)
        page_glos = self.glos_pager.slice_items(glos)
        self.glos_table.setRowCount(0)
        self.glos_table.setRowCount(len(page_glos))
        for i, g in enumerate(page_glos):
            self.glos_table.setRowHeight(i, 42)
            self.glos_table.setItem(i, 0, QTableWidgetItem(str(g.get("source_term") or "")))
            self.glos_table.setItem(i, 1, QTableWidgetItem(str(g.get("target_term") or "")))
            self.glos_table.setItem(i, 2, QTableWidgetItem(str(g.get("category") or "general")))
            self.glos_table.setItem(i, 3, QTableWidgetItem(str(g.get("aliases") or "—")))
            self.glos_table.setItem(i, 4, QTableWidgetItem(str(g.get("description") or "")[:60]))
            self.glos_table.setCellWidget(
                i, 5, self._action_cell(
                    on_edit=lambda _=False, item=g: self._edit_glossary(item),
                    on_del=lambda _=False, item=g: self._delete_glossary(item),
                )
            )

        # 4. Templates
        tpls = [
            t for t in self._templates
            if not q or q in str(t.get("name") or "").lower() or q in str(t.get("description") or "").lower()
        ]
        self.tpls_pager.set_total(len(tpls), reset_page=reset_page)
        page_tpls = self.tpls_pager.slice_items(tpls)
        self.tpls_table.setRowCount(0)
        self.tpls_table.setRowCount(len(page_tpls))
        for i, t in enumerate(page_tpls):
            self.tpls_table.setRowHeight(i, 42)
            self.tpls_table.setItem(i, 0, QTableWidgetItem(str(t.get("name") or "")))
            sc = str(t.get("scene_type") or "meeting")
            self.tpls_table.setItem(i, 1, QTableWidgetItem(SCENE_LABELS.get(sc, sc)))
            self.tpls_table.setItem(i, 2, QTableWidgetItem("默认" if t.get("is_default") else "—"))
            self.tpls_table.setItem(i, 3, QTableWidgetItem(f"{len(t.get('sections') or [])} 章"))
            self.tpls_table.setItem(i, 4, QTableWidgetItem(str(t.get("description") or "")[:60]))
            self.tpls_table.setCellWidget(
                i, 5, self._action_cell(
                    on_edit=lambda _=False, item=t: self._edit_template(item),
                    on_del=lambda _=False, item=t: self._delete_template(item),
                )
            )

    @staticmethod
    def _action_cell(on_edit, on_del) -> QWidget:
        box = QWidget()
        box.setObjectName("TableCellWrap")
        lay = QHBoxLayout(box)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(6)
        b_edit = TransparentToolButton(FIF.EDIT, box)
        b_edit.setToolTip("编辑")
        b_edit.clicked.connect(on_edit)
        b_del = TransparentToolButton(FIF.DELETE, box)
        b_del.setToolTip("删除")
        b_del.clicked.connect(on_del)
        lay.addWidget(b_edit)
        lay.addWidget(b_del)
        lay.addStretch(1)
        return box

    def _toggle_rag_results(self, show: bool) -> None:
        self.rag_scroll.setVisible(show)
        self.rag_clear_btn.setVisible(show)
        for widget in (self.stack, self.tabs, self.filter_edit, self.add_item_btn):
            widget.setVisible(not show)
        if not show:
            self.rag_meta_lbl.clear()
        else:
            self.rag_scroll.verticalScrollBar().setValue(0)

    def _run_rag_search(self) -> None:
        q = self.rag_input.text().strip()
        if not q:
            toast_info(self, "请输入检索词")
            return
        cats = [code for code, chk in self._rag_checks.items() if chk.isChecked()]
        if not cats:
            toast_info(self, "请至少选择一种资料来源")
            return
        self.rag_btn.setEnabled(False)

        def _ok(res: dict[str, Any]) -> None:
            hits = res.get("hits") or res.get("results") or []
            mode = res.get("scoring_mode") or "hybrid"
            self.rag_meta_lbl.setText(f"匹配 {len(hits)} 条")
            self.rag_meta_lbl.setToolTip(str(mode))
            while self.rag_hits_lay.count():
                item = self.rag_hits_lay.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            if not hits:
                self.rag_hits_lay.addWidget(CaptionLabel("未命中相关知识片段，可尝试更换关键词或重建索引。", self.rag_hits_box))
            for h in hits:
                card = CardWidget(self.rag_hits_box)
                c_lay = QVBoxLayout(card)
                c_lay.setContentsMargins(12, 8, 12, 8)
                c_lay.setSpacing(4)
                top = QHBoxLayout()
                st = str(h.get("source_type") or "")
                top.addWidget(make_tag(RAG_SOURCE_LABELS.get(st, st), "accent"))
                top.addWidget(StrongBodyLabel(str(h.get("title") or ""), card))
                top.addStretch(1)
                score = float(h.get("score") or 0.0)
                score_lbl = CaptionLabel(f"相关度 {score:.2f}", card)
                score_lbl.setFont(ui_font(9, mono=True))
                top.addWidget(score_lbl)
                meta = h.get("metadata") or {}
                if meta.get("meeting_id"):
                    go = PushButton("前往会议", card)
                    go.setFixedHeight(24)
                    go.clicked.connect(lambda _=False, x=int(meta["meeting_id"]): self.open_meeting_requested.emit(x))
                    top.addWidget(go)
                c_lay.addLayout(top)
                snip = BodyLabel(str(h.get("snippet") or "")[:220], card)
                snip.setWordWrap(True)
                c_lay.addWidget(snip)
                self.rag_hits_lay.addWidget(card)
            self._toggle_rag_results(True)

        self._workers.run(
            self._client.search_knowledge,
            q,
            categories=cats,
            top_k=self.topk_spin.value(),
            on_ok=_ok,
            on_err=lambda e: toast_error(self, "知识检索失败", format_error(e)),
            on_finally=lambda: self.rag_btn.setEnabled(True),
        )

    def _on_add_for_current_tab(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 0:
            self._edit_doc(None)
        elif idx == 1:
            self._edit_doc(None, default_category="historical_minutes")
        elif idx == 2:
            self._edit_glossary(None)
        else:
            self._edit_template(None)

    def _upload_doc_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "上传知识库文件",
            "",
            "知识文档 (*.txt *.md *.json *.csv *.pdf *.docx);;所有文件 (*.*)",
        )
        if not path:
            return
        fp = Path(path)
        self.upload_btn.setEnabled(False)
        self._workers.run(
            self._client.upload_knowledge_file,
            fp,
            category="project_doc",
            on_ok=lambda r: (
                toast_success(self, "文档已上传并建入索引", f"{r.get('title', fp.name)}（{r.get('chunk_count', 0)} 个分片）"),
                self.refresh_data(),
            ),
            on_err=lambda e: toast_error(self, "上传文档失败", format_error(e)),
            on_finally=lambda: self.upload_btn.setEnabled(True),
        )

    def _reindex_rag(self) -> None:
        self.reindex_btn.setEnabled(False)
        self._workers.run(
            self._client.reindex_knowledge,
            on_ok=lambda r: (toast_success(self, "Hybrid RAG 索引已重建", str(r.get("message") or "")), self.refresh_data()),
            on_err=lambda e: toast_error(self, "重建索引失败", format_error(e)),
            on_finally=lambda: self.reindex_btn.setEnabled(True),
        )

    def _open_glossary_miner(self) -> None:
        def _ok(meetings: list[dict[str, Any]]) -> None:
            if not meetings:
                toast_warning(self, "暂无可挖掘会议", "请先创建并转写至少一场会议。")
                return
            dlg = _GlossarySuggestDialog(self._client, meetings, on_adopted=self.refresh_data, parent=self.window())
            dlg.exec()

        self._workers.run(self._client.list_meetings, on_ok=_ok)

    def _archive_minutes(self, meeting_id: int) -> None:
        self._workers.run(
            self._client.archive_minutes_to_knowledge,
            meeting_id,
            on_ok=lambda _: (toast_success(self, "纪要已固化为知识库文档"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "归档失败", format_error(e)),
        )

    def _edit_doc(self, doc: dict[str, Any] | None, default_category: str = "project_doc") -> None:
        dlg = _DocEditDialog(self._orgs, doc=doc, default_category=default_category, parent=self.window())
        if not dlg.exec():
            return
        payload = dlg.get_payload()
        if doc:
            self._workers.run(
                self._client.update_knowledge_doc,
                int(doc["id"]),
                payload,
                on_ok=lambda _: (toast_success(self, "文档已更新"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "保存失败", format_error(e)),
            )
        else:
            self._workers.run(
                self._client.create_knowledge_doc,
                payload,
                on_ok=lambda _: (toast_success(self, "文档已创建并入库"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "创建失败", format_error(e)),
            )

    def _delete_doc(self, doc: dict[str, Any]) -> None:
        if not confirm_dialog(self, "删除知识文档", f"确定删除文档“{doc.get('title', '')}”吗？", yes_text="删除"):
            return
        self._workers.run(
            self._client.delete_knowledge_doc,
            int(doc["id"]),
            on_ok=lambda _: (toast_success(self, "已删除文档"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def _edit_glossary(self, term: dict[str, Any] | None) -> None:
        dlg = _GlossaryEditDialog(term=term, parent=self.window())
        if not dlg.exec():
            return
        payload = dlg.get_payload()
        if term:
            self._workers.run(
                self._client.update_glossary,
                int(term["id"]),
                payload,
                on_ok=lambda _: (toast_success(self, "术语已更新"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "更新失败", format_error(e)),
            )
        else:
            self._workers.run(
                self._client.create_glossary,
                payload,
                on_ok=lambda _: (toast_success(self, "术语已收录"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "创建失败", format_error(e)),
            )

    def _delete_glossary(self, term: dict[str, Any]) -> None:
        if not confirm_dialog(self, "删除术语", f"确定删除术语“{term.get('source_term', '')}”吗？", yes_text="删除"):
            return
        self._workers.run(
            self._client.delete_glossary,
            int(term["id"]),
            on_ok=lambda _: (toast_success(self, "已删除术语"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def _edit_template(self, tpl: dict[str, Any] | None) -> None:
        dlg = _TemplateEditDialog(tpl=tpl, parent=self.window())
        if not dlg.exec():
            return
        payload = dlg.get_payload()
        if tpl:
            self._workers.run(
                self._client.update_template,
                int(tpl["id"]),
                payload,
                on_ok=lambda _: (toast_success(self, "模板已更新"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "更新失败", format_error(e)),
            )
        else:
            self._workers.run(
                self._client.create_template,
                payload,
                on_ok=lambda _: (toast_success(self, "模板已创建"), self.refresh_data()),
                on_err=lambda e: toast_error(self, "创建失败", format_error(e)),
            )

    def _delete_template(self, tpl: dict[str, Any]) -> None:
        if not confirm_dialog(self, "删除模板", f"确定删除模板“{tpl.get('name', '')}”吗？", yes_text="删除"):
            return
        self._workers.run(
            self._client.delete_template,
            int(tpl["id"]),
            on_ok=lambda _: (toast_success(self, "已删除模板"), self.refresh_data()),
            on_err=lambda e: toast_error(self, "删除失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

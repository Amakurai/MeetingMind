"""Knowledge Base & Hybrid RAG Center (知识库中心) — Docs, Historical Minutes, Glossary, Templates & RAG Debugger."""

from __future__ import annotations

import json
import re
import time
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
    isDarkTheme,
)

from qt_frontend.api_client import BackendClient, run_parallel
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
    freeze_table,
    make_cell_button,
    make_cell_icon_button,
    make_crud_cell,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)

from qt_frontend.dialogs.knowledge_dialogs import (
    _DocEditDialog,
    _GlossaryEditDialog,
    _GlossarySuggestDialog,
    _KnowledgeChunksDialog,
    _TemplateEditDialog,
)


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
        self._fetch_id = 0
        self._loaded_once = False
        self._loaded_mutation_seq: int | None = None
        self._last_loaded_at = 0.0
        self._in_flight_mutation_seq: int | None = None
        self._dirty_tabs: dict[int, bool] = {}
        self._rendered_snapshots: dict[int, Any] = {}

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
                ("docs", "知识文档总数"),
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
        self.rag_input.setPlaceholderText("输入关键词搜索资料，例如 WMS、条码核验 或 数据迁移")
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
        self.filter_edit.textChanged.connect(self._on_filter_changed)

        self.add_item_btn = PrimaryPushButton(FIF.ADD, "新增记录", self)
        self.add_item_btn.clicked.connect(self._on_add_for_current_tab)

        tab_row.addWidget(self.tabs)
        tab_row.addStretch(1)
        tab_row.addWidget(self.filter_edit)
        tab_row.addWidget(self.add_item_btn)
        root.addLayout(tab_row)

        self.stack = QStackedWidget(self)
        self.docs_table, self.docs_pager = self._build_table_page(
            ["文档标题", "分类", "所属组织", "标签", "更新时间", "操作"], action_width=216
        )
        self.mins_table, self.mins_pager = self._build_table_page(
            ["纪要标题", "关联会议", "版本", "状态", "更新时间", "操作"], action_width=158
        )
        self.glos_table, self.glos_pager = self._build_table_page(
            ["标准术语", "标准译文", "类别", "别名/纠偏词", "说明", "操作"]
        )
        self.tpls_table, self.tpls_pager = self._build_table_page(
            ["模板名称", "适用场景", "默认", "标准章节数", "简介", "操作"]
        )
        self.docs_pager.page_changed.connect(lambda _: self._render_docs(False))
        self.mins_pager.page_changed.connect(lambda _: self._render_minutes(False))
        self.glos_pager.page_changed.connect(lambda _: self._render_glossary(False))
        self.tpls_pager.page_changed.connect(lambda _: self._render_templates(False))
        self.stack.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.stack, 1)

    def _build_table_page(self, headers: list[str], action_width: int = 136) -> tuple[TableWidget, PaginationBar]:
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
            tbl.setColumnWidth(i, 156 if i == len(headers) - 2 else 140)
        hdr.setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Fixed)
        tbl.setColumnWidth(len(headers) - 1, action_width)
        pager = PaginationBar(page_size=15, parent=page)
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
        if idx in self._dirty_tabs:
            reset_page = self._dirty_tabs.pop(idx)
            self._render_tab(idx, reset_page=reset_page)

    def _on_filter_changed(self, _txt: str = "") -> None:
        self._dirty_tabs = {0: True, 1: True, 2: True, 3: True}
        cur = self.stack.currentIndex()
        self._dirty_tabs.pop(cur, None)
        self._render_tab(cur, reset_page=True)

    def _render_tab(self, idx: int, reset_page: bool = False) -> None:
        if idx == 0:
            self._render_docs(reset_page)
        elif idx == 1:
            self._render_minutes(reset_page)
        elif idx == 2:
            self._render_glossary(reset_page)
        elif idx == 3:
            self._render_templates(reset_page)

    def reapply_theme(self) -> None:
        self._rendered_snapshots.clear()
        if self._loaded_once:
            cur = self.stack.currentIndex()
            self._dirty_tabs = {i: False for i in range(4) if i != cur}
            self._render_tab(cur, reset_page=False)

    def refresh_data(self) -> None:
        self._fetch_id += 1
        request_id = self._fetch_id
        req_seq = self._client.mutation_seq
        self._in_flight_mutation_seq = req_seq

        def _fetch():
            return run_parallel(
                self._client.list_organizations,
                self._client.list_knowledge_docs,
                self._client.list_admin_minutes,
                self._client.list_glossary,
                self._client.list_templates,
                self._client.get_knowledge_stats,
            )

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            self._loaded_once = True
            self._loaded_mutation_seq = req_seq
            self._last_loaded_at = time.monotonic()
            orgs, docs, mins, glos, tpls, stats = res
            self._orgs = orgs
            self._docs = docs
            self._minutes = mins
            self._glossary = glos
            self._templates = tpls
            self.ledger.set_metric("docs", len(docs), sub=f"项目资料 {len([d for d in docs if d.get('category') != 'historical_minutes'])}")
            self.ledger.set_metric("minutes", sum(m.get("status") == "published" for m in mins), sub=f"已归档文档 {len([d for d in docs if d.get('category') == 'historical_minutes'])}")
            self.ledger.set_metric("glossary", len(glos))
            chunks = stats.get("total_chunks") or stats.get("chunk_count") or stats.get("indexed_chunks") or 0
            mode = stats.get("scoring_mode") or stats.get("mode") or "Hybrid BM25+TF-IDF"
            self.ledger.set_metric("chunks", chunks, sub=str(mode))
            self._render_all_tables(reset_page=False)

        def _err(e) -> None:
            if request_id != self._fetch_id:
                return
            toast_error(self, "加载知识库数据失败", format_error(e))

        def _done() -> None:
            if request_id == self._fetch_id:
                self._in_flight_mutation_seq = None

        self._workers.run(
            _fetch,
            on_ok=_ok,
            on_err=_err,
            on_finally=_done,
        )

    def _render_docs(self, reset_page: bool = False) -> None:
        q = self.filter_edit.text().strip().lower()
        docs = [
            d for d in self._docs
            if not q or q in str(d.get("title") or "").lower() or q in str(d.get("tags") or "").lower() or q in str(d.get("content") or "").lower()
        ]
        self.docs_pager.set_total(len(docs), reset_page=reset_page)
        page_docs = self.docs_pager.slice_items(docs)
        snap = (
            isDarkTheme(),
            tuple(
                (d.get("id"), d.get("title"), d.get("category"), d.get("organization_name"),
                 d.get("tags"), d.get("updated_at"))
                for d in page_docs
            ),
        )
        if self._rendered_snapshots.get(0) == snap:
            return
        self._rendered_snapshots[0] = snap
        with freeze_table(self.docs_table):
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
                box = QWidget(self.docs_table)
                box.setObjectName("TableCellWrap")
                bl = QHBoxLayout(box)
                bl.setContentsMargins(6, 2, 6, 2)
                bl.setSpacing(4)
                chunk_btn = make_cell_button("切片", box, tooltip="查看文档 RAG 切片与向量化状态", height=26)
                chunk_btn.setFixedWidth(54)
                chunk_btn.clicked.connect(lambda _=False, item=d: self._preview_doc_chunks(item))
                bl.addWidget(chunk_btn)
                if d.get("has_attachment"):
                    dl_btn = make_cell_button("附件", box, tooltip=f"下载原文件：{d.get('source_filename') or ''}", height=26)
                    dl_btn.setFixedWidth(54)
                    dl_btn.clicked.connect(lambda _=False, item=d: self._download_doc_attachment(item))
                    bl.addWidget(dl_btn)
                bl.addStretch(1)
                edit_btn = make_cell_icon_button(FIF.EDIT, box, tooltip="编辑文档")
                edit_btn.clicked.connect(lambda _=False, item=d: self._edit_doc(item))
                del_btn = make_cell_icon_button(FIF.DELETE, box, tooltip="删除文档")
                del_btn.clicked.connect(lambda _=False, item=d: self._delete_doc(item))
                bl.addWidget(edit_btn)
                bl.addWidget(del_btn)
                self.docs_table.setCellWidget(i, 5, box)

    def _render_minutes(self, reset_page: bool = False) -> None:
        q = self.filter_edit.text().strip().lower()
        mins = [
            m for m in self._minutes
            if not q or q in str(m.get("title") or "").lower() or q in str(m.get("meeting_title") or "").lower()
        ]
        self.mins_pager.set_total(len(mins), reset_page=reset_page)
        page_mins = self.mins_pager.slice_items(mins)
        snap = (
            isDarkTheme(),
            tuple(
                (m.get("id"), m.get("meeting_id"), m.get("title"), m.get("meeting_title"),
                 m.get("current_version"), m.get("status"), m.get("updated_at"))
                for m in page_mins
            ),
        )
        if self._rendered_snapshots.get(1) == snap:
            return
        self._rendered_snapshots[1] = snap
        with freeze_table(self.mins_table):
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
                go_btn = make_cell_button("查看", box, height=26)
                go_btn.clicked.connect(lambda _=False, x=mid: self.open_meeting_requested.emit(x))
                arch_btn = make_cell_button("归档入库", box, height=26)
                arch_btn.clicked.connect(lambda _=False, x=mid: self._archive_minutes(x))
                lay.addWidget(go_btn)
                lay.addWidget(arch_btn)
                self.mins_table.setCellWidget(i, 5, box)

    def _render_glossary(self, reset_page: bool = False) -> None:
        q = self.filter_edit.text().strip().lower()
        glos = [
            g for g in self._glossary
            if not q or q in str(g.get("source_term") or "").lower() or q in str(g.get("target_term") or "").lower() or q in str(g.get("aliases") or "").lower()
        ]
        self.glos_pager.set_total(len(glos), reset_page=reset_page)
        page_glos = self.glos_pager.slice_items(glos)
        snap = (
            isDarkTheme(),
            tuple(
                (g.get("id"), g.get("source_term"), g.get("target_term"),
                 g.get("category"), g.get("aliases"), g.get("description"))
                for g in page_glos
            ),
        )
        if self._rendered_snapshots.get(2) == snap:
            return
        self._rendered_snapshots[2] = snap
        with freeze_table(self.glos_table):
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
                    i, 5, make_crud_cell(
                        on_edit=lambda _=False, item=g: self._edit_glossary(item),
                        on_del=lambda _=False, item=g: self._delete_glossary(item),
                        parent=self.glos_table,
                    )
                )

    def _render_templates(self, reset_page: bool = False) -> None:
        q = self.filter_edit.text().strip().lower()
        tpls = [
            t for t in self._templates
            if not q or q in str(t.get("name") or "").lower() or q in str(t.get("description") or "").lower()
        ]
        self.tpls_pager.set_total(len(tpls), reset_page=reset_page)
        page_tpls = self.tpls_pager.slice_items(tpls)
        snap = (
            isDarkTheme(),
            tuple(
                (t.get("id"), t.get("name"), t.get("scene_type"), t.get("is_default"),
                 len(t.get("sections") or []), t.get("description"))
                for t in page_tpls
            ),
        )
        if self._rendered_snapshots.get(3) == snap:
            return
        self._rendered_snapshots[3] = snap
        with freeze_table(self.tpls_table):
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
                    i, 5, make_crud_cell(
                        on_edit=lambda _=False, item=t: self._edit_template(item),
                        on_del=lambda _=False, item=t: self._delete_template(item),
                        parent=self.tpls_table,
                    )
                )

    def _render_all_tables(self, reset_page: bool = False) -> None:
        # Build the visible tab plus the lightweight glossary summary immediately.
        # Historical minutes and templates stay deferred until their first visit.
        current = self.stack.currentIndex()
        self._dirty_tabs = {idx: False for idx in range(4) if idx not in (current, 2)}
        self._render_tab(current, reset_page=reset_page)
        if current != 2:
            self._render_glossary(reset_page=reset_page)

    @staticmethod
    def _action_cell(on_edit, on_del) -> QWidget:
        return make_crud_cell(on_edit, on_del)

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
                raw_snip = str(h.get("snippet") or "")
                clean_snip = re.sub(r"(?:^|\s)#{1,6}\s+", " ", raw_snip)
                clean_snip = re.sub(r"[*_`]+", "", clean_snip)
                clean_snip = re.sub(r"\s{2,}", " ", clean_snip).strip()
                snip = BodyLabel(clean_snip[:220], card)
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

    def _preview_doc_chunks(self, doc: dict[str, Any]) -> None:
        dlg = _KnowledgeChunksDialog(self._client, doc, parent=self.window())
        dlg.exec()
        dlg.deleteLater()

    def _download_doc_attachment(self, doc: dict[str, Any]) -> None:
        default_name = str(doc.get("source_filename") or f"document_{doc.get('id')}.bin")
        path, _ = QFileDialog.getSaveFileName(self, "保存知识库原始附件", default_name, "所有文件 (*)")
        if not path:
            return
        doc_id = int(doc["id"])

        def _saved(raw: bytes) -> None:
            Path(path).write_bytes(raw)
            toast_success(self, "原始附件已保存", Path(path).name)

        self._workers.run(
            self._client.download_knowledge_doc,
            doc_id,
            on_ok=_saved,
            on_err=lambda e: toast_error(self, "下载附件失败", format_error(e)),
        )

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

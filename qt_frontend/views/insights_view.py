"""Data Insights & Agent Audit Interface (数据洞察与审计) — KPI Ledger, Visual Analytics Charts & Agent Run Traces."""

from __future__ import annotations

import re
import time
from typing import Any

from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon as FIF,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    TableWidget,
    TitleLabel,
    isDarkTheme,
)

from qt_frontend.api_client import BackendClient, run_parallel
from qt_frontend.dialogs.admin_dialogs import _AgentDefinitionsDialog, _AgentRunDetailDialog
from qt_frontend.theme import (
    ACTION_STATUS_LABELS,
    AGENT_TASK_LABELS,
    CHART_PALETTE_DARK,
    CHART_PALETTE_LIGHT,
    PRIORITY_LABELS,
    SCENE_LABELS,
    format_datetime,
    format_seconds,
    safe_json_list,
)
from qt_frontend.ui_utils import (
    MetricLedger,
    PaginationBar,
    WorkerPool,
    format_error,
    freeze_table,
    make_cell_button,
    toast_error,
)
from qt_frontend.widgets.charts import DonutChartWidget, HorizontalBarsWidget

_RUN_STATUS_LABELS: dict[str, str] = {
    "completed": "已完成",
    "blocked": "已拦截",
    "error": "失败",
    "failed": "失败",
    "running": "进行中",
}


def _clean_summary_text(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return "—"
    txt = re.sub(r"[#*`>]+", "", txt)
    txt = re.sub(r"(?m)^\s*[-•]\s+", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt or "—"


class InsightsInterface(QWidget):
    """Dedicated Data Visualization & AI Agent Observability Center."""

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("insightsInterface")
        self._client = client
        self._workers = WorkerPool()

        self._analytics: dict[str, Any] = {}
        self._runs: list[dict[str, Any]] = []
        self._fetch_id = 0
        self._loaded_once = False
        self._loaded_mutation_seq: int | None = None
        self._last_loaded_at = 0.0
        self._in_flight_mutation_seq: int | None = None
        self._runs_dirty = False
        self._runs_snapshot: Any = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("数据洞察与审计", self))
        t_col.addWidget(
            CaptionLabel(
                "全局会议场景、待办流转与资源使用可视化分析，以及 AI Agent 工具调用轨迹审计与提示词库。",
                self,
            )
        )
        hdr.addLayout(t_col, 1)
        self.definitions_btn = PushButton(FIF.DOCUMENT, "提示词与工具库", self)
        self.definitions_btn.clicked.connect(self._open_definitions)
        self.refresh_btn = PushButton(FIF.SYNC, "刷新洞察数据", self)
        self.refresh_btn.clicked.connect(self.refresh_data)
        hdr.addWidget(self.definitions_btn)
        hdr.addWidget(self.refresh_btn)
        root.addLayout(hdr)

        # 6-cell KPI Ledger
        self.ledger = MetricLedger(
            [
                ("meetings", "会议总数"),
                ("minutes", "会议纪要"),
                ("action_items", "待办事项"),
                ("knowledge", "知识库文档"),
                ("agent_runs", "Agent 调度"),
                ("participants", "参会人员"),
            ],
            self,
            compact=True,
        )
        root.addWidget(self.ledger)

        # Focused 2-tab pivot
        self.pivot = SegmentedWidget(self)
        self.pivot.addItem(routeKey="charts", text="统计图表总览", onClick=lambda: self.stack.setCurrentIndex(0))
        self.pivot.addItem(routeKey="runs", text="Agent 运行审计", onClick=lambda: self.stack.setCurrentIndex(1))
        self.pivot.setCurrentItem("charts")
        root.addWidget(self.pivot)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_charts_tab())
        self.stack.addWidget(self._build_runs_tab())
        self.stack.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.stack, 1)

    def _build_charts_tab(self) -> QWidget:
        charts = QWidget(self)
        charts_row = QHBoxLayout(charts)
        charts_row.setContentsMargins(0, 8, 0, 0)
        charts_row.setSpacing(12)

        # Card 1: Scene Donut
        c1 = CardWidget(charts)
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
        c2 = CardWidget(charts)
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
        c3 = CardWidget(charts)
        c3_lay = QVBoxLayout(c3)
        c3_lay.setContentsMargins(14, 12, 14, 12)
        c3_lay.setSpacing(8)
        c3_lay.addWidget(StrongBodyLabel("会议室排期与组织活跃度", c3))
        self.activity_bars = HorizontalBarsWidget(c3)
        c3_lay.addWidget(self.activity_bars, 1)
        self.c3_footer = CaptionLabel("", c3)
        c3_lay.addWidget(self.c3_footer)
        charts_row.addWidget(c3, 1)

        return charts

    def _build_runs_tab(self) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 6, 0, 0)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.run_type_filter = ComboBox(w)
        self.run_type_filter.addItem("全部任务类型", userData="")
        for c, l in AGENT_TASK_LABELS.items():
            self.run_type_filter.addItem(l, userData=c)
        self.run_type_filter.setFixedWidth(164)
        self.run_type_filter.currentIndexChanged.connect(lambda: self._render_runs(True))
        self.run_search = SearchLineEdit(w)
        self.run_search.setPlaceholderText("搜索会议、输入或输出摘要…")
        self.run_search.setFixedWidth(260)
        self.run_search.textChanged.connect(lambda: self._render_runs(True))
        top.addWidget(self.run_type_filter)
        top.addWidget(self.run_search)
        top.addStretch(1)
        lay.addLayout(top)

        self.run_table = TableWidget(w)
        headers = ["任务类型", "关联会议", "状态", "输出摘要", "工具步数", "执行时间", "详情"]
        self.run_table.setColumnCount(len(headers))
        self.run_table.setHorizontalHeaderLabels(headers)
        self.run_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.run_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.run_table.verticalHeader().setVisible(False)
        self.run_table.setBorderVisible(True)
        self.run_table.setBorderRadius(10)
        self.run_table.setAlternatingRowColors(True)
        self.run_table.setShowGrid(False)
        self.run_table.setWordWrap(False)
        h = self.run_table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.run_table.setColumnWidth(0, 150)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.run_table.setColumnWidth(1, 170)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.run_table.setColumnWidth(2, 82)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.run_table.setColumnWidth(4, 74)
        h.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.run_table.setColumnWidth(5, 142)
        h.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        self.run_table.setColumnWidth(6, 98)

        self.run_pager = PaginationBar(15, w)
        self.run_pager.page_changed.connect(lambda _: self._render_runs(False))
        lay.addWidget(self.run_table, 1)
        lay.addWidget(self.run_pager)
        return w

    def switch_to_tab(self, key: str) -> None:
        idx = 1 if key == "runs" else 0
        self.pivot.setCurrentItem("runs" if idx == 1 else "charts")
        self.stack.setCurrentIndex(idx)

    def _on_tab_changed(self, idx: int) -> None:
        if idx == 1 and self._runs_dirty:
            self._runs_dirty = False
            self._render_runs(False)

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

    def refresh_data(self) -> None:
        self.refresh_btn.setEnabled(False)
        self._fetch_id += 1
        request_id = self._fetch_id
        req_seq = self._client.mutation_seq
        self._in_flight_mutation_seq = req_seq

        def _fetch():
            return run_parallel(
                self._client.get_dashboard,
                self._client.get_admin_analytics,
                lambda: self._client.list_admin_agent_runs(limit=120),
            )

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            dash, analytics, runs = res
            self._loaded_once = True
            self._loaded_mutation_seq = req_seq
            self._last_loaded_at = time.monotonic()
            self._analytics = analytics or {}
            self._runs = runs or []

            runs_by = self._analytics.get("agent_runs_by_type") or []
            total_runs = sum(int(x.get("count") or 0) for x in runs_by) or len(self._runs)
            self.ledger.set_metric("meetings", dash.get("meetings", 0))
            self.ledger.set_metric("minutes", dash.get("minutes", 0))
            self.ledger.set_metric(
                "action_items",
                dash.get("action_items", 0),
                sub=f"待确认 {dash.get('pending_action_items', 0)}",
            )
            self.ledger.set_metric(
                "knowledge",
                dash.get("knowledge_documents", 0),
                sub=f"术语 {dash.get('glossary_terms', 0)}",
            )
            self.ledger.set_metric("agent_runs", total_runs, sub="累计 AI 工具调度")
            self.ledger.set_metric("participants", dash.get("participants", 0))

            self._render_charts()
            if self.stack.currentIndex() == 1:
                self._runs_dirty = False
                self._render_runs(False)
            else:
                self._runs_dirty = True

        def _err(e) -> None:
            if request_id != self._fetch_id:
                return
            toast_error(self, "刷新数据洞察失败", format_error(e))

        def _done() -> None:
            if request_id == self._fetch_id:
                self._in_flight_mutation_seq = None
                self.refresh_btn.setEnabled(True)

        self._workers.run(_fetch, on_ok=_ok, on_err=_err, on_finally=_done)

    def _render_charts(self) -> None:
        a = self._analytics
        pal = CHART_PALETTE_DARK if isDarkTheme() else CHART_PALETTE_LIGHT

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
            f"{PRIORITY_LABELS.get(str(p.get('priority')), str(p.get('priority')))}: {p.get('count', 0)}"
            for p in prios
        )
        self.c2_prio.setText(f"优先级分布：{prio_txt}" if prio_txt else "")

        rooms = sorted(a.get("room_utilization") or [], key=lambda x: int(x.get("meeting_count") or 0), reverse=True)[:4]
        orgs = sorted(a.get("org_activity") or [], key=lambda x: int(x.get("meeting_count") or 0), reverse=True)[:3]
        max_cnt = max(
            [1]
            + [int(r.get("meeting_count") or 0) for r in rooms]
            + [int(o.get("meeting_count") or 0) for o in orgs]
        )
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

    def _render_runs(self, reset: bool) -> None:
        q = self.run_search.text().strip().lower()
        tp_f = str(self.run_type_filter.currentData() or "")
        rows = [
            r
            for r in self._runs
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
        snap = (
            isDarkTheme(),
            tuple(
                (
                    r.get("id"),
                    r.get("task_type"),
                    r.get("meeting_title"),
                    r.get("status"),
                    r.get("output_summary"),
                    len(r.get("tool_traces") or safe_json_list(r.get("tool_traces_json"))),
                    r.get("created_at"),
                )
                for r in page
            ),
        )
        if self._runs_snapshot == snap:
            return
        self._runs_snapshot = snap
        with freeze_table(self.run_table):
            self.run_table.setRowCount(0)
            self.run_table.setRowCount(len(page))
            for i, r in enumerate(page):
                self.run_table.setRowHeight(i, 42)
                tt = str(r.get("task_type") or "")
                self.run_table.setItem(i, 0, QTableWidgetItem(AGENT_TASK_LABELS.get(tt, tt)))
                self.run_table.setItem(i, 1, QTableWidgetItem(str(r.get("meeting_title") or "全局")))
                st_code = str(r.get("status") or "")
                self.run_table.setItem(i, 2, QTableWidgetItem(_RUN_STATUS_LABELS.get(st_code, st_code)))
                summary_clean = _clean_summary_text(r.get("output_summary"))
                sum_item = QTableWidgetItem(summary_clean[:72])
                sum_item.setToolTip(summary_clean)
                self.run_table.setItem(i, 3, sum_item)
                traces = r.get("tool_traces") or safe_json_list(r.get("tool_traces_json"))
                self.run_table.setItem(i, 4, QTableWidgetItem(f"{len(traces)} 步"))
                self.run_table.setItem(i, 5, QTableWidgetItem(format_datetime(r.get("created_at"))))
                wrap = QWidget(self.run_table)
                wrap.setObjectName("TableCellWrap")
                wl = QHBoxLayout(wrap)
                wl.setContentsMargins(6, 4, 14, 4)
                wl.setSpacing(0)
                btn = make_cell_button("轨迹", wrap, height=26)
                btn.clicked.connect(lambda _=False, x=r: _AgentRunDetailDialog(x, self.window()).exec())
                wl.addWidget(btn)
                self.run_table.setCellWidget(i, 6, wrap)

    def _open_definitions(self) -> None:
        def display(data):
            dialog = _AgentDefinitionsDialog(*data, parent=self.window())
            dialog.exec()
            dialog.deleteLater()

        self.definitions_btn.setEnabled(False)
        self._workers.run(
            self._client.get_agent_definitions,
            on_ok=display,
            on_err=lambda e: toast_error(self, "无法加载提示词", format_error(e)),
            on_finally=lambda: self.definitions_btn.setEnabled(True),
        )

    def repaint_charts(self) -> None:
        if self._analytics:
            self._render_charts()
        self.scene_donut.update()
        self.action_bars.update()
        self.activity_bars.update()

    def reapply_theme(self) -> None:
        self._runs_snapshot = None
        self.repaint_charts()
        if self._loaded_once:
            if self.stack.currentIndex() == 1:
                self._runs_dirty = False
                self._render_runs(False)
            else:
                self._runs_dirty = True

    def shutdown(self) -> None:
        self._workers.wait_all(1200)

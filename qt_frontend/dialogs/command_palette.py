"""Ctrl+K Global Command & Resource Quick-Jump Palette."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QListWidget, QListWidgetItem, QWidget
from qfluentwidgets import CaptionLabel, MessageBoxBase, SearchLineEdit, SubtitleLabel

from qt_frontend.api_client import BackendClient
from qt_frontend.theme import SCENE_LABELS, apply_dialog_qss
from qt_frontend.ui_utils import WorkerPool


class CommandPaletteDialog(MessageBoxBase):
    """Instant global command & cross-module search dialog (Ctrl+K)."""

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = client
        self._workers = WorkerPool()
        self._all_entries: list[dict[str, Any]] = []
        self.selected_entry: dict[str, Any] | None = None

        self.viewLayout.addWidget(SubtitleLabel("全局快捷搜索与跳转 (Ctrl+K)", self))
        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("搜索会议、知识文档、专业术语、待办事项或快捷命令…")
        self.search_edit.textChanged.connect(self._filter_list)
        self.search_edit.returnPressed.connect(self._accept_current)
        self.viewLayout.addWidget(self.search_edit)

        self.list_widget = QListWidget(self)
        self.list_widget.setMinimumHeight(200)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_widget.itemDoubleClicked.connect(self._on_item_activated)
        self.viewLayout.addWidget(self.list_widget)

        self.hint_label = CaptionLabel("回车或双击即可跳转；支持拼音/中英文关键词过滤", self)
        self.viewLayout.addWidget(self.hint_label)

        self.yesButton.setText("跳转")
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(560)
        apply_dialog_qss(self.widget)

        self._seed_static_commands()
        self._filter_list("")
        self._load_dynamic_items()
        self.search_edit.setFocus()

    def _seed_static_commands(self) -> None:
        self._all_entries = [
            {"kind": "page", "target": "meetings", "label": "[页面] 会议中心 — 全部会议与快速体验", "search": "会议中心 会议大厅 meetings home"},
            {"kind": "page", "target": "workbench", "label": "[页面] 会议工作台 — 5步全流程（转写/纪要/双语/待办）", "search": "会议工作台 workbench transcript minutes"},
            {"kind": "page", "target": "agent", "label": "[页面] AI Agent 助手 — 对话交流、跨会议分析与自主执行任务", "search": "ai agent 助手 对话 自主 编排 智能体 chat assistant"},
            {"kind": "page", "target": "knowledge", "label": "[页面] 知识库中心 — Hybrid RAG 检索、术语与模板", "search": "知识库 rag knowledge glossary template"},
            {"kind": "page", "target": "insights", "label": "[页面] 数据洞察 — 统计图表与 Agent 审计", "search": "数据洞察 统计 图表 审计 insights analytics agent runs"},
            {"kind": "page", "target": "admin", "label": "[页面] 后台管理 — 组织/会议室/参会人/会议/纪要/待办管理", "search": "后台管理 组织 会议室 参会人 会议 纪要 待办 admin org room participant"},
            {"kind": "page", "target": "settings", "label": "[设置] 模型与系统设置 — 调整 LLM / 语音 ASR / RAG 向量 / SMTP", "search": "模型 设置 系统设置 settings model llm asr embedding deepseek doubao gemini"},
            {"kind": "command", "target": "new_meeting", "label": "[操作] 新建会议 (Ctrl+N)", "search": "新建会议 create new meeting"},
            {"kind": "command", "target": "toggle_theme", "label": "[外观] 切换浅色 / 深色主题", "search": "主题 深色 浅色 dark light theme"},
        ]

    def _load_dynamic_items(self) -> None:
        def _fetch_all() -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for m in self._client.list_meetings()[:40]:
                scene = SCENE_LABELS.get(str(m.get("scene_type") or ""), "")
                rows.append(
                    {
                        "kind": "meeting",
                        "id": int(m["id"]),
                        "label": f"[会议] {m.get('title', '')}  ({scene})",
                        "search": f"{m.get('title', '')} {m.get('host_name', '')} {scene}",
                    }
                )
            for d in self._client.list_knowledge_docs()[:30]:
                rows.append(
                    {
                        "kind": "knowledge",
                        "id": int(d["id"]),
                        "label": f"[知识文档] {d.get('title', '')}",
                        "search": f"{d.get('title', '')} {d.get('tags', '')}",
                    }
                )
            for g in self._client.list_glossary()[:30]:
                rows.append(
                    {
                        "kind": "glossary",
                        "id": int(g["id"]),
                        "label": f"[术语] {g.get('source_term', '')} → {g.get('target_term', '')}",
                        "search": f"{g.get('source_term', '')} {g.get('aliases', '')} {g.get('target_term', '')}",
                    }
                )
            for a in self._client.list_action_items()[:30]:
                rows.append(
                    {
                        "kind": "action_item",
                        "id": int(a["id"]),
                        "meeting_id": a.get("meeting_id"),
                        "label": f"[待办] {a.get('title', '')} ({a.get('assignee_name') or '未指派'})",
                        "search": f"{a.get('title', '')} {a.get('assignee_name', '')}",
                    }
                )
            return rows

        def _ok(items: list[dict[str, Any]]) -> None:
            self._all_entries.extend(items)
            self._filter_list(self.search_edit.text())

        self._workers.run(_fetch_all, on_ok=_ok)

    def _filter_list(self, query: str) -> None:
        q = query.strip().lower()
        self.list_widget.clear()
        for entry in self._all_entries:
            hay = f"{entry['label']} {entry.get('search', '')}".lower()
            if not q or q in hay:
                item = QListWidgetItem(entry["label"])
                item.setToolTip(entry["label"])
                item.setData(Qt.ItemDataRole.UserRole, entry)
                self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        self.selected_entry = item.data(Qt.ItemDataRole.UserRole)
        self.accept()

    def _accept_current(self) -> None:
        cur = self.list_widget.currentItem()
        if cur is not None:
            self.selected_entry = cur.data(Qt.ItemDataRole.UserRole)
            self.accept()

    def validate(self) -> bool:
        cur = self.list_widget.currentItem()
        if cur is not None:
            self.selected_entry = cur.data(Qt.ItemDataRole.UserRole)
            return True
        return False

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._workers.wait_all(800)
        super().closeEvent(event)

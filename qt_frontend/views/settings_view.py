"""Dedicated Model & System Settings Interface (模型与系统设置) — LLM, ASR/TTS, RAG Embedding/Rerank, SMTP & Local Data Maintenance."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon as FIF,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SegmentedWidget,
    StrongBodyLabel,
    TitleLabel,
)

from qt_frontend.api_client import BackendClient, run_parallel
from qt_frontend.meeting_flow import asr_available
from qt_frontend.theme import LANG_LABELS, make_tag, make_vline, ui_font
from qt_frontend.ui_utils import (
    WorkerPool,
    confirm_dialog,
    format_error,
    toast_error,
    toast_info,
    toast_success,
    toast_warning,
)


class SettingsInterface(QWidget):
    """Top-level Model Configuration & System Operations Page."""

    settings_updated = pyqtSignal(dict)
    demo_reset_completed = pyqtSignal()

    def __init__(self, client: BackendClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsInterface")
        self._client = client
        self._workers = WorkerPool()
        self.reset_guard: Callable[[], bool] | None = None

        self._settings: dict[str, Any] = {}
        self._health: dict[str, Any] = {}
        self._fetch_id = 0
        self._loaded_once = False
        self._loaded_mutation_seq: int | None = None
        self._last_loaded_at = 0.0
        self._in_flight_mutation_seq: int | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        t_col = QVBoxLayout()
        t_col.setSpacing(2)
        t_col.addWidget(TitleLabel("模型与系统设置", self))
        sub = CaptionLabel(
            "集中配置对话大模型 (LLM)、语音识别与播报 (ASR/TTS)、RAG 向量检索、SMTP 邮件及本地数据运维。",
            self,
        )
        sub.setWordWrap(True)
        t_col.addWidget(sub)
        hdr.addLayout(t_col, 1)

        self.refresh_btn = PushButton(FIF.SYNC, "刷新状态", self)
        self.refresh_btn.clicked.connect(self.refresh_data)
        self.save_top_btn = PrimaryPushButton(FIF.SAVE, "保存全部设置", self)
        self.save_top_btn.clicked.connect(self._save_settings)
        hdr.addWidget(self.refresh_btn)
        hdr.addWidget(self.save_top_btn)
        root.addLayout(hdr)

        # Compact, clickable 4-column engine status strip (click any item to jump to its config tab)
        self.status_bar = QFrame(self)
        self.status_bar.setObjectName("SectionPanel")
        sb_lay = QHBoxLayout(self.status_bar)
        sb_lay.setContentsMargins(10, 8, 10, 8)
        sb_lay.setSpacing(8)
        self._status_items: dict[str, tuple[StrongBodyLabel, QLabel]] = {}
        self._status_cells: dict[str, QFrame] = {}
        for idx, (key, title, tab_key, tab_idx) in enumerate(
            (
                ("llm", "对话模型 (LLM)", "llm", 0),
                ("asr", "语音识别 (ASR)", "asr", 1),
                ("embedding", "RAG 向量检索", "rag", 2),
                ("storage", "存储与发信", "ops", 3),
            )
        ):
            if idx > 0:
                sb_lay.addWidget(make_vline())
            cell = QFrame(self.status_bar)
            cell.setObjectName("SettingsStatusCell")
            cell.setCursor(Qt.CursorShape.PointingHandCursor)
            cell.setToolTip(f"点击直达「{title}」配置页")
            cell.mousePressEvent = (  # type: ignore[method-assign]
                lambda _ev, tk=tab_key, ti=tab_idx: self.switch_to_tab(tk, ti)
            )
            c_lay = QVBoxLayout(cell)
            c_lay.setContentsMargins(8, 4, 8, 4)
            c_lay.setSpacing(4)
            top_line = QHBoxLayout()
            top_line.setSpacing(6)
            lbl = CaptionLabel(title, cell)
            tag = make_tag("加载中", "neutral")
            top_line.addWidget(lbl)
            top_line.addStretch(1)
            top_line.addWidget(tag)
            val = StrongBodyLabel("—", cell)
            val.setFont(ui_font(10, bold=True))
            val.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            c_lay.addLayout(top_line)
            c_lay.addWidget(val)
            self._status_items[key] = (val, tag)
            self._status_cells[key] = cell
            sb_lay.addWidget(cell, 1)
        root.addWidget(self.status_bar)

        # Focused 4-tab switcher so every form gets full horizontal width with zero clipping
        self.pivot = SegmentedWidget(self)
        for key, label, idx in (
            ("llm", "对话大模型 (LLM)", 0),
            ("asr", "语音识别与播报 (ASR/TTS)", 1),
            ("rag", "RAG 向量与精排", 2),
            ("ops", "SMTP 邮件与数据运维", 3),
        ):
            self.pivot.addItem(
                routeKey=key,
                text=label,
                onClick=lambda _=False, i=idx: self.stack.setCurrentIndex(i),
            )
        self.pivot.setCurrentItem("llm")
        root.addWidget(self.pivot)

        # Stacked full-width settings pages inside vertical-only scroll containers
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._wrap_scroll(self._build_llm_card()))
        self.stack.addWidget(self._wrap_scroll(self._build_asr_card()))
        self.stack.addWidget(self._wrap_scroll(self._build_rag_card()))
        self.stack.addWidget(self._wrap_scroll(self._build_ops_card()))
        root.addWidget(self.stack, 1)

        # Fixed bottom feedback & action strip
        footer = QFrame(self)
        footer.setObjectName("SectionPanel")
        f_lay = QHBoxLayout(footer)
        f_lay.setContentsMargins(14, 10, 14, 10)
        f_lay.setSpacing(8)
        self.conn_result_lbl = CaptionLabel(
            "修改参数后点击「保存全部设置」立即生效；也可先点击各页右上角的连通性测试按钮验证接口。",
            footer,
        )
        self.conn_result_lbl.setWordWrap(True)
        self.clear_keys_btn = PushButton("清空已存密钥", footer)
        self.clear_keys_btn.clicked.connect(self._clear_api_keys)
        self.save_cfg_btn = PrimaryPushButton(FIF.SAVE, "保存全部设置", footer)
        self.save_cfg_btn.clicked.connect(self._save_settings)
        f_lay.addWidget(self.conn_result_lbl, 1)
        f_lay.addWidget(self.clear_keys_btn)
        f_lay.addWidget(self.save_cfg_btn)
        root.addWidget(footer)

    def switch_to_tab(self, tab_key: str, tab_idx: int | None = None) -> None:
        idx_map = {"llm": 0, "asr": 1, "rag": 2, "ops": 3}
        idx = tab_idx if tab_idx is not None else idx_map.get(tab_key, 0)
        self.pivot.setCurrentItem(tab_key)
        self.stack.setCurrentIndex(idx)

    def _wrap_scroll(self, content: QWidget) -> QScrollArea:
        scroll = QScrollArea(self.stack)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        wrapper = QWidget(scroll)
        w_lay = QVBoxLayout(wrapper)
        w_lay.setContentsMargins(0, 4, 4, 8)
        w_lay.setSpacing(10)
        w_lay.addWidget(content)
        w_lay.addStretch(1)
        scroll.setWidget(wrapper)
        return scroll

    @staticmethod
    def _make_form() -> QFormLayout:
        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return form

    @staticmethod
    def _make_desc(text: str, parent: QWidget) -> CaptionLabel:
        lbl = CaptionLabel(text, parent)
        lbl.setWordWrap(True)
        return lbl

    def _build_llm_card(self) -> CardWidget:
        card = CardWidget()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.addWidget(StrongBodyLabel("对话与纪要大模型 (LLM)", card))
        hdr.addStretch(1)
        self.test_llm_btn = PushButton("测试 LLM 连通性", card)
        self.test_llm_btn.clicked.connect(lambda: self._test_conn("llm"))
        hdr.addWidget(self.test_llm_btn)
        lay.addLayout(hdr)

        lay.addWidget(
            self._make_desc(
                "用于会议纪要生成、自主 Agent 调度、双语翻译润色、流式问答与邮件草稿起草；未配置密钥时自动回退本地规则引擎。",
                card,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        preset_row.addWidget(CaptionLabel("快捷预设：", card))
        self.preset_deepseek_btn = PushButton("DeepSeek V4.1 Flash", card)
        self.preset_deepseek_btn.clicked.connect(lambda: self._apply_ai_preset("deepseek"))
        self.preset_deepseek_pro_btn = PushButton("DeepSeek V4 Pro", card)
        self.preset_deepseek_pro_btn.clicked.connect(lambda: self._apply_ai_preset("deepseek_pro"))
        self.preset_openai_btn = PushButton("OpenAI / 自定义兼容", card)
        self.preset_openai_btn.clicked.connect(lambda: self._apply_ai_preset("openai"))
        for b in (self.preset_deepseek_btn, self.preset_deepseek_pro_btn, self.preset_openai_btn):
            preset_row.addWidget(b)
        preset_row.addStretch(1)
        lay.addLayout(preset_row)

        form = self._make_form()
        self.llm_url = LineEdit(card)
        self.llm_url.setPlaceholderText("https://api.deepseek.com/v1 或自定义 OpenAI 兼容地址")
        self.llm_model = LineEdit(card)
        self.llm_model.setPlaceholderText("deepseek-flash / deepseek-v4-pro / gpt-4o-mini")
        self.llm_key = PasswordLineEdit(card)
        self.llm_key.setPlaceholderText("留空保持现有密钥不变")

        lang_row = QHBoxLayout()
        lang_row.setSpacing(8)
        self.def_src_lang = ComboBox(card)
        self.def_tgt_lang = ComboBox(card)
        for c in ("zh", "en", "ja"):
            self.def_src_lang.addItem(LANG_LABELS[c], userData=c)
            self.def_tgt_lang.addItem(LANG_LABELS[c], userData=c)
        lang_row.addWidget(self.def_src_lang, 1)
        lang_row.addWidget(CaptionLabel("→", card))
        lang_row.addWidget(self.def_tgt_lang, 1)

        form.addRow("Base URL", self.llm_url)
        form.addRow("模型名称 (Model)", self.llm_model)
        form.addRow("API Key", self.llm_key)
        form.addRow("新建会议默认语种", lang_row)
        lay.addLayout(form)
        return card

    def _build_asr_card(self) -> CardWidget:
        card = CardWidget()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.addWidget(StrongBodyLabel("语音识别与神经播报 (ASR / edge-tts)", card))
        hdr.addStretch(1)
        self.test_asr_btn = PushButton("测试 ASR 状态", card)
        self.test_asr_btn.clicked.connect(lambda: self._test_conn("asr"))
        hdr.addWidget(self.test_asr_btn)
        lay.addLayout(hdr)

        lay.addWidget(
            self._make_desc(
                "用于录音文件转写、麦克风录音与实时双语同传；推荐使用豆包语音 2.0（支持说话人分离）或云端 OpenAI Whisper 兼容 API。",
                card,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        preset_row.addWidget(CaptionLabel("快捷预设：", card))
        self.preset_doubao_btn = PushButton("豆包语音 2.0 (Seed-ASR)", card)
        self.preset_doubao_btn.clicked.connect(lambda: self._apply_ai_preset("doubao_asr"))
        self.preset_whisper_btn = PushButton("OpenAI Whisper", card)
        self.preset_whisper_btn.clicked.connect(lambda: self._apply_ai_preset("openai_whisper"))
        self.preset_local_asr_btn = PushButton("本地离线模式", card)
        self.preset_local_asr_btn.clicked.connect(lambda: self._apply_ai_preset("local_asr"))
        for b in (self.preset_doubao_btn, self.preset_whisper_btn, self.preset_local_asr_btn):
            preset_row.addWidget(b)
        preset_row.addStretch(1)
        lay.addLayout(preset_row)

        form = self._make_form()
        self.asr_mode = ComboBox(card)
        for c, l in (
            ("doubao_asr", "豆包语音识别 2.0（火山引擎 Seed-ASR）"),
            ("openai_whisper", "云端 OpenAI Whisper 兼容 API"),
            ("local", "本地默认 / 内置离线引擎"),
            ("faster_whisper", "本地 Faster-Whisper 离线模型"),
        ):
            self.asr_mode.addItem(l, userData=c)
        self.asr_mode.currentIndexChanged.connect(self._on_asr_mode_changed)
        self.asr_url = LineEdit(card)
        self.asr_model = LineEdit(card)
        self.asr_app_id = LineEdit(card)
        self.asr_app_id.setPlaceholderText("可选：豆包旧版鉴权 APP ID（新版单 API Key 请留空）")
        self.asr_key = PasswordLineEdit(card)
        self.asr_key.setPlaceholderText("留空保持现有 ASR 密钥")
        self.tts_voice = LineEdit(card)
        self.tts_voice.setPlaceholderText("zh-CN-XiaoxiaoNeural")

        form.addRow("ASR 引擎模式", self.asr_mode)
        form.addRow("ASR Base URL", self.asr_url)
        form.addRow("Model / Resource ID", self.asr_model)
        form.addRow("ASR App ID", self.asr_app_id)
        form.addRow("ASR API Key / Token", self.asr_key)
        form.addRow("edge-tts 播报音色", self.tts_voice)
        lay.addLayout(form)
        return card

    def _build_rag_card(self) -> CardWidget:
        card = CardWidget()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 16, 20, 18)
        lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.addWidget(StrongBodyLabel("RAG 向量检索与精排 (Embedding / Rerank)", card))
        hdr.addStretch(1)
        self.test_emb_btn = PushButton("测试 Embedding 连通性", card)
        self.test_emb_btn.clicked.connect(lambda: self._test_conn("embedding"))
        hdr.addWidget(self.test_emb_btn)
        lay.addLayout(hdr)

        lay.addWidget(
            self._make_desc(
                "默认推荐 Google Gemini 原生向量模型（gemini-embedding-001）+ RRF 混合召回；未填写密钥时自动回退本地 BM25 + TF-IDF 混合检索。",
                card,
            )
        )

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        preset_row.addWidget(CaptionLabel("快捷预设：", card))
        self.preset_gemini_emb_btn = PushButton("Google Gemini 向量 (推荐)", card)
        self.preset_gemini_emb_btn.clicked.connect(lambda: self._apply_ai_preset("gemini_embedding"))
        self.preset_openai_emb_btn = PushButton("OpenAI 兼容向量", card)
        self.preset_openai_emb_btn.clicked.connect(lambda: self._apply_ai_preset("openai_embedding"))
        preset_row.addWidget(self.preset_gemini_emb_btn)
        preset_row.addWidget(self.preset_openai_emb_btn)
        preset_row.addStretch(1)
        lay.addLayout(preset_row)

        form = self._make_form()
        self.emb_provider = ComboBox(card)
        for c, l in (
            ("auto", "自动识别（默认 Gemini）"),
            ("gemini", "Google Gemini 原生向量"),
            ("openai", "OpenAI 兼容向量 API"),
        ):
            self.emb_provider.addItem(l, userData=c)
        self.emb_provider.currentIndexChanged.connect(self._on_emb_provider_changed)
        self.emb_url = LineEdit(card)
        self.emb_url.setPlaceholderText("https://generativelanguage.googleapis.com/v1beta")
        self.emb_model = LineEdit(card)
        self.emb_model.setPlaceholderText("gemini-embedding-001")
        self.emb_key = PasswordLineEdit(card)
        self.emb_key.setPlaceholderText("留空使用本地 Hybrid 索引或保持现有密钥")

        self.rerank_url = LineEdit(card)
        self.rerank_url.setPlaceholderText("可选：如 https://api.jina.ai/v1/rerank")
        self.rerank_model = LineEdit(card)
        self.rerank_model.setPlaceholderText("可选：BAAI/bge-reranker-v2-m3")
        self.rerank_key = PasswordLineEdit(card)
        self.rerank_key.setPlaceholderText("可选：Rerank API Key（留空保持不变）")

        form.addRow("向量服务商", self.emb_provider)
        form.addRow("Embedding URL", self.emb_url)
        form.addRow("Embedding 模型", self.emb_model)
        form.addRow("Embedding Key", self.emb_key)
        form.addRow("Rerank API 地址", self.rerank_url)
        form.addRow("Rerank 模型名", self.rerank_model)
        form.addRow("Rerank API Key", self.rerank_key)
        lay.addLayout(form)
        return card

    def _build_ops_card(self) -> QWidget:
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # Card A: SMTP
        smtp_card = CardWidget(container)
        s_lay = QVBoxLayout(smtp_card)
        s_lay.setContentsMargins(20, 16, 20, 18)
        s_lay.setSpacing(12)
        s_lay.addWidget(StrongBodyLabel("SMTP 邮件直发配置（可选）", smtp_card))
        s_lay.addWidget(
            self._make_desc(
                "配置 SMTP 后可在会议工作台的邮件草稿弹窗中直接发送跟进邮件；未配置时仍支持一键导出标准 .eml 文件。",
                smtp_card,
            )
        )
        form = self._make_form()
        host_port = QHBoxLayout()
        host_port.setSpacing(8)
        self.smtp_host = LineEdit(smtp_card)
        self.smtp_host.setPlaceholderText("smtp.qq.com / smtp.gmail.com")
        self.smtp_port = LineEdit(smtp_card)
        self.smtp_port.setPlaceholderText("465")
        self.smtp_port.setFixedWidth(96)
        host_port.addWidget(self.smtp_host, 1)
        host_port.addWidget(CaptionLabel("端口", smtp_card))
        host_port.addWidget(self.smtp_port)

        self.smtp_user = LineEdit(smtp_card)
        self.smtp_user.setPlaceholderText("noreply@company.com")
        self.smtp_from = LineEdit(smtp_card)
        self.smtp_from.setPlaceholderText("留空默认同发信账号")
        self.smtp_pass = PasswordLineEdit(smtp_card)
        self.smtp_pass.setPlaceholderText("SMTP 授权码 / 密码（留空保持不变）")

        form.addRow("SMTP 服务器", host_port)
        form.addRow("SMTP 发信账号", self.smtp_user)
        form.addRow("发件人 (From)", self.smtp_from)
        form.addRow("SMTP 授权码", self.smtp_pass)
        s_lay.addLayout(form)
        lay.addWidget(smtp_card)

        # Card B: Local Database & Maintenance
        ops_card = CardWidget(container)
        o_lay = QVBoxLayout(ops_card)
        o_lay.setContentsMargins(20, 16, 20, 18)
        o_lay.setSpacing(10)
        o_lay.addWidget(StrongBodyLabel("数据库引擎与本地数据运维", ops_card))
        self.db_info_lbl = CaptionLabel("", ops_card)
        self.db_info_lbl.setWordWrap(True)
        self.db_info_lbl.setFont(ui_font(9, mono=True))
        o_lay.addWidget(self.db_info_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        b_dir = PushButton(FIF.FOLDER, "打开本地数据目录", ops_card)
        b_dir.clicked.connect(self._open_data_dir)
        self.backup_db_btn = PushButton(FIF.SAVE_COPY, "WAL 安全热备数据库", ops_card)
        self.backup_db_btn.setToolTip("使用 SQLite WAL 在线热备接口安全导出本地数据库副本")
        self.backup_db_btn.clicked.connect(self._backup_sqlite_db)
        b_rst = PushButton(FIF.SYNC, "初始化 / 重置默认示例数据", ops_card)
        b_rst.clicked.connect(self._reset_demo_data)
        btn_row.addWidget(b_dir)
        btn_row.addWidget(self.backup_db_btn)
        btn_row.addWidget(b_rst)
        btn_row.addStretch(1)
        o_lay.addLayout(btn_row)
        lay.addWidget(ops_card)
        return container

    # =========================================================================
    # Data Loading & Rendering
    # =========================================================================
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
            return run_parallel(self._client.health, self._client.get_settings)

        def _ok(res) -> None:
            if request_id != self._fetch_id:
                return
            health, settings = res
            self._loaded_once = True
            self._loaded_mutation_seq = req_seq
            self._last_loaded_at = time.monotonic()
            self._health = health or {}
            self._settings = settings or {}
            self._render_settings()

        def _err(e) -> None:
            if request_id != self._fetch_id:
                return
            toast_error(self, "加载系统设置失败", format_error(e))

        def _done() -> None:
            if request_id == self._fetch_id:
                self._in_flight_mutation_seq = None
                self.refresh_btn.setEnabled(True)

        self._workers.run(_fetch, on_ok=_ok, on_err=_err, on_finally=_done)

    @staticmethod
    def _set_status_item(item: tuple[StrongBodyLabel, QLabel], value: str, tag_text: str, tone: str) -> None:
        val_lbl, tag_lbl = item
        val_lbl.setText(value)
        val_lbl.setToolTip(value)
        if tag_lbl.text() != tag_text:
            tag_lbl.setText(tag_text)
        if tag_lbl.property("tagTone") != tone:
            tag_lbl.setProperty("tagTone", tone)
            tag_lbl.style().unpolish(tag_lbl)
            tag_lbl.style().polish(tag_lbl)
            tag_lbl.update()

    def _render_settings(self) -> None:
        s = self._settings

        # LLM
        self.llm_url.setText(str(s.get("llm_base_url") or ""))
        self.llm_model.setText(str(s.get("llm_model") or ""))
        self.llm_key.clear()
        self.llm_key.setPlaceholderText(
            "已配置 LLM 密钥（留空保持不变）" if s.get("has_llm_api_key") else "未配置密钥，当前使用本地规则引擎"
        )

        # Embedding & Rerank
        prov = str(s.get("embedding_provider") or "auto").strip().lower()
        self.emb_provider.blockSignals(True)
        for i in range(self.emb_provider.count()):
            if self.emb_provider.itemData(i) == prov:
                self.emb_provider.setCurrentIndex(i)
                break
        self.emb_provider.blockSignals(False)
        self.emb_url.setText(str(s.get("embedding_base_url") or ""))
        self.emb_model.setText(str(s.get("embedding_model") or ""))
        self.emb_key.clear()
        self.emb_key.setPlaceholderText(
            "已配置向量密钥（留空不变）" if s.get("has_embedding_api_key") else "留空回退本地 BM25+TF-IDF"
        )
        self.rerank_url.setText(str(s.get("rerank_base_url") or ""))
        self.rerank_model.setText(str(s.get("rerank_model") or ""))
        self.rerank_key.clear()
        self.rerank_key.setPlaceholderText(
            "已配置 Rerank 密钥（留空不变）" if s.get("has_rerank_api_key") else "可选：Rerank API Key"
        )

        # ASR & TTS
        raw_mode = str(s.get("asr_mode") or "local").strip().lower()
        norm_mode = (
            "doubao_asr"
            if raw_mode in {"doubao_asr", "doubao", "volcengine", "volc", "doubao_flash", "bytedance"}
            else "openai_whisper"
            if raw_mode in {"api", "whisper_api", "openai", "whisper", "external", "openai_whisper"}
            else "faster_whisper"
            if raw_mode in {"faster-whisper", "local_whisper", "faster_whisper"}
            else "local"
        )
        self.asr_mode.blockSignals(True)
        for i in range(self.asr_mode.count()):
            if self.asr_mode.itemData(i) == norm_mode:
                self.asr_mode.setCurrentIndex(i)
                break
        self.asr_mode.blockSignals(False)
        self.asr_url.setText(str(s.get("asr_base_url") or ""))
        self.asr_model.setText(str(s.get("asr_model") or ""))
        self.asr_app_id.setText(str(s.get("asr_app_id") or ""))
        self.asr_key.clear()
        self._refresh_asr_field_hints(norm_mode, has_key=bool(s.get("has_asr_api_key")))
        self.tts_voice.setText(str(s.get("tts_voice") or "zh-CN-XiaoxiaoNeural"))

        # Languages
        for cb, k in ((self.def_src_lang, "default_language"), (self.def_tgt_lang, "default_target_language")):
            for i in range(cb.count()):
                if cb.itemData(i) == s.get(k):
                    cb.setCurrentIndex(i)
                    break

        # SMTP
        self.smtp_host.setText(str(s.get("smtp_host") or ""))
        self.smtp_port.setText(str(s.get("smtp_port") or "465"))
        self.smtp_user.setText(str(s.get("smtp_username") or ""))
        self.smtp_from.setText(str(s.get("smtp_from") or ""))
        self.smtp_pass.clear()
        self.smtp_pass.setPlaceholderText(
            "已配置 SMTP 密码（留空不变）" if s.get("has_smtp_password") else "SMTP 授权码 / 密码"
        )

        # Compact status bar items
        if s.get("has_llm_api_key"):
            self._set_status_item(
                self._status_items["llm"],
                str(s.get("llm_model") or "外部大模型"),
                "已配置",
                "success",
            )
        else:
            self._set_status_item(self._status_items["llm"], "离线规则引擎", "待配置", "warning")

        if asr_available(s):
            asr_lbl = (
                "豆包语音 2.0"
                if norm_mode == "doubao_asr"
                else "云端 Whisper"
                if norm_mode == "openai_whisper"
                else "本地 Whisper"
            )
            self._set_status_item(self._status_items["asr"], asr_lbl, "已就绪", "success")
        else:
            self._set_status_item(self._status_items["asr"], "未启用语音识别", "待配置", "warning")

        if s.get("has_embedding_api_key"):
            self._set_status_item(
                self._status_items["embedding"],
                str(s.get("embedding_model") or "云端向量"),
                "向量增强",
                "success",
            )
        else:
            self._set_status_item(self._status_items["embedding"], "本地混合检索", "BM25+TF-IDF", "neutral")

        dialect = str(self._health.get("db_dialect") or "sqlite").lower()
        db_label = "MySQL 8.0" if "mysql" in dialect else "SQLite"
        smtp_tag = "SMTP 已配" if s.get("has_smtp_configured") else "仅导出 .eml"
        self._set_status_item(
            self._status_items["storage"],
            db_label,
            smtp_tag,
            "success" if s.get("has_smtp_configured") else "neutral",
        )

        # DB info details
        db_path = self._locate_db_path()
        ver = str(self._health.get("app_version") or self._health.get("version") or "2.4.2")
        db_bytes = int(self._health.get("db_size_bytes") or 0)
        is_mysql = "mysql" in dialect
        if not is_mysql and db_bytes <= 0 and db_path and db_path.exists():
            db_bytes = db_path.stat().st_size
        kb = db_bytes / 1024.0
        if is_mysql:
            self.db_info_lbl.setToolTip("当前由独立 MySQL 8.0 服务承载数据，建议使用 mysqldump 或数据库平台快照进行备份。")
            size_part = f"   ·   当前体积：{kb:.1f} KB" if db_bytes > 0 else ""
            self.db_info_lbl.setText(
                f"应用版本：v{ver}   ·   存储引擎：MySQL 8.0{size_part}   ·   建议使用 mysqldump 或云端快照备份"
            )
            self.backup_db_btn.setEnabled(False)
            self.backup_db_btn.setToolTip("WAL 安全热备仅适用于本地 SQLite 模式；当前连接 MySQL 8.0，请使用 mysqldump 备份。")
        elif db_path:
            wrapped_path = str(db_path).replace("\\", "\\\u200b").replace("/", "/\u200b")
            self.db_info_lbl.setToolTip(str(db_path))
            self.db_info_lbl.setText(
                f"应用版本：v{ver}   ·   存储引擎：SQLite (WAL)   ·   当前体积：{kb:.1f} KB\n数据库路径：{wrapped_path}"
            )
            self.backup_db_btn.setEnabled(True)
            self.backup_db_btn.setToolTip("使用 SQLite WAL 在线热备接口安全导出本地数据库副本")
        else:
            self.db_info_lbl.setToolTip("")
            self.db_info_lbl.setText(f"应用版本：v{ver}   ·   存储引擎：{db_label}")
            self.backup_db_btn.setEnabled(False)

    def _refresh_asr_field_hints(self, mode: str, *, has_key: bool = False) -> None:
        if mode == "doubao_asr":
            self.asr_url.setPlaceholderText("https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash")
            self.asr_model.setPlaceholderText("volc.seedasr.auc（录音文件识别 2.0）")
            self.asr_app_id.setPlaceholderText("可选：旧版鉴权 APP ID（新版单 API Key 请留空）")
            self.asr_key.setPlaceholderText(
                "已配置豆包语音密钥（留空不变）" if has_key else "豆包语音 API Key（或 Access Token）"
            )
        elif mode == "openai_whisper":
            self.asr_url.setPlaceholderText("https://api.openai.com/v1")
            self.asr_model.setPlaceholderText("whisper-1 或 gpt-4o-mini-transcribe")
            self.asr_app_id.setPlaceholderText("OpenAI Whisper 模式无需填写")
            self.asr_key.setPlaceholderText("已配置 ASR 密钥（留空不变）" if has_key else "云端 ASR API Key")
        else:
            self.asr_url.setPlaceholderText("本地模式无需填写")
            self.asr_model.setPlaceholderText("留空使用默认本地模型")
            self.asr_app_id.setPlaceholderText("本地模式无需填写")
            self.asr_key.setPlaceholderText("本地模式无需密钥")

    def _on_asr_mode_changed(self) -> None:
        mode = str(self.asr_mode.currentData() or "local")
        cur_url = self.asr_url.text().strip()
        cur_model = self.asr_model.text().strip()
        if mode == "doubao_asr":
            if not cur_url or "api.openai.com" in cur_url or "api.deepseek.com" in cur_url:
                self.asr_url.setText("https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash")
            if not cur_model or cur_model in {"whisper-1", "tiny", "small"}:
                self.asr_model.setText("volc.seedasr.auc")
        elif mode == "openai_whisper":
            if not cur_url or "openspeech.bytedance.com" in cur_url:
                self.asr_url.setText("https://api.openai.com/v1")
            if not cur_model or cur_model.startswith("volc."):
                self.asr_model.setText("whisper-1")
        self._refresh_asr_field_hints(mode, has_key=bool(self._settings.get("has_asr_api_key")))

    def _on_emb_provider_changed(self) -> None:
        prov = str(self.emb_provider.currentData() or "auto")
        if prov == "gemini":
            self.emb_url.setText("https://generativelanguage.googleapis.com/v1beta")
            if not self.emb_model.text().strip() or "embedding-3" in self.emb_model.text():
                self.emb_model.setText("gemini-embedding-001")
        elif prov == "openai":
            if "googleapis.com" in self.emb_url.text():
                self.emb_url.setText("https://api.openai.com/v1")
            if not self.emb_model.text().strip() or "gemini" in self.emb_model.text():
                self.emb_model.setText("text-embedding-3-small")

    def _apply_ai_preset(self, preset: str) -> None:
        if preset == "deepseek":
            self.llm_url.setText("https://api.deepseek.com/v1")
            self.llm_model.setText("deepseek-flash")
            toast_info(self, "已填入 DeepSeek V4.1 Flash 预设", "请补充 API Key 后点击保存并测试连通性。")
        elif preset == "deepseek_pro":
            self.llm_url.setText("https://api.deepseek.com/v1")
            self.llm_model.setText("deepseek-v4-pro")
            toast_info(self, "已填入 DeepSeek V4 Pro 预设", "适合深度推理与长会议归并，请补充 API Key 后保存。")
        elif preset == "openai":
            self.llm_url.setText("https://api.openai.com/v1")
            self.llm_model.setText("gpt-4o-mini")
            toast_info(self, "已填入 OpenAI 兼容预设", "可直接使用或修改为任意 OpenAI 兼容网关地址与模型名。")
        elif preset == "doubao_asr":
            self._select_combo_data(self.asr_mode, "doubao_asr")
            self.asr_url.setText("https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash")
            self.asr_model.setText("volc.seedasr.auc")
            toast_info(self, "已填入豆包语音 2.0 预设", "请填写 API Key 后保存并测试 ASR 连通。")
        elif preset == "openai_whisper":
            self._select_combo_data(self.asr_mode, "openai_whisper")
            self.asr_url.setText("https://api.openai.com/v1")
            self.asr_model.setText("whisper-1")
            toast_info(self, "已填入 OpenAI Whisper 预设", "请填写 ASR API Key 后保存。")
        elif preset == "local_asr":
            self._select_combo_data(self.asr_mode, "local")
            toast_info(self, "已切换为本地离线 ASR 模式", "点击保存后生效。")
        elif preset == "gemini_embedding":
            self._select_combo_data(self.emb_provider, "gemini")
            self.emb_url.setText("https://generativelanguage.googleapis.com/v1beta")
            self.emb_model.setText("gemini-embedding-001")
            toast_info(self, "已填入 Google Gemini 向量预设", "请填写 Gemini API Key 后保存并测试 Embedding。")
        elif preset == "openai_embedding":
            self._select_combo_data(self.emb_provider, "openai")
            self.emb_url.setText("https://api.openai.com/v1")
            self.emb_model.setText("text-embedding-3-small")
            toast_info(self, "已填入 OpenAI 向量预设", "请填写 Embedding Key 后保存。")

    @staticmethod
    def _select_combo_data(combo: ComboBox, target: str) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == target:
                combo.setCurrentIndex(i)
                return

    def _build_settings_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "llm_base_url": self.llm_url.text().strip(),
            "llm_model": self.llm_model.text().strip(),
            "embedding_provider": self.emb_provider.currentData() or "auto",
            "embedding_base_url": self.emb_url.text().strip(),
            "embedding_model": self.emb_model.text().strip(),
            "rerank_base_url": self.rerank_url.text().strip(),
            "rerank_model": self.rerank_model.text().strip(),
            "asr_mode": self.asr_mode.currentData() or "local",
            "asr_app_id": self.asr_app_id.text().strip(),
            "asr_base_url": self.asr_url.text().strip(),
            "asr_model": self.asr_model.text().strip(),
            "tts_voice": self.tts_voice.text().strip() or "zh-CN-XiaoxiaoNeural",
            "smtp_host": self.smtp_host.text().strip(),
            "smtp_port": self.smtp_port.text().strip() or "465",
            "smtp_username": self.smtp_user.text().strip(),
            "smtp_from": self.smtp_from.text().strip(),
            "default_language": self.def_src_lang.currentData() or "zh",
            "default_target_language": self.def_tgt_lang.currentData() or "en",
        }
        if self.llm_key.text().strip():
            payload["llm_api_key"] = self.llm_key.text().strip()
        if self.emb_key.text().strip():
            payload["embedding_api_key"] = self.emb_key.text().strip()
        if self.rerank_key.text().strip():
            payload["rerank_api_key"] = self.rerank_key.text().strip()
        if self.asr_key.text().strip():
            payload["asr_api_key"] = self.asr_key.text().strip()
        if self.smtp_pass.text().strip():
            payload["smtp_password"] = self.smtp_pass.text().strip()
        return payload

    def _save_settings(self) -> None:
        self.save_cfg_btn.setEnabled(False)
        self.save_top_btn.setEnabled(False)

        def _saved(s: dict[str, Any]) -> None:
            self._settings = s
            self._render_settings()
            self.settings_updated.emit(dict(s))
            toast_success(self, "模型与系统设置已保存并生效")

        def _done() -> None:
            self.save_cfg_btn.setEnabled(True)
            self.save_top_btn.setEnabled(True)

        self._workers.run(
            self._client.update_settings,
            self._build_settings_payload(),
            on_ok=_saved,
            on_err=lambda e: toast_error(self, "保存设置失败", format_error(e)),
            on_finally=_done,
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
            on_err=lambda e: (
                self.conn_result_lbl.setText(format_error(e)),
                toast_error(self, "连通检测失败", format_error(e)),
            ),
        )

    def _clear_api_keys(self) -> None:
        if not confirm_dialog(
            self,
            "清空已存 API 密钥",
            "确定清除本地保存的 LLM、Embedding、Rerank、ASR 与 SMTP 密钥吗？（清除后将回退本地离线智能引擎）",
            yes_text="确认清空",
        ):
            return

        def _cleared(s: dict[str, Any]) -> None:
            self._settings = s
            self._render_settings()
            self.settings_updated.emit(dict(s))
            toast_success(self, "已清空所有外部 API 密钥")

        self._workers.run(
            self._client.update_settings,
            {
                "llm_api_key": "",
                "embedding_api_key": "",
                "rerank_api_key": "",
                "asr_api_key": "",
                "asr_app_id": "",
                "smtp_password": "",
            },
            on_ok=_cleared,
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
        if "mysql" in str(self._health.get("db_dialect") or "").lower():
            toast_info(self, "当前为 MySQL 8.0 引擎", "WAL 热备仅适用于本地 SQLite 模式，请使用 mysqldump 备份。")
            return
        db = self._locate_db_path()
        if not db or not db.exists():
            toast_warning(self, "未找到本地 SQLite 数据库文件")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest, _ = QFileDialog.getSaveFileName(
            self, "热备 SQLite 数据库", f"meetingmind_backup_{stamp}.db", "SQLite DB (*.db)"
        )
        if not dest:
            return
        if Path(dest).resolve() == db.resolve():
            toast_warning(self, "备份路径不能与当前数据库文件相同")
            return
        try:
            src_conn = sqlite3.connect(str(db), timeout=15.0)
            dst_conn = sqlite3.connect(dest)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            toast_success(self, "数据库热备成功", Path(dest).name)
        except Exception as exc:
            toast_error(self, "数据库备份失败", str(exc))

    def _reset_demo_data(self) -> None:
        if self.reset_guard is not None and not self.reset_guard():
            return
        if not confirm_dialog(
            self,
            "恢复默认示例数据",
            "此操作将清空当前工作区并重建默认的项目会议、课程培训与访谈示例数据。确定继续吗？",
            yes_text="确认重置",
        ):
            return
        self._workers.run(
            self._client.reset_demo_data,
            on_ok=lambda r: (
                toast_success(self, "示例数据已重置", str(r.get("message") or "")),
                self.refresh_data(),
                self.demo_reset_completed.emit(),
            ),
            on_err=lambda e: toast_error(self, "重置失败", format_error(e)),
        )

    def reapply_theme(self) -> None:
        if self._loaded_once:
            self._render_settings()

    def shutdown(self) -> None:
        from qfluentwidgets import InfoBar

        for bar in self.findChildren(InfoBar):
            try:
                bar.close()
                bar.deleteLater()
            except Exception:
                pass
        self._workers.wait_all(1200)

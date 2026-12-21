"""Windows 11 Fluent Design theme tokens, semantic tags, and Markdown/HTML rendering helpers."""

from __future__ import annotations

import html
import json
from datetime import datetime
from typing import Any

from markdown_it import MarkdownIt
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QFrame, QLabel, QWidget
from qfluentwidgets import Theme, isDarkTheme, setTheme, setThemeColor

# Signature anti-AI-purple accent: Deep Slate Teal (#0F766E)
ACCENT_HEX = "#0F766E"
ACCENT_LIGHT_HEX = "#14B8A6"

_MD = MarkdownIt("commonmark", {"breaks": True, "html": False}).enable("table").enable("strikethrough")

SCENE_LABELS: dict[str, str] = {
    "meeting": "项目会议",
    "classroom": "高校课堂",
    "interview": "客户访谈",
}

MEETING_STATUS_LABELS: dict[str, str] = {
    "scheduled": "待开始",
    "in_progress": "进行中",
    "completed": "已完成",
    "archived": "已归档",
}

MINUTES_STATUS_LABELS: dict[str, str] = {
    "draft": "草稿",
    "reviewed": "已审校",
    "published": "已发布",
}

ACTION_STATUS_LABELS: dict[str, str] = {
    "pending_confirm": "待确认",
    "confirmed": "已确认",
    "in_progress": "进行中",
    "completed": "已完成",
    "cancelled": "已取消",
}

PRIORITY_LABELS: dict[str, str] = {
    "urgent": "紧急",
    "high": "高",
    "medium": "中",
    "low": "低",
}

LANG_LABELS: dict[str, str] = {
    "zh": "中文 (ZH)",
    "en": "English (EN)",
    "ja": "日本語 (JA)",
    "bilingual": "中英双语",
}

RAG_SOURCE_LABELS: dict[str, str] = {
    "project_doc": "项目资料",
    "historical_minutes": "历史纪要",
    "glossary": "专业术语",
    "participant": "参会人信息",
    "template": "会议模板",
    "transcript": "会议转写",
    "reference": "参考资料",
}

AGENT_TASK_LABELS: dict[str, str] = {
    "minutes_pipeline": "纪要生成流水线",
    "stream_voice_qa": "流式语音问答",
    "voice_qa": "语音/文本会议问答",
    "sql_agent": "只读 SQL 数据分析",
    "translate": "双语同传与润色",
    "email_draft": "跟进邮件草稿",
    "organize_transcript": "转写口语整理",
    "terminology_check": "专业术语纠偏",
}

# Restrained Win11 editorial palette for charts (Graphite, Slate Teal, Warm Amber, Muted Slate)
CHART_PALETTE_LIGHT = ["#1F2937", "#0F766E", "#B45309", "#52525B", "#0369A1"]
CHART_PALETTE_DARK = ["#E4E4E7", "#2DD4BF", "#F59E0B", "#A1A1AA", "#38BDF8"]


def init_fluent_theme(dark: bool = False) -> None:
    """Apply MeetingMind's Windows 11 Slate-Teal Fluent theme."""
    setThemeColor(ACCENT_HEX)
    setTheme(Theme.DARK if dark else Theme.LIGHT)


def ui_font(size: int = 10, bold: bool = False, mono: bool = False) -> QFont:
    family = "Cascadia Code" if mono else "Microsoft YaHei UI"
    font = QFont(family, size)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def palette_tokens() -> dict[str, str]:
    """Return theme-aware surface/text/border colors matching Windows 11 Mica/Fluent design."""
    if isDarkTheme():
        return {
            "bg": "#202020",
            "surface": "#2B2B2B",
            "surface_alt": "#262626",
            "border": "#3A3A3A",
            "border_subtle": "#323232",
            "text": "#F3F3F3",
            "text_secondary": "#A1A1AA",
            "text_muted": "#71717A",
            "accent": "#2DD4BF",
            "accent_bg": "rgba(20, 184, 166, 0.16)",
            "accent_border": "rgba(45, 212, 191, 0.35)",
            "ok": "#34D399",
            "ok_bg": "rgba(16, 185, 129, 0.15)",
            "warn": "#FBBF24",
            "warn_bg": "rgba(245, 158, 11, 0.15)",
            "danger": "#FB7185",
            "danger_bg": "rgba(244, 63, 94, 0.16)",
            "code_bg": "#18181B",
        }
    return {
        "bg": "#F6F7F8",
        "surface": "#FFFFFF",
        "surface_alt": "#F9FAFB",
        "border": "#E4E4E7",
        "border_subtle": "#EFEFF1",
        "text": "#18181B",
        "text_secondary": "#52525B",
        "text_muted": "#71717A",
        "accent": "#0F766E",
        "accent_bg": "#F0FDFA",
        "accent_border": "#99F6E4",
        "ok": "#15803D",
        "ok_bg": "#F0FDF4",
        "warn": "#B45309",
        "warn_bg": "#FFFBEB",
        "danger": "#BE123C",
        "danger_bg": "#FFF1F2",
        "code_bg": "#F4F4F5",
    }


def apply_surface_qss(root: QWidget) -> None:
    """Apply subtle, non-intrusive polish QSS over qfluentwidgets (preserves native Fluent controls)."""
    t = palette_tokens()
    root.setStyleSheet(
        f"""
        QFrame#MetricLedger {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
        }}
        QFrame#LedgerDivider {{
            background-color: {t["border_subtle"]};
        }}
        QFrame#SectionPanel {{
            background-color: {t["surface"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
        }}
        QFrame#SubtleBanner {{
            background-color: {t["accent_bg"]};
            border: 1px solid {t["accent_border"]};
            border-radius: 8px;
        }}
        QFrame#WarnBanner {{
            background-color: {t["warn_bg"]};
            border: 1px solid {t["warn"]};
            border-radius: 8px;
        }}
        QLabel#KpiValue {{
            color: {t["text"]};
            font-size: 22px;
            font-weight: 600;
        }}
        QLabel#KpiTitle {{
            color: {t["text_secondary"]};
            font-size: 12px;
        }}
        QLabel#KpiSub {{
            color: {t["text_muted"]};
            font-size: 11px;
        }}
        QLabel#MutedHint {{
            color: {t["text_muted"]};
            font-size: 12px;
        }}
        QTextBrowser#MarkdownViewer {{
            background-color: {t["surface"]};
            color: {t["text"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 12px;
            selection-background-color: {t["accent"]};
        }}
        """
    )


def make_tag(text: str, tone: str = "neutral") -> QLabel:
    """Create a crisp rectangular Win11 status/category badge (zero bubbly candy pills)."""
    t = palette_tokens()
    styles = {
        "neutral": (t["code_bg"], t["text_secondary"], t["border"]),
        "accent": (t["accent_bg"], t["accent"], t["accent_border"]),
        "success": (t["ok_bg"], t["ok"], t["border"]),
        "warning": (t["warn_bg"], t["warn"], t["border"]),
        "danger": (t["danger_bg"], t["danger"], t["border"]),
    }
    bg, fg, bd = styles.get(tone, styles["neutral"])
    lbl = QLabel(text)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setStyleSheet(
        f"background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
        "border-radius: 4px; padding: 2px 7px; font-size: 11px; font-weight: 500;"
    )
    return lbl


def make_hline() -> QFrame:
    line = QFrame()
    line.setObjectName("LedgerDivider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def make_vline() -> QFrame:
    line = QFrame()
    line.setObjectName("LedgerDivider")
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFixedWidth(1)
    return line


def render_markdown_html(md_text: str) -> str:
    """Render Markdown safely to styled HTML suitable for QTextBrowser in Light/Dark mode."""
    t = palette_tokens()
    body = _MD.render(md_text or "")
    return f"""
    <html>
    <head>
      <style>
        body {{
          font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
          font-size: 13px;
          line-height: 1.65;
          color: {t["text"]};
          margin: 0;
        }}
        h1 {{ font-size: 18px; font-weight: 600; margin: 12px 0 8px 0; padding-bottom: 6px; border-bottom: 1px solid {t["border"]}; }}
        h2 {{ font-size: 15px; font-weight: 600; margin: 12px 0 6px 0; color: {t["text"]}; }}
        h3 {{ font-size: 13.5px; font-weight: 600; margin: 10px 0 4px 0; }}
        p {{ margin: 6px 0; }}
        ul, ol {{ margin: 6px 0 8px 18px; padding: 0; }}
        li {{ margin: 3px 0; }}
        blockquote {{
          margin: 8px 0;
          padding: 6px 10px;
          border-left: 3px solid {t["accent"]};
          background-color: {t["accent_bg"]};
          color: {t["text_secondary"]};
        }}
        code {{
          font-family: "Cascadia Code", "Consolas", monospace;
          font-size: 12px;
          background-color: {t["code_bg"]};
          color: {t["accent"]};
          padding: 1px 4px;
        }}
        pre {{
          font-family: "Cascadia Code", "Consolas", monospace;
          font-size: 12px;
          background-color: {t["code_bg"]};
          border: 1px solid {t["border"]};
          padding: 8px 10px;
        }}
        table {{ border-collapse: collapse; width: 100%; margin: 8px 0; }}
        th, td {{ border: 1px solid {t["border"]}; padding: 5px 8px; text-align: left; font-size: 12px; }}
        th {{ background-color: {t["surface_alt"]}; font-weight: 600; }}
        a {{ color: {t["accent"]}; }}
      </style>
    </head>
    <body>{body}</body>
    </html>
    """


def format_seconds(sec: float | int | None) -> str:
    if sec is None:
        return "00:00"
    total = max(0, int(round(float(sec))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_datetime(iso: str | None) -> str:
    if not iso:
        return "—"
    raw = str(iso).strip()
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return raw
    try:
        normalized = raw.replace(" ", "T")
        if normalized.endswith("Z"):
            dt = datetime.fromisoformat(normalized.replace("Z", "+00:00")).astimezone()
        elif "+" in normalized[10:] or "-" in normalized[10:]:
            dt = datetime.fromisoformat(normalized).astimezone()
        else:
            dt = datetime.fromisoformat(normalized + "+00:00").astimezone()
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return raw[:16]


def safe_json_list(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            val = json.loads(s)
            return val if isinstance(val, list) else []
        except Exception:
            return []
    return []


def format_diff_html(unified_diff: str) -> str:
    t = palette_tokens()
    if not unified_diff.strip():
        return f'<p style="color:{t["text_muted"]};">两个版本正文内容完全一致。</p>'
    rows: list[str] = []
    for line in unified_diff.splitlines():
        esc = html.escape(line)
        if line.startswith("+++") or line.startswith("---"):
            rows.append(f'<div style="color:{t["text_muted"]};font-weight:600;">{esc}</div>')
        elif line.startswith("@@"):
            rows.append(f'<div style="color:{t["accent"]};background:{t["accent_bg"]};padding:1px 4px;">{esc}</div>')
        elif line.startswith("+"):
            rows.append(f'<div style="color:{t["ok"]};background:{t["ok_bg"]};padding:1px 4px;">{esc}</div>')
        elif line.startswith("-"):
            rows.append(f'<div style="color:{t["danger"]};background:{t["danger_bg"]};padding:1px 4px;">{esc}</div>')
        else:
            rows.append(f'<div style="color:{t["text_secondary"]};padding:1px 4px;">{esc}</div>')
    return (
        '<div style="font-family:Cascadia Code,Consolas,monospace;font-size:12px;line-height:1.5;white-space:pre-wrap;">'
        + "".join(rows)
        + "</div>"
    )


def speaker_accent_color(name: str) -> QColor:
    palette = CHART_PALETTE_DARK if isDarkTheme() else CHART_PALETTE_LIGHT
    h = 0
    for ch in name or "发言人":
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return QColor(palette[h % len(palette)])

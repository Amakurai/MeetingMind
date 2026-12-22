"""Deterministic offline date parsing and extractive clause classification helpers."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from app.core.config import utc_now

# ---------------------------------------------------------------------------
# Heuristic Date Parsing
# ---------------------------------------------------------------------------
_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_EN_WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def parse_due_date(text: str, reference: datetime | None = None) -> Optional[str]:
    """Resolve a specified calendar day. Leave a vague week or an invalid date unset."""
    ref = (reference or utc_now()).date()
    explicit = re.search(
        r"(?<!\d)(?:(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?|(\d{1,2})月(\d{1,2})[日号])(?!\d)",
        text,
    )
    if explicit:
        year, month, day, month_only, day_only = explicit.groups()
        try:
            return ref.replace(
                year=int(year or ref.year), month=int(month or month_only), day=int(day or day_only)
            ).isoformat()
        except ValueError:
            return None

    weekday = re.search(
        r"(?<![上每下])([下本这]?)(?:周|个?星期|礼拜)([一二三四五六日天])|"
        r"\b(?:(next|this|last|every)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        text, re.I,
    )
    if weekday:
        prefix, zh_day, modifier, en_day = weekday.groups()
        modifier = (modifier or prefix or "").lower()
        if modifier in {"last", "every"}:
            return None
        target = _WEEKDAY_MAP[zh_day] if zh_day else _EN_WEEKDAY_MAP[en_day.lower()]
        delta = target - ref.weekday()
        if modifier in {"下", "next"} or (not modifier and delta < 0):
            delta += 7
        return (ref + timedelta(days=delta)).isoformat()

    if "后天" in text or re.search(r"\bday after tomorrow\b", text, re.I):
        return (ref + timedelta(days=2)).isoformat()
    if "明天" in text or "明日" in text or re.search(r"\btomorrow\b", text, re.I):
        return (ref + timedelta(days=1)).isoformat()
    if re.search(r"(?<![上下每])月底", text):
        next_month = (ref.replace(day=28) + timedelta(days=4)).replace(day=1)
        return (next_month - timedelta(days=1)).isoformat()
    if "今天" in text or "今日" in text or re.search(r"\btoday\b", text, re.I):
        return ref.isoformat()
    return None


# Shared transcript handling for the deterministic, extractive minutes fallback.
_SENTENCE_BOUNDARY = re.compile(
    r"(?<=[。！？!?])\s*|(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bDr\.)(?<=\.)\s+|[\r\n]+",
    re.I,
)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_BOUNDARY.split(text) if part.strip()]


def _segment_text(segment: dict[str, Any]) -> str:
    return (segment.get("cleaned_text") or "").strip() or (segment.get("text") or "").strip()


def _speaker_name(segment: dict[str, Any]) -> str:
    name = (segment.get("speaker_name") or "").strip()
    if re.fullmatch(
        r"未标注|未识别|未知(?:发言人)?|unknown|unlabeled|(?:发言人|说话人|speaker)[ _-]*[A-Z0-9]*", name, re.I,
    ):
        return ""
    return name


def _statement_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).rstrip("。.!！").casefold()


_DECISION = re.compile(
    r"决定|拍板|决议|已定稿|已批准|获得批准|达成共识|结论是|正式启动|统一采用|最终确定|确认将|"
    r"(?:一致|表决|全票|审议)通过|\b(?:decided|agreed|approved|finalized|voted to|reached (?:a )?consensus)\b|"
    r"\bdecision\s*:", re.I,
)
_TENTATIVE = re.compile(
    r"[?？]|是否|能否|要不要|尚未|并未|没有(?!异议|反对|意见|分歧|问题|阻)|还没|未曾|不确定|不批准|未批准|未决定|未达成|未定稿|"
    r"未通过|待定|待确认|待批准|再讨论|建议|考虑|如果|假如|可能|拟议|尚待|"
    r"(?:需要|准备|尚无|尚待|未作出|再|请|将|如何|等待)(?:做出|作出)?决定|"
    r"\b(?:if|whether|might|maybe|perhaps|considering|pending|undecided|(?:has|have|was|were)n['’]t)\b|"
    r"\b(?:not|never|no)\s+(?:yet\s+)?(?:decided|agreed|approved|finalized|reached|decision|consensus)\b",
    re.I,
)
_RISK = re.compile(
    r"风险|阻塞|延期|隐患|瓶颈|担心|串人|报错|中断|漏召回|召回率偏低|错误率高|泄露|痛点|卡点|超支|"
    r"\b(?:risks?|blockers?|blocked|delays?|delayed|concerns?|bottlenecks?|outages?|budget overrun)\b", re.I,
)
_NO_RISK = re.compile(
    r"[?？]|(?:没有|暂无|无|未发现|不存在|避免|已排除|无需|不必).{0,8}(?:风险|阻塞|延期|隐患|报错|担心)|"
    r"(?:风险|阻塞|隐患).{0,5}(?:解除|消除|解决|排除)|(?:讨论|梳理|评估|对齐).{0,30}风险点?[。.]?$|"
    r"\b(?:no|without|not)\b.{0,24}\b(?:risks?|blockers?|blocked|delays?|delayed|concerns?)\b|"
    r"\b(?:risks?|blockers?|concerns?)\b.{0,16}\b(?:resolved|removed|cleared|mitigated)\b", re.I,
)

_ACTION = re.compile(
    r"负责|跟进|提交|完成|补充|准备|发送|发给|整理|发布|验收|压测|优化|排查|修复|联调|交付|制定|推进|"
    r"安排|提供|更新|联系|确认|检查|审核|跟踪|转发|待办|行动项|"
    r"\b(?:action item|todo|follow up|submit|deliver|complete|prepare|send|share|review|fix|update|"
    r"schedule|contact|check|test|publish|release|draft|provide|confirm|investigate|finish)\b", re.I,
)
_COMMITMENT = re.compile(
    r"(?<![申邀])请(?!求)|麻烦|负责|需要|务必|必须|待办|行动项|我来|我会|我将|(?:明天|后天|周[一二三四五六日天])前|"
    r"\b(?:please|must|will|shall|needs? to|has to|is responsible for|assigned to|action item|todo)\b|"
    r"['’]ll\b|^(?:submit|send|deliver|prepare|follow up|review|schedule|complete|fix|update)\b", re.I,
)
_NOT_ACTION = re.compile(
    r"不(?:用|必|需|要|再|会|负责|提交|发布|执行)|无需|取消|暂不|请勿|已经|已(?:于|在|经|完成|发送|提交|发布|交付|修复)|"
    r"完成了|提交了|发送了|发过了|"
    r"\b(?:already|completed|submitted|delivered|cancelled|canceled|did not|do not|will not|not to|"
    r"no longer|no need|not required|not needed|won['’]t|don['’]t|didn['’]t)\b", re.I,
)


_STATUS_ZH = {"pending_confirm": "待确认", "confirmed": "已确认", "in_progress": "进行中",
              "completed": "已完成", "cancelled": "已取消"}
_PRIORITY_ZH = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}


def _is_decision(clause: str) -> bool:
    return bool(_DECISION.search(clause) and not _TENTATIVE.search(clause))


def _is_risk(clause: str) -> bool:
    return bool(_RISK.search(clause) and not _NO_RISK.search(clause))


def _is_action(clause: str) -> bool:
    return bool(
        _ACTION.search(clause) and _COMMITMENT.search(clause)
        and not _TENTATIVE.search(clause) and not _NOT_ACTION.search(clause)
    )


def _participant_index(participants: list[dict[str, Any]]) -> dict[str, tuple[str, int | None] | None]:
    # A shared alias cannot identify a unique person.
    index: dict[str, tuple[str, int | None] | None] = {}
    for person in participants:
        name = (person.get("name") or "").strip()
        if name:
            value = (name, person.get("id"))
            for alias in [name, *re.split(r"[,，/|;；]", person.get("aliases") or "")]:
                key = alias.strip().casefold()
                if key:
                    index[key] = value if index.get(key, value) == value else None
    return index


def _action_owner(
    clause: str, speaker: str, roster: dict[str, tuple[str, int | None] | None]
) -> tuple[str, int | None]:
    unknown = ("待分配", None)
    if re.search(r"我(?:会|将|来|负责)|\bi(?: will|['’]ll| am responsible for)\b", clause, re.I):
        if not speaker:
            return unknown
        return roster.get(speaker.casefold(), (speaker, None)) or unknown

    # Require an assignment context. A name elsewhere may be the recipient, e.g.
    # "Please send the report to Kim", rather than the person doing the work.
    for alias in sorted(roster, key=len, reverse=True):
        name = re.escape(alias)
        if re.search(
            rf"(?:请|麻烦|由)\s*{name}(?![a-z])|"
            rf"(?:^|[，,：:])\s*{name}\s*(?:[,，]\s*)?(?:请|负责|将|明天|后天|[本下]?周|"
            rf"\b(?:please|will|must|needs to|is responsible for)\b)|"
            rf"\bassigned to\s+{name}\b", clause, re.I,
        ):
            return roster[alias] or unknown

    # Audio uploads often have no roster. Preserve explicit role-based addressees
    # and named responsibility statements without inventing a database identity.
    match = re.search(
        r"(?:请|麻烦|由)\s*([\u4e00-\u9fff](?:经理|主任|老师|博士|总监|同学|主管|组长|总))|"
        r"由\s*([\u4e00-\u9fff]{2,4})\s*负责|"
        r"^(?!(?:Today|Tomorrow|Next|Now|Also|Finally|Then|First)\b)([A-Z][a-z]+(?: [A-Z][a-z]+)?),\s*please\b",
        clause,
    )
    if match:
        return next(value for value in match.groups() if value), None
    return unknown



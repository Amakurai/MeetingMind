"""MeetingMind Minutes Agent orchestrator implementing all 9 tools, read-only SQL sandbox, and version control."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import difflib
from functools import lru_cache
import html
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any, Optional

import anyio
import httpx
from markdown_it import MarkdownIt
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.config import desktop_time, get_runtime_settings, utc_now
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Participant,
    TranscriptSegment,
)
from app.services.asr_service import bundled_model, canonical_mode
from app.services.llm_service import (
    _is_action, _is_decision, _is_risk, format_timestamp, get_llm_config, llm_service,
)
from app.services.minutes_content import apply_text_revision, summary_span
from app.services.rag_service import (
    get_meeting_rag_context as rag_get_meeting_context,
    invalidate_rag_cache,
    search_knowledge_with_meta,
)

logger = logging.getLogger("meetingmind.agent")



# Modular sub-components re-exported on the agent_service facade.
from app.services.agent.minutes_versions import (
    archive_minutes_to_knowledge,
    diff_minutes_versions,
    list_minutes_versions,
    rollback_minutes_version,
    update_minutes_with_version,
)
from app.services.agent.report_export import (
    _markdown_cell,
    _parse_json_list_safe,
    _render_minutes_markdown,
    export_minutes_report,
    prefers_saved_markdown,
)
from app.services.agent.sql_sandbox import (
    ALLOWED_TABLES,
    DANGEROUS_QUESTION_PATTERNS,
    FORBIDDEN_SQL_KEYWORDS,
    FORBIDDEN_TABLE_NAMES,
    FORBIDDEN_TABLE_PREFIXES,
    SQL_EXAMPLES,
    SqlSafetyError,
    _check_dangerous_question,
    _execute_readonly_sql,
    _resolve_sqlite_file_path,
    _strip_sql_string_literals,
    get_sql_examples,
    validate_readonly_sql,
)
from app.services.agent.tool_registry import (
    AGENT_TOOL_SCHEMAS,
    TOOL_LABELS,
    WORKSPACE_EXTRA_TOOL_SCHEMAS,
    get_agent_tool_schemas,
    test_llm_connection,
)


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------
@lru_cache(maxsize=2048)
def _compile_alias_pattern(alias: str) -> re.Pattern[str]:
    """Compile case-insensitive alias regex with ASCII word boundaries (LRU-cached)."""
    is_ascii = bool(re.fullmatch(r"[A-Za-z0-9\s._-]+", alias))
    if is_ascii:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", re.IGNORECASE)
    return re.compile(re.escape(alias), re.IGNORECASE)


def _require_meeting(db: Session, meeting_id: int) -> Meeting:
    meeting = (
        db.query(Meeting)
        .options(
            joinedload(Meeting.organization),
            joinedload(Meeting.room),
            joinedload(Meeting.template),
            joinedload(Meeting.host),
            joinedload(Meeting.minutes),
            selectinload(Meeting.participant_links).joinedload(MeetingParticipant.participant),
            selectinload(Meeting.transcripts),
            selectinload(Meeting.action_items),
        )
        .filter(Meeting.id == meeting_id)
        .first()
    )
    if not meeting:
        raise LookupError(f"会议 #{meeting_id} 不存在")
    return meeting


_load_meeting_for_agent = _require_meeting


class MeetingWriteConflict(RuntimeError):
    """The user or another pipeline changed the source while a write was pending."""


def _begin_meeting_write(db: Session, meeting: Meeting, expected_version: int | None = None) -> None:
    # Wait for external services before taking the SQLite write lock. The timestamp
    # catches edits during inference, expected_version catches an older open editor.
    with db.no_autoflush:
        changed = (
            db.query(Meeting)
            .filter(Meeting.id == meeting.id, Meeting.updated_at == meeting.updated_at)
            .update({Meeting.updated_at: utc_now()}, synchronize_session="fetch")
        )
        if changed != 1:
            db.rollback()
            raise MeetingWriteConflict("会议内容已更新，请刷新后再试。本次操作没有覆盖最新内容。")
        if expected_version is not None:
            version = db.query(MinutesDocument.current_version).filter(
                MinutesDocument.meeting_id == meeting.id
            ).scalar() or 0
            if version != expected_version:
                db.rollback()
                raise MeetingWriteConflict(
                    f"纪要已更新到 v{version}。请先复制保留草稿，再刷新并合并最新内容。"
                )


def _record_agent_run(
    db: Session,
    meeting_id: int | None,
    task_type: str,
    status: str,
    input_summary: str,
    output_summary: str,
    tool_traces: list[dict[str, Any]],
) -> AgentRunLog:
    log = AgentRunLog(
        meeting_id=meeting_id,
        task_type=task_type,
        status=status,
        input_summary=input_summary[:1000],
        output_summary=output_summary[:1000],
        tool_traces_json=json.dumps(tool_traces, ensure_ascii=False),
        created_at=utc_now(),
    )
    db.add(log)
    db.commit()
    return log


def _make_trace(
    step: int,
    tool: str,
    summary: str,
    duration_ms: int,
    status: str = "completed",
    detail: Any = None,
) -> dict[str, Any]:
    return {
        "step": step,
        "tool": tool,
        "label": TOOL_LABELS.get(tool, tool),
        "status": status,
        "duration_ms": max(1, int(duration_ms)),
        "summary": summary,
        "detail": detail if detail is not None else summary,
    }


def _clean_spoken_text(raw_text: str) -> str:
    """Remove spoken filler words, collapse stutters, and normalize punctuation."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    # Remove leading Chinese filler phrases ("嗯，", "啊，", "那个，", "就是说，", "呃，")
    text = re.sub(
        r"^(?:(?:嗯+|啊+|呃+|额+|那个|就是说|然后呢|对吧|其实吧)[，,、\s]*)+",
        "",
        text,
    )
    # Remove mid-sentence comma-bounded filler words
    text = re.sub(
        r"([，,；;。！？\s])(?:嗯+|啊+|呃+|额+|就是说|然后呢|那个)(?=[，,；;。！？\s])",
        r"\1",
        text,
    )
    # Remove English fillers when comma/space bounded
    text = re.sub(r"(?i)(?:^|(?<=[\s,]))(?:uh+|um+|you know|sort of)(?=[\s,]|$)", "", text)

    # Collapse repeated punctuation & whitespace
    text = re.sub(r"[，,]{2,}", "，", text)
    text = re.sub(r"[。\.]{2,}", "。", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"^[，,、；;]+", "", text).strip()

    # Ensure terminal punctuation
    if text and text[-1] not in "。！？.!?":
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
        if has_cjk and re.search(r"(吗|呢|么|是否|什么|怎么|为什么)$", text):
            text += "？"
        elif has_cjk:
            text += "。"
        else:
            text += "."
    return text


def _segment_to_dict(seg: TranscriptSegment) -> dict[str, Any]:
    return {
        "id": seg.id,
        "meeting_id": seg.meeting_id,
        "seq_no": seg.seq_no,
        "speaker_name": seg.speaker_name,
        "participant_id": seg.participant_id,
        "start_time": seg.start_time,
        "end_time": seg.end_time,
        "text": seg.text,
        "cleaned_text": seg.cleaned_text,
        "translated_text": seg.translated_text,
        "language": seg.language,
        "confidence": seg.confidence,
        "source": seg.source,
    }


def _meeting_participants_as_dicts(meeting: Meeting) -> list[dict[str, Any]]:
    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    if meeting.host:
        seen.add(meeting.host.id)
        result.append(
            {
                "id": meeting.host.id,
                "name": meeting.host.name,
                "email": meeting.host.email,
                "aliases": meeting.host.aliases,
                "role_title": meeting.host.role_title,
            }
        )
    for link in meeting.participant_links:
        p = link.participant
        if p and p.id not in seen:
            seen.add(p.id)
            result.append(
                {
                    "id": p.id,
                    "name": p.name,
                    "email": p.email,
                    "aliases": p.aliases,
                    "role_title": p.role_title,
                }
            )
    return result


_UNKNOWN_SPEAKERS = {"", "未标注", "待分配", "未指定", "发言人", "unknown", "unassigned", "tbd"}



# ---------------------------------------------------------------------------
# Tool 1: Organize Transcript
# ---------------------------------------------------------------------------
def _organize_transcript_core(
    db: Session, meeting: Meeting, merge_adjacent: bool = True
) -> tuple[list[TranscriptSegment], int, int]:
    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc(), TranscriptSegment.id.asc())
        .all()
    )
    if not segments:
        return [], 0, 0

    merged_count = 0
    kept: list[TranscriptSegment] = []

    if merge_adjacent:
        for seg in segments:
            if kept:
                prev = kept[-1]
                gap = float(seg.start_time) - float(prev.end_time)
                prev_raw = (prev.cleaned_text or prev.text or "").strip()
                speaker = (prev.speaker_name or "").strip()
                same_speaker = (
                    speaker.casefold() not in _UNKNOWN_SPEAKERS
                    and speaker == (seg.speaker_name or "").strip()
                    and prev.participant_id == seg.participant_id
                )
                can_merge = (
                    not (prev.cleaned_text or seg.cleaned_text or prev.translated_text or seg.translated_text)
                    and prev.source == seg.source and prev.language == seg.language
                )
                # Merge short fragmented utterances from the same speaker within 2.5s
                is_fragment = (
                    len(prev_raw) < 28
                    and (not prev_raw or prev_raw[-1] not in "。！？.!?")
                    and len(prev_raw) + len(seg.text or "") <= 260
                )
                if same_speaker and can_merge and 0 <= gap <= 2.5 and is_fragment:
                    prev.text = f"{prev.text.rstrip()} {seg.text.lstrip()}".strip()
                    prev.cleaned_text = None
                    prev.end_time = max(float(prev.end_time), float(seg.end_time))
                    db.delete(seg)
                    merged_count += 1
                    continue
            kept.append(seg)
    else:
        kept = list(segments)

    updated_count = 0
    llm_cfg = get_llm_config(db)
    pre_cleaned: list[tuple[TranscriptSegment, str, str]] = []
    for idx, seg in enumerate(kept, 1):
        if seg.seq_no != idx:
            seg.seq_no = idx
        base = (seg.cleaned_text or seg.text or "").strip()
        cleaned = _clean_spoken_text(base)
        pre_cleaned.append((seg, base, cleaned))

    if llm_cfg.is_configured and pre_cleaned:
        meeting_lang = (meeting.language or "zh").strip()
        if len(pre_cleaned) > 1:
            batch_items = [
                (idx, seg_obj.speaker_name, rule_cleaned)
                for idx, (seg_obj, _base_txt, rule_cleaned) in enumerate(pre_cleaned)
            ]
            batch_map = llm_service.organize_utterances_batch(
                batch_items,
                language=meeting_lang,
                llm_config=llm_cfg,
            )
            polished_texts = [
                batch_map.get(idx) or rule_cleaned
                for idx, (_seg_obj, _base_txt, rule_cleaned) in enumerate(pre_cleaned)
            ]
        else:
            seg_obj, _base_txt, rule_cleaned = pre_cleaned[0]
            if len(rule_cleaned) < 4:
                polished_texts = [rule_cleaned]
            else:
                llm_cleaned = llm_service.organize_utterance(
                    db=None,
                    speaker_name=seg_obj.speaker_name,
                    raw_text=rule_cleaned,
                    language=seg_obj.language or meeting_lang,
                    llm_config=llm_cfg,
                )
                polished_texts = [llm_cleaned or rule_cleaned]
    else:
        polished_texts = [cleaned for _, _, cleaned in pre_cleaned]

    for (seg, base, _rule_cleaned), cleaned in zip(pre_cleaned, polished_texts, strict=True):
        if cleaned != (seg.cleaned_text or ""):
            if cleaned != base:
                seg.translated_text = None
            seg.cleaned_text = cleaned
            updated_count += 1

    return kept, updated_count, merged_count


def organize_transcript(
    db: Session, meeting_id: int, merge_adjacent: bool = True
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    segments, updated_count, merged_count = _organize_transcript_core(
        db, meeting, merge_adjacent=merge_adjacent
    )
    if db.dirty or merged_count:
        _begin_meeting_write(db, meeting)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    summary = (
        f"已完成 {len(segments)} 条转写片段整理（优化标点与去口水词 {updated_count} 条"
        + (f"，合并相邻同说话人碎句 {merged_count} 条" if merged_count else "")
        + "）"
    )
    traces = [_make_trace(1, "organize_transcript", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="organize_transcript",
        status="completed",
        input_summary=f"会议 #{meeting_id} 转写整理",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "segments": segments,
        "updated_count": updated_count,
        "merged_count": merged_count,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 2: Meeting SQL Agent (Strict Read-Only SELECT Sandbox)
# ---------------------------------------------------------------------------

def meeting_sql_agent(
    db: Session, question: str, meeting_id: int | None = None
) -> dict[str, Any]:
    t0 = time.perf_counter()
    llm_cfg = get_llm_config(db)
    repaired = False
    try:
        _check_dangerous_question(question)
        raw_sql, explanation = llm_service.generate_sql_from_question(
            db=db, question=question, meeting_id=meeting_id
        )
        safe_sql = validate_readonly_sql(raw_sql)
    except SqlSafetyError as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        traces = [_make_trace(1, "meeting_sql_agent", str(exc), elapsed_ms, status="blocked")]
        _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="meeting_sql_agent",
            status="blocked",
            input_summary=question,
            output_summary=str(exc),
            tool_traces=traces,
        )
        raise

    try:
        columns, rows_dicts = _execute_readonly_sql(db, safe_sql, max_rows=100)
    except Exception as exec_exc:
        if llm_cfg.is_configured:
            fixed = llm_service.repair_sql_from_error(
                db=db,
                question=question,
                failed_sql=safe_sql,
                error_msg=str(exec_exc),
                meeting_id=meeting_id,
                llm_config=llm_cfg,
            )
            if fixed:
                safe_sql = validate_readonly_sql(fixed[0])
                explanation = fixed[1]
                columns, rows_dicts = _execute_readonly_sql(db, safe_sql, max_rows=100)
                repaired = True
            else:
                raise
        else:
            raise

    row_count = len(rows_dicts)
    if row_count == 0:
        summary = f"{explanation}：查询执行成功，当前没有匹配的记录（0 行）。"
    elif row_count == 1 and len(columns) <= 4:
        kv = "，".join(f"{c}={rows_dicts[0].get(c)}" for c in columns)
        summary = f"{explanation}：共返回 1 条结果（{kv}）。"
    else:
        preview = "；".join(
            ", ".join(f"{c}={r.get(c)}" for c in columns[:3]) for r in rows_dicts[:3]
        )
        summary = f"{explanation}：共返回 {row_count} 行数据（示例：{preview}）。"

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    traces = [
        _make_trace(
            1,
            "meeting_sql_agent",
            f"只读 SQL 执行完成，返回 {row_count} 行",
            elapsed_ms,
            detail={"sql": safe_sql, "row_count": row_count},
        )
    ]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="meeting_sql_agent",
        status="completed",
        input_summary=question,
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "question": question,
        "sql": safe_sql,
        "columns": columns,
        "rows": rows_dicts,
        "row_count": row_count,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 3: Correct Terminology
# ---------------------------------------------------------------------------
def _correct_terminology_core(
    db: Session, meeting: Meeting
) -> tuple[list[TranscriptSegment], list[dict[str, Any]], int]:
    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc())
        .all()
    )
    if not segments:
        return [], [], 0

    # Load all glossary terms (prioritizing meeting's organization, plus global)
    terms_query = db.query(GlossaryTerm)
    if meeting.organization_id is not None:
        org_terms = (
            terms_query.filter(
                (GlossaryTerm.organization_id == meeting.organization_id)
                | (GlossaryTerm.organization_id.is_(None))
            ).all()
        )
        # Also include cross-org glossary terms as secondary fallback so all domain terms work
        other_terms = (
            db.query(GlossaryTerm)
            .filter(
                GlossaryTerm.organization_id.isnot(None),
                GlossaryTerm.organization_id != meeting.organization_id,
            )
            .all()
        )
        terms = org_terms + other_terms
    else:
        terms = terms_query.all()

    # Build (pattern_text, source_term, target_term) rules once per request. Canonical
    # source terms are included as case-normalization rules, so each segment no longer
    # re-queries the glossary and rebuilds regex candidates.
    replacements_table: list[tuple[str, str, str]] = []
    for t in terms:
        src = (t.source_term or "").strip()
        tgt = (t.target_term or "").strip()
        if not src:
            continue
        aliases = [a.strip() for a in re.split(r"[,，/|;；]", t.aliases or "") if a.strip()]
        for alias in aliases:
            if alias.lower() == src.lower():
                continue
            replacements_table.append((alias, src, tgt))
        replacements_table.append((src, src, tgt))

    replacements_table.sort(key=lambda x: len(x[0]), reverse=True)
    replacement_rules = [
        (_compile_alias_pattern(alias), alias, source_term, target_term)
        for alias, source_term, target_term in replacements_table
    ]

    diffs: list[dict[str, Any]] = []
    updated_segments = 0

    for seg in segments:
        working = (seg.cleaned_text or seg.text or "").strip()
        if not working:
            continue
        original = working

        seg_changed = False

        for pattern, alias, source_term, target_term in replacement_rules:
            if pattern.search(working):
                new_text = pattern.sub(source_term, working)
                if new_text != working:
                    diffs.append(
                        {
                            "segment_id": seg.id,
                            "seq_no": seg.seq_no,
                            "speaker_name": seg.speaker_name,
                            "matched_alias": alias,
                            "source_term": source_term,
                            "target_term": target_term,
                            "term": source_term,
                            "before": alias,
                            "after": source_term,
                            "original": working,
                            "corrected": new_text,
                        }
                    )
                    working = new_text
                    seg_changed = True

        if seg_changed and working != original:
            seg.cleaned_text = working
            seg.translated_text = None
            updated_segments += 1

    # Secondary contextual LLM pass using TERMINOLOGY_CORRECTION_PROMPT when external LLM is configured
    llm_cfg = get_llm_config(db)
    if llm_cfg.is_configured and terms:
        glossary_dicts = [
            {
                "source_term": (t.source_term or "").strip(),
                "target_term": (t.target_term or "").strip(),
                "aliases": (t.aliases or "").strip(),
            }
            for t in terms
            if (t.source_term or "").strip()
        ]
        target_by_source = {g["source_term"].lower(): g["target_term"] for g in glossary_dicts}
        meeting_lang = (meeting.language or "zh").strip()
        work_segs = [
            (seg, (seg.cleaned_text or seg.text or "").strip())
            for seg in segments
            if (seg.cleaned_text or seg.text or "").strip()
        ]

        if len(work_segs) > 1:
            batch_map = llm_service.correct_terminology_batch(
                [(idx, txt) for idx, (_seg, txt) in enumerate(work_segs)],
                glossary_terms=glossary_dicts,
                language=meeting_lang,
                llm_config=llm_cfg,
            )
            llm_results = [batch_map.get(idx) for idx in range(len(work_segs))]
        elif work_segs:
            seg_obj, txt = work_segs[0]
            llm_results = [
                llm_service.correct_terminology_with_llm(
                    db=None,
                    text=txt,
                    glossary_terms=glossary_dicts,
                    language=seg_obj.language or meeting_lang,
                    llm_config=llm_cfg,
                )
            ]
        else:
            llm_results = []

        touched_ids = {d["segment_id"] for d in diffs}
        for (seg, before_txt), llm_res in zip(work_segs, llm_results, strict=True):
            if not llm_res:
                continue
            corrected_txt = str(llm_res.get("corrected_text") or "").strip()
            reps = llm_res.get("replacements") or []
            if not corrected_txt or corrected_txt == before_txt:
                continue
            seg.cleaned_text = corrected_txt
            seg.translated_text = None
            if seg.id not in touched_ids:
                updated_segments += 1
                touched_ids.add(seg.id)
            if reps:
                for rep in reps:
                    term_name = rep.get("term") or rep.get("corrected") or ""
                    diffs.append(
                        {
                            "segment_id": seg.id,
                            "seq_no": seg.seq_no,
                            "speaker_name": seg.speaker_name,
                            "matched_alias": rep.get("original") or "",
                            "source_term": term_name,
                            "target_term": target_by_source.get(term_name.lower(), ""),
                            "term": term_name,
                            "before": rep.get("original") or "",
                            "after": rep.get("corrected") or term_name,
                            "original": before_txt,
                            "corrected": corrected_txt,
                        }
                    )
            else:
                diffs.append(
                    {
                        "segment_id": seg.id,
                        "seq_no": seg.seq_no,
                        "speaker_name": seg.speaker_name,
                        "matched_alias": before_txt[:40],
                        "source_term": "LLM 上下文术语纠偏",
                        "target_term": "",
                        "term": "LLM 上下文术语纠偏",
                        "before": before_txt[:40],
                        "after": corrected_txt[:40],
                        "original": before_txt,
                        "corrected": corrected_txt,
                    }
                )

    return segments, diffs, updated_segments


def correct_terminology(db: Session, meeting_id: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    segments, diffs, updated_segments = _correct_terminology_core(db, meeting)
    if updated_segments:
        _begin_meeting_write(db, meeting)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    if diffs:
        terms_preview = "、".join(dict.fromkeys(d["source_term"] for d in diffs[:5]))
        summary = f"术语纠偏完成：在 {updated_segments} 条转写中共修正 {len(diffs)} 处专业名词（{terms_preview}）"
    else:
        summary = f"已核查 {len(segments)} 条转写，未发现待纠正的术语误识别别名"

    traces = [_make_trace(1, "correct_terminology", summary, elapsed_ms, detail={"corrected_count": len(diffs)})]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="correct_terminology",
        status="completed",
        input_summary=f"会议 #{meeting_id} 术语表纠偏",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "corrections": diffs,
        "diffs": diffs,
        "corrected_count": len(diffs),
        "updated_segments": updated_segments,
        "segments": segments,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 4: Retrieve Knowledge (via rag_service)
# ---------------------------------------------------------------------------
def retrieve_knowledge(
    db: Session,
    meeting_id: int,
    query_text: str | None = None,
    top_k: int = 10,
    log_run: bool = False,
    exclude_self_minutes: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    if not query_text:
        seg_texts = [
            (s.cleaned_text or s.text or "") for s in sorted(meeting.transcripts, key=lambda x: x.seq_no)[:6]
        ]
        query_text = f"{meeting.title} {' '.join(seg_texts)}"[:500]

    try:
        raw_ctx = rag_get_meeting_context(
            db, meeting_id, query_text, top_k=top_k, exclude_self_minutes=exclude_self_minutes
        ) or {}
    except Exception as exc:
        logger.warning("rag_service.get_meeting_rag_context failed (%s); degrading to empty context.", exc)
        raw_ctx = {"query": query_text, "context_text": "", "citations": [], "hits": [], "total": 0}

    # Normalize hits & citations cleanly across potential rag_service dict layouts
    citations: list[dict[str, Any]] = []
    if isinstance(raw_ctx.get("citations"), list) and raw_ctx["citations"]:
        citations = raw_ctx["citations"]
    elif isinstance(raw_ctx.get("hits"), list) and raw_ctx["hits"]:
        citations = raw_ctx["hits"]
    elif isinstance(raw_ctx.get("results"), list) and raw_ctx["results"]:
        citations = raw_ctx["results"]
    else:
        for cat_key in ("project_docs", "historical_minutes", "glossary", "participants", "templates"):
            val = raw_ctx.get(cat_key)
            if isinstance(val, list):
                citations.extend(val)

    context_text = str(raw_ctx.get("context_text") or raw_ctx.get("formatted_context") or "").strip()
    if not context_text and citations:
        context_text = "\n".join(
            f"- [{c.get('source_type', 'knowledge')}] {c.get('title', '')}: {str(c.get('snippet', ''))[:200]}"
            for c in citations[:top_k]
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    summary = f"混合 RAG 检索命中 {len(citations)} 条相关会议知识上下文"
    result = {
        "meeting_id": meeting_id,
        "query": query_text,
        "context_text": context_text,
        "citations": citations[:top_k],
        "total_hits": len(citations),
        "duration_ms": elapsed_ms,
        "summary": summary,
    }
    if log_run:
        traces = [_make_trace(1, "retrieve_knowledge", summary, elapsed_ms)]
        _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="retrieve_knowledge",
            status="completed",
            input_summary=query_text[:300],
            output_summary=summary,
            tool_traces=traces,
        )
    return result


# ---------------------------------------------------------------------------
# Tool 6: Extract Action Items
# ---------------------------------------------------------------------------
def _propose_action_items(db: Session, meeting: Meeting, language: str | None = None) -> list[dict[str, Any]]:
    segments = [
        _segment_to_dict(s)
        for s in sorted(meeting.transcripts, key=lambda x: (x.seq_no, x.start_time))
    ]
    participants = _meeting_participants_as_dicts(meeting)
    # Include org participants for broader assignee name matching
    if meeting.organization_id:
        known_ids = {p["id"] for p in participants}
        for p in db.query(Participant).filter(Participant.organization_id == meeting.organization_id).all():
            if p.id not in known_ids:
                participants.append(
                    {"id": p.id, "name": p.name, "email": p.email, "aliases": p.aliases, "role_title": p.role_title}
                )

    return llm_service.extract_action_items(
        db=db,
        meeting_title=meeting.title,
        segments=segments,
        participants=participants,
        meeting_date=desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()),
        language=language or meeting.language or "zh",
    )


def _action_key(title: str, assignee_id: int | None, owner: str, due_date: str | None) -> tuple:
    # Only disregard spacing and sentence-ending punctuation. Preserve version
    # numbers, quantities and names such as "Project A" versus "Project B".
    normalized = " ".join(title.casefold().split()).rstrip("，,。.！!？?")
    owner_name = (owner or "").strip().casefold()
    if owner_name in _UNKNOWN_SPEAKERS:
        owner_name = ""
    return normalized, assignee_id or owner_name, (due_date or "").strip()


def _store_action_items(
    db: Session,
    meeting: Meeting,
    extracted: list[dict[str, Any]],
    minutes_id: int | None = None,
) -> tuple[list[ActionItem], int, int]:
    existing = db.query(ActionItem).filter(ActionItem.meeting_id == meeting.id).all()
    seen = {_action_key(a.title, a.assignee_id, a.assignee_name, a.due_date) for a in existing}

    created: list[ActionItem] = []
    skipped = 0
    resolved_minutes_id = minutes_id or (meeting.minutes.id if meeting.minutes else None)

    for item in extracted:
        title = str(item.get("title") or "").strip()[:300]
        if not title:
            continue
        owner = str(item.get("assignee_name") or "待分配").strip()[:120]
        due_date = str(item.get("due_date") or "").strip()[:64] or None
        key = _action_key(title, item.get("assignee_id"), owner, due_date)
        if key in seen:
            skipped += 1
            continue
        ai = ActionItem(
            meeting_id=meeting.id,
            minutes_id=resolved_minutes_id,
            title=title,
            description=str(item.get("description") or title),
            assignee_name=owner,
            assignee_id=item.get("assignee_id"),
            due_date=due_date,
            priority=item.get("priority") if item.get("priority") in {"low", "medium", "high", "urgent"} else "medium",
            status="pending_confirm",
            source_timestamp=item.get("source_timestamp"),
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(ai)
        created.append(ai)
        seen.add(key)

    db.flush()
    all_items = (
        db.query(ActionItem)
        .filter(ActionItem.meeting_id == meeting.id)
        .order_by(ActionItem.created_at.desc(), ActionItem.id.desc())
        .all()
    )
    return all_items, len(created), skipped


def extract_action_items(db: Session, meeting_id: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    proposed = _propose_action_items(db, meeting)
    _begin_meeting_write(db, meeting)
    all_items, newly_created, skipped = _store_action_items(db, meeting, proposed)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    summary = f"待办抽取完成：新增 {newly_created} 条待确认待办（去重跳过 {skipped} 条，当前共 {len(all_items)} 条）"
    traces = [_make_trace(1, "extract_action_items", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="extract_action_items",
        status="completed",
        input_summary=f"会议 #{meeting_id} 行动项抽取",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "action_items": all_items,
        "count": len(all_items),
        "newly_created_count": newly_created,
        "skipped_duplicates": skipped,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


def _verify_minutes_grounding(
    segments: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    risks: list[dict[str, Any]],
    action_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Cross-check extracted timestamps and claims against actual transcript bounds to prevent hallucinations."""
    max_ts = max((float(s.get("end_time") or s.get("start_time") or 0.0) for s in segments), default=0.0)
    adjusted_timestamps = 0
    for item in action_items:
        ts = item.get("source_timestamp")
        if ts is not None:
            try:
                val = float(ts)
                if val < 0 or (max_ts > 0 and val > max_ts + 15.0):
                    item["source_timestamp"] = None
                    adjusted_timestamps += 1
            except (TypeError, ValueError):
                item["source_timestamp"] = None
                adjusted_timestamps += 1

    corpus_lower = " ".join((s.get("cleaned_text") or s.get("text") or "") for s in segments).lower()
    grounded_decisions = sum(
        1
        for d in decisions
        if any(
            tok in corpus_lower
            for tok in re.findall(r"[\u4e00-\u9fff]{2,4}|[a-z0-9]{3,}", str(d.get("decision") or "").lower())[:6]
        )
    )
    grounded_risks = sum(
        1
        for r in risks
        if any(
            tok in corpus_lower
            for tok in re.findall(r"[\u4e00-\u9fff]{2,4}|[a-z0-9]{3,}", str(r.get("risk") or "").lower())[:6]
        )
    )
    return {
        "decisions_total": len(decisions),
        "decisions_grounded": grounded_decisions,
        "risks_total": len(risks),
        "risks_grounded": grounded_risks,
        "actions_total": len(action_items),
        "adjusted_invalid_timestamps": adjusted_timestamps,
    }


# ---------------------------------------------------------------------------
# Tool 5: Full Minutes Generation Agent Pipeline
# ---------------------------------------------------------------------------
def generate_minutes(
    db: Session,
    meeting_id: int,
    template_id: int | None = None,
    language: str | None = None,
    custom_instructions: str | None = None,
    extract_actions: bool = True,
    change_note: str | None = None,
    expected_version: int | None = None,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
    skip_organize: bool = False,
    skip_terminology: bool = False,
) -> dict[str, Any]:
    try:
        with db.no_autoflush:
            return _generate_minutes(
                db, meeting_id, template_id, language, custom_instructions,
                extract_actions, change_note, expected_version, on_step=on_step,
                skip_organize=skip_organize, skip_terminology=skip_terminology,
            )
    except Exception:
        db.rollback()
        raise


def _generate_minutes(
    db: Session,
    meeting_id: int,
    template_id: int | None,
    language: str | None,
    custom_instructions: str | None,
    extract_actions: bool,
    change_note: str | None,
    expected_version: int | None,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
    skip_organize: bool = False,
    skip_terminology: bool = False,
) -> dict[str, Any]:
    def _emit_step(idx: int, trace: dict[str, Any]) -> None:
        if on_step is not None:
            try:
                on_step(idx, trace)
            except Exception:
                pass

    meeting = _require_meeting(db, meeting_id)
    lang = (language or meeting.language or "zh").strip().lower()
    traces: list[dict[str, Any]] = []

    # Resolve template
    template: Optional[MeetingTemplate] = None
    if template_id is not None:
        template = db.get(MeetingTemplate, template_id)
    if template is None and meeting.template:
        template = meeting.template
    if template is None:
        template = (
            db.query(MeetingTemplate)
            .filter(MeetingTemplate.scene_type == meeting.scene_type)
            .order_by(MeetingTemplate.is_default.desc(), MeetingTemplate.id.asc())
            .first()
        )

    # Step 1: Organize Transcript
    _emit_step(0, _make_trace(1, "organize_transcript", "正在执行转写口语整理与顺滑...", 1, status="running"))
    t1 = time.perf_counter()
    if skip_organize:
        segments = (
            db.query(TranscriptSegment)
            .filter(TranscriptSegment.meeting_id == meeting.id)
            .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc(), TranscriptSegment.id.asc())
            .all()
        )
        if not any((s.cleaned_text or s.text or "").strip() for s in segments):
            raise ValueError("尚无文字稿，请先识别录音、导入文字稿或添加发言，再生成纪要。")
        tr1 = _make_trace(
            1,
            "organize_transcript",
            f"复用当前会话已完成的转写整理结果（{len(segments)} 条）",
            int((time.perf_counter() - t1) * 1000),
            detail={"reused": True, "segment_count": len(segments)},
        )
    else:
        # Full generation must leave speaker boundaries, source text and timecodes intact.
        segments, updated_cnt, _ = _organize_transcript_core(db, meeting, merge_adjacent=False)
        if not any((s.cleaned_text or s.text or "").strip() for s in segments):
            raise ValueError("尚无文字稿，请先识别录音、导入文字稿或添加发言，再生成纪要。")
        tr1 = _make_trace(
            1,
            "organize_transcript",
            f"清理口语填充词并修复标点（{len(segments)} 条，优化 {updated_cnt} 条）",
            int((time.perf_counter() - t1) * 1000),
        )
    traces.append(tr1)
    _emit_step(0, tr1)

    # Step 2: Terminology Correction
    _emit_step(1, _make_trace(2, "correct_terminology", "正在对照术语表执行专业名词纠偏...", 1, status="running"))
    t2 = time.perf_counter()
    if skip_terminology:
        term_diffs: list[dict[str, Any]] = []
        tr2 = _make_trace(
            2,
            "correct_terminology",
            "复用当前会话已完成的专业术语纠偏结果",
            int((time.perf_counter() - t2) * 1000),
            detail={"corrected_count": 0, "reused": True, "changes": []},
        )
    else:
        segments, term_diffs, term_seg_cnt = _correct_terminology_core(db, meeting)
        tr2 = _make_trace(
            2,
            "correct_terminology",
            f"命中并修正 {len(term_diffs)} 处专业术语别名（涉及 {term_seg_cnt} 条转写）"
            if term_diffs
            else "未发现与术语表匹配的待纠正别名",
            int((time.perf_counter() - t2) * 1000),
            detail={
                "corrected_count": len(term_diffs),
                "changes": [
                    {key: diff.get(key) for key in ("seq_no", "before", "after")} for diff in term_diffs[:12]
                ],
            },
        )
    traces.append(tr2)
    _emit_step(1, tr2)

    # Step 3: Hybrid RAG Knowledge Retrieval
    _emit_step(2, _make_trace(3, "retrieve_knowledge", "正在检索五大知识源构建 RAG 上下文...", 1, status="running"))
    t3 = time.perf_counter()
    seg_dicts = [_segment_to_dict(s) for s in segments]
    # Sample evenly across the whole meeting (beginning, middle, end) so late-meeting topics trigger RAG too
    if len(seg_dicts) <= 12:
        sampled_segs = seg_dicts
    else:
        step = max(1, len(seg_dicts) // 12)
        sampled_segs = seg_dicts[::step][:12]
        if seg_dicts[-1] not in sampled_segs:
            sampled_segs.append(seg_dicts[-1])
    rag_query = f"{meeting.title} " + " ".join((s["cleaned_text"] or s["text"])[:80] for s in sampled_segs)
    rag_res = retrieve_knowledge(
        db, meeting_id, query_text=rag_query, top_k=8, log_run=False, exclude_self_minutes=True
    )
    tr3 = _make_trace(
        3,
        "retrieve_knowledge",
        f"在知识库中找到 {rag_res['total_hits']} 条参考资料",
        int((time.perf_counter() - t3) * 1000),
        # Keep the actual retrieval snapshot with this run. Repeating the search
        # after archiving a document could return different results.
        detail={
            "hits": rag_res["total_hits"],
            "citations": [
                {"source_type": hit.get("source_type"), "title": hit.get("title"),
                 "snippet": str(hit.get("snippet") or "")[:170]}
                for hit in rag_res["citations"][:8]
            ],
        },
    )
    traces.append(tr3)
    _emit_step(2, tr3)

    # Step 4: Generate Structured Minutes (Summary / Sections / Decisions / Risks / Markdown)
    _emit_step(3, _make_trace(4, "generate_minutes", "正在生成执行摘要、章节议题、决议与风险点...", 1, status="running"))
    t4 = time.perf_counter()
    participants_dicts = _meeting_participants_as_dicts(meeting)
    participant_names = [p["name"] for p in participants_dicts]

    template_sections: list[dict[str, Any]] = []
    if template and template.sections_schema:
        try:
            parsed_tpl = json.loads(template.sections_schema)
            if isinstance(parsed_tpl, list):
                template_sections = parsed_tpl
        except Exception:
            pass

    tpl_instructions = "；".join(
        x for x in [template.prompt_instructions if template else "", custom_instructions or ""] if x
    )
    enriched_rag_context = (
        f"【模板与定制写作要求】{tpl_instructions}\n\n{rag_res['context_text']}".strip()
        if tpl_instructions
        else rag_res["context_text"]
    )

    llm_cfg = get_llm_config(db)
    if llm_cfg.is_configured:
        # Parallelize independent LLM extraction subtasks safely using pre-resolved immutable LLMConfig
        with ThreadPoolExecutor(max_workers=3) as pool:
            fut_sections = pool.submit(
                llm_service.generate_sections,
                None,
                meeting.title,
                meeting.scene_type,
                seg_dicts,
                template_sections,
                enriched_rag_context,
                lang,
                llm_cfg,
            )
            fut_decisions = pool.submit(
                llm_service.extract_decisions,
                None,
                meeting.title,
                seg_dicts,
                enriched_rag_context,
                lang,
                llm_cfg,
            )
            fut_risks = pool.submit(
                llm_service.extract_risks,
                None,
                meeting.title,
                seg_dicts,
                enriched_rag_context,
                lang,
                llm_cfg,
            )
            sections = fut_sections.result()
            decisions = fut_decisions.result()
            risks = fut_risks.result()
    else:
        sections = llm_service.generate_sections(
            db=None,
            meeting_title=meeting.title,
            scene_type=meeting.scene_type,
            segments=seg_dicts,
            template_sections=template_sections,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )
        decisions = llm_service.extract_decisions(
            db=None,
            meeting_title=meeting.title,
            segments=seg_dicts,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )
        risks = llm_service.extract_risks(
            db=None,
            meeting_title=meeting.title,
            segments=seg_dicts,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )

    summary = llm_service.generate_summary(
        db=None,
        meeting_title=meeting.title,
        scene_type=meeting.scene_type,
        segments=seg_dicts,
        participants=participant_names,
        template_instructions=tpl_instructions,
        rag_context=rag_res["context_text"],
        decisions=decisions,
        risks=risks,
        language=lang,
        llm_config=llm_cfg,
    )

    minutes_title = f"{meeting.title} - 会议纪要" if not lang.startswith("en") else f"{meeting.title} - Minutes"
    sections_json = json.dumps(sections, ensure_ascii=False)
    decisions_json = json.dumps(decisions, ensure_ascii=False)
    risks_json = json.dumps(risks, ensure_ascii=False)

    # Step 5: finish all inference first. Save transcript cleanup, actions, document,
    # snapshot and run log together, including when this is the first version.
    _emit_step(
        3,
        _make_trace(
            4,
            "generate_minutes",
            f"已生成摘要、{len(sections)} 章节、{len(decisions)} 决议与 {len(risks)} 风险",
            int((time.perf_counter() - t4) * 1000),
        ),
    )
    if extract_actions:
        _emit_step(4, _make_trace(5, "extract_action_items", "正在抽取行动待办事项与责任人...", 1, status="running"))
    t5 = time.perf_counter()
    proposed = _propose_action_items(db, meeting, lang) if extract_actions else []
    grounding = _verify_minutes_grounding(seg_dicts, decisions, risks, proposed)
    _begin_meeting_write(db, meeting, expected_version)
    if template_id is not None and template and template.id == template_id:
        meeting.template_id = template.id
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if doc is None:
        next_version = 1
        doc = MinutesDocument(
            meeting_id=meeting_id,
            title=minutes_title,
            current_version=1,
            summary=summary,
            sections_json=sections_json,
            decisions_json=decisions_json,
            risks_json=risks_json,
            markdown_content="",
            status="draft",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(doc)
        db.flush()
    else:
        max_ver = (
            db.query(MinutesVersion.version_number)
            .filter(MinutesVersion.minutes_id == doc.id)
            .order_by(MinutesVersion.version_number.desc())
            .first()
        )
        next_version = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
        doc.title = minutes_title
        doc.status = "draft"
        doc.translated_markdown = None
        doc.current_version = next_version
        doc.summary = summary
        doc.sections_json = sections_json
        doc.decisions_json = decisions_json
        doc.risks_json = risks_json
        doc.updated_at = utc_now()

    action_items_orm: list[ActionItem] = []
    newly_created_actions = 0
    if extract_actions:
        action_items_orm, newly_created_actions, skipped_actions = _store_action_items(
            db, meeting, proposed, minutes_id=doc.id
        )
        act_trace = _make_trace(
            5,
            "extract_action_items",
            f"抽取行动项：新增 {newly_created_actions} 条待确认（去重 {skipped_actions} 条，共 {len(action_items_orm)} 条）",
            int((time.perf_counter() - t5) * 1000),
        )
    else:
        action_items_orm = db.query(ActionItem).filter(ActionItem.meeting_id == meeting_id).all()
        act_trace = None

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in action_items_orm
    ]
    markdown_content = _render_minutes_markdown(
        title=minutes_title,
        summary=summary,
        sections=sections,
        decisions=decisions,
        risks=risks,
        action_items=action_dicts,
        language=lang,
    )
    doc.markdown_content = markdown_content
    doc.updated_at = utc_now()

    # Create immutable MinutesVersion snapshot
    template_note = f"（模板：{template.name}）" if template else ""
    note = change_note or (
        f"AI 纪要 Agent 首次自动生成{template_note}"
        if next_version == 1
        else f"AI 纪要 Agent 重新编排生成 v{next_version}"
    )
    version_snapshot = MinutesVersion(
        minutes_id=doc.id,
        meeting_id=meeting_id,
        version_number=next_version,
        title=doc.title,
        summary=doc.summary,
        sections_json=doc.sections_json,
        decisions_json=doc.decisions_json,
        risks_json=doc.risks_json,
        markdown_content=doc.markdown_content,
        change_note=note,
        created_by="agent",
        created_at=utc_now(),
    )
    db.add(version_snapshot)

    grounding_note = (
        f"，事实核验 {grounding['decisions_grounded']}/{grounding['decisions_total']}"
        + (f"（修正越界时间戳 {grounding['adjusted_invalid_timestamps']} 处）" if grounding["adjusted_invalid_timestamps"] else "")
    )
    tr4 = _make_trace(
        4,
        "generate_minutes",
        f"生成摘要、{len(sections)} 章节、{len(decisions)} 决议与 {len(risks)} 风险，写入版本 v{next_version}{grounding_note}",
        int((time.perf_counter() - t4) * 1000),
        detail={"version": next_version, "llm_configured": llm_cfg.is_configured, "grounding": grounding},
    )
    traces.append(tr4)
    if act_trace:
        traces.append(act_trace)
        _emit_step(4, act_trace)
    else:
        _emit_step(4, _make_trace(5, "extract_action_items", "已跳过待办抽取", 1, status="completed"))

    out_summary = (
        f"全流程纪要 Agent 完成：生成纪要 v{next_version}（{len(sections)} 章节/{len(decisions)} 决议/{len(risks)} 风险），"
        f"修正 {len(term_diffs)} 处术语，新增 {newly_created_actions} 条待办"
    )
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="generate_minutes",
        status="completed",
        input_summary=f"会议 #{meeting_id}（{len(segments)} 条转写，模板：{template.name if template else '默认'}）",
        output_summary=out_summary,
        tool_traces=traces,
    )
    invalidate_rag_cache()

    return {
        "minutes": doc,
        "action_items": action_items_orm,
        "tool_traces": traces,
        "run_log": run_log,
        "rag_citations": rag_res["citations"],
        "terminology_diffs": term_diffs,
    }


# ---------------------------------------------------------------------------
# Tool 7: Translate & Polish (Transcripts + Minutes)
# ---------------------------------------------------------------------------
def translate_and_polish(
    db: Session,
    meeting_id: int,
    target_language: str | None = None,
    source_language: str | None = None,
    include_minutes: bool = True,
    include_transcripts: bool = True,
    polish: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    src_lang = (source_language or meeting.language or "zh").strip()
    tgt_lang = (target_language or meeting.target_language or ("en" if src_lang.startswith("zh") else "zh")).strip()

    if src_lang.lower() == tgt_lang.lower():
        raise ValueError("请选择不同的源语言和目标语言。")

    glossary_rows = db.query(GlossaryTerm).all()
    glossary_dicts = [
        {
            "source_term": g.source_term,
            "target_term": g.target_term,
            "aliases": g.aliases,
        }
        for g in glossary_rows
    ]

    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting_id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc())
        .all()
    )

    llm_cfg = get_llm_config(db)
    def _translate_one(text: str) -> str:
        return llm_service.translate_text(
            db=None, content=text, source_language=src_lang, target_language=tgt_lang,
            glossary_terms=glossary_dicts, polish=polish, llm_config=llm_cfg,
        )

    work = [(seg, (seg.cleaned_text or seg.text or "").strip()) for seg in segments] if include_transcripts else []
    work = [(seg, value) for seg, value in work if value]
    texts = list(dict.fromkeys(value for _, value in work))
    if llm_cfg.is_configured and len(texts) > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = dict(zip(texts, pool.map(_translate_one, texts), strict=True))
    else:
        outputs = {value: _translate_one(value) for value in texts}

    doc = meeting.minutes
    translated_markdown = None
    if include_minutes and doc and doc.markdown_content:
        translated_markdown = _translate_one(doc.markdown_content)

    def is_reference(value: str) -> bool:
        return any(tag in value for tag in ("[词表参考]", "[未配置此语种翻译", "[请核对原文]", "[Check original]"))

    # An unavailable model must never replace previously reviewed translations
    # with a glossary-only result, even after a partial cloud failure.
    if any(seg.translated_text and is_reference(outputs[value]) for seg, value in work) or (
        doc and doc.translated_markdown and translated_markdown and is_reference(translated_markdown)
    ):
        raise ValueError("部分译文未能完整生成，已保留原有译文。请检查语言和模型配置。")
    if any("[未配置此语种翻译" in result for result in [*outputs.values(), translated_markdown or ""]):
        raise ValueError("本地翻译支持中英互译，其他语种请先配置支持该语种的模型。")

    for seg, value in work:
        seg.translated_text = outputs[value]
    translated_count = len(work)
    if translated_markdown and doc:
        doc.translated_markdown = translated_markdown
        doc.updated_at = utc_now()
    if translated_count or translated_markdown:
        meeting.target_language = tgt_lang
    _begin_meeting_write(db, meeting)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    needs_review = any(is_reference(result) for result in [*outputs.values(), translated_markdown or ""])
    summary = (
        f"已处理 {translated_count} 条转写片段（{src_lang} → {tgt_lang}）"
        + ("和纪要正文" if translated_markdown else "")
        + ("。部分内容仅供词表参考或保留原文，请核对。" if needs_review else "")
    )
    traces = [_make_trace(1, "translate_and_polish", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="translate_and_polish",
        status="completed",
        input_summary=f"会议 #{meeting_id} 翻译（{src_lang} -> {tgt_lang}）",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "source_language": src_lang,
        "target_language": tgt_lang,
        "segments": segments,
        "translated_count": translated_count,
        "translated_markdown": translated_markdown,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 8: Streaming Voice Meeting Q&A (SSE AsyncGenerator)
# ---------------------------------------------------------------------------
def _should_trigger_sql(question: str) -> bool:
    ql = question.lower()
    if any(k in ql for k in ("待办", "代办", "任务", "行动项")) and any(
        k in ql for k in ("未完成", "有哪些", "查询", "列一下", "哪些人")
    ):
        return True
    sql_cues = (
        "统计",
        "数量",
        "多少",
        "几个",
        "几场",
        "分布",
        "占比",
        "排行",
        "列出",
        "列表",
        "清单",
        "所有会议",
        "全部会议",
        "会议室",
        "组织",
        "优先级",
        "各状态",
        "未确认",
        "待确认",
        "逾期",
        "平均",
        "总计",
        "一共",
        "sql",
        "count",
        "how many",
        "statistics",
        "group by",
        "overdue",
    )
    return any(cue in ql for cue in sql_cues)


def _search_meeting_transcripts(
    segments: list[TranscriptSegment | dict[str, Any]], question: str, top_k: int = 5
) -> list[dict[str, Any]]:
    q_tokens = set(re.findall(r"[A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2}|[\u4e00-\u9fff]", (question or "").lower()))
    ql = question.casefold()
    checks = [check for keywords, check in (
        (("待办", "代办", "任务", "行动项", "负责", "截止", "action item"), _is_action),
        (("决议", "决定", "拍板", "decision"), _is_decision),
        (("风险", "阻塞", "risk", "blocker"), _is_risk),
    ) if any(k in ql for k in keywords)]
    overview = any(k in ql for k in ("概述", "摘要", "总结", "summary"))
    scored: list[tuple[float, int, str, float, str]] = []
    for seg in segments:
        if isinstance(seg, dict):
            sp = str(seg.get("speaker_name") or "发言人")
            seq_no = int(seg.get("seq_no") or 0)
            start_t = float(seg.get("start_time") or 0.0)
            cleaned = str(seg.get("cleaned_text") or "")
            raw = str(seg.get("text") or "")
        else:
            sp = seg.speaker_name
            seq_no = seg.seq_no
            start_t = seg.start_time
            cleaned = seg.cleaned_text or ""
            raw = seg.text or ""
        blob = f"{sp} {cleaned} {raw}".lower()
        overlap = sum(1 for tk in q_tokens if tk in blob)
        score = overlap / max(1, min(len(q_tokens), 12)) if q_tokens else 0.2
        if checks:
            if any(check(cleaned or raw) for check in checks):
                score += 0.7
            elif overlap < 2:
                continue
        scored.append((score, seq_no, sp, start_t, (cleaned or raw).strip()))

    scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    results: list[dict[str, Any]] = []
    for sc, seq_no, sp, start_t, snippet in scored[:top_k]:
        if sc > 0 or (overview and not checks and len(results) < 2):
            results.append(
                {
                    "source_type": "transcript",
                    "title": f"{sp} 的发言 (#{seq_no})",
                    "speaker": sp,
                    "timestamp": format_timestamp(start_t),
                    "start_time": start_t,
                    "snippet": snippet,
                    "score": round(min(1.0, max(0.25, sc)), 3),
                }
            )
    return results


def _minutes_highlights(db: Session, doc: MinutesDocument) -> tuple[str, list, list]:
    """Read revised text once, without embedding a second copy of the task table in the email."""
    if not prefers_saved_markdown(db, doc):
        return doc.summary, _parse_json_list_safe(doc.decisions_json), _parse_json_list_safe(doc.risks_json)
    body = doc.markdown_content or ""
    tokens = MarkdownIt("js-default").parse(body)
    lines = body.splitlines()
    sections = {}
    current = None
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level or token.tag not in ("h1", "h2") or not token.map:
            continue
        if current:
            sections[current[0]] = lines[current[1]:token.map[0]]
        current = (tokens[i + 1].content.strip().casefold(), token.map[1])
    if current:
        sections[current[0]] = lines[current[1]:]

    def bullets(names):
        rows = next((sections[name] for name in names if name in sections), [])
        return [re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", row) for row in rows if row.strip()]

    decisions = bullets(("关键决议事项", "关键决议", "核心决议", "decisions", "key decisions"))
    risks = bullets(("风险点与阻塞项", "风险与阻塞", "风险与待跟进问题", "risks and blockers", "risks"))
    summary = doc.summary if summary_span(body) else ""
    if not (summary or decisions or risks):
        summary = body.strip() or doc.summary
    return summary, decisions, risks


def _load_qa_meeting_snapshot(db: Session, meeting_id: int) -> dict[str, Any]:
    """Load meeting data & runtime LLM config synchronously in a worker thread for non-blocking SSE QA."""
    meeting = _require_meeting(db, meeting_id)
    segments = [
        _segment_to_dict(s)
        for s in sorted(meeting.transcripts, key=lambda x: (x.seq_no, x.start_time))
    ]
    minutes_data: Optional[dict[str, Any]] = None
    minutes_context_text = ""
    if meeting.minutes:
        doc = meeting.minutes
        summary, decs, rsks = _minutes_highlights(db, doc)
        minutes_data = {"title": doc.title, "summary": summary, "decisions": decs, "risks": rsks}
        minutes_context_text = (doc.markdown_content or doc.summary or "")[:2200]

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in meeting.action_items
    ]
    return {
        "title": meeting.title,
        "segments": segments,
        "minutes_data": minutes_data,
        "minutes_context_text": minutes_context_text,
        "action_dicts": action_dicts,
        "llm_config": get_llm_config(db),
    }


async def stream_voice_qa(
    db: Session,
    meeting_id: int,
    question: str,
    history: list[dict[str, str]] | None = None,
    include_sql: bool = True,
    include_rag: bool = True,
) -> AsyncGenerator[dict[str, Any], None]:
    """AsyncGenerator yielding structured SSE event dicts without blocking the asyncio event loop."""
    snapshot = await anyio.to_thread.run_sync(_load_qa_meeting_snapshot, db, meeting_id)
    meeting_title: str = snapshot["title"]
    traces: list[dict[str, Any]] = []
    step_no = 1

    # 1. Autonomous LLM Function-Calling Planning (when configured) or Deterministic Intent Routing
    transcript_hits: list[dict[str, Any]] = []
    rag_hits: list[dict[str, Any]] = []
    rag_context_text = ""
    sql_result_payload: Optional[dict[str, Any]] = None
    sql_context_text = ""

    qa_tool_names = {"search_meeting_transcripts"}
    if include_rag:
        qa_tool_names.add("retrieve_knowledge")
    if include_sql:
        qa_tool_names.add("meeting_sql_agent")
    qa_tools = [t for t in AGENT_TOOL_SCHEMAS if t["function"]["name"] in qa_tool_names]

    used_llm_tool_calling = False
    direct_planner_answer = ""
    if snapshot["llm_config"].is_configured and qa_tools:
        t_plan = time.perf_counter()
        plan_messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"你是 MeetingMind 智能会议问答 Agent（当前会议：{meeting_title}，ID={meeting_id}）。"
                    "请根据用户问题自主决定调用哪些只读工具收集证据："
                    "询问会议发言细节调用 search_meeting_transcripts；"
                    "涉及术语、项目背景、历史纪要或参会人背景调用 retrieve_knowledge；"
                    "涉及跨会议统计、数量分布、排行榜、待办筛选清单或会议室/组织查询调用 meeting_sql_agent。"
                ),
            }
        ]
        for turn in (history or [])[-4:]:
            role = turn.get("role")
            content = str(turn.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                plan_messages.append({"role": role, "content": content[:500]})
        plan_messages.append({"role": "user", "content": question})

        executed_keys: set[tuple[str, str]] = set()
        seen_transcript_keys: set[tuple[Any, str]] = set()
        seen_rag_keys: set[tuple[str, str]] = set()
        rag_context_parts: list[str] = []
        sql_context_parts: list[str] = []
        for round_idx in range(2):
            plan = await anyio.to_thread.run_sync(
                lambda msgs=list(plan_messages): llm_service.chat_with_tools(
                    messages=msgs,
                    tools=qa_tools,
                    db=None,
                    llm_config=snapshot["llm_config"],
                )
            )
            if plan is None:
                break
            used_llm_tool_calling = True
            tool_calls = plan.get("tool_calls") or []
            if round_idx == 0:
                planned_names = [tc["name"] for tc in tool_calls]
                route_desc = (
                    f"[LLM Function-Calling] 自主调度工具：{' + '.join(planned_names)}"
                    if planned_names
                    else "[LLM Function-Calling] 直接基于当前上下文作答"
                )
                tr_route = _make_trace(
                    step_no,
                    "intent_router",
                    route_desc,
                    int((time.perf_counter() - t_plan) * 1000),
                    detail={"mode": "function_calling", "tools": planned_names},
                )
                traces.append(tr_route)
                step_no += 1
                yield {"event": "trace", "data": tr_route}

            if not tool_calls:
                direct_planner_answer = str(plan.get("content") or "").strip()
                break

            plan_messages.append(plan["raw_message"])
            any_new_exec = False
            for tc in tool_calls:
                fn_name = tc["name"]
                fn_args = tc.get("arguments") or {}
                call_key = (fn_name, json.dumps(fn_args, ensure_ascii=False, sort_keys=True))
                if call_key in executed_keys:
                    plan_messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": "该查询已在上一轮执行。"}
                    )
                    continue
                executed_keys.add(call_key)
                any_new_exec = True

                if fn_name == "search_meeting_transcripts":
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("query") or question)
                    k_arg = max(1, min(10, int(fn_args.get("top_k") or 5)))
                    hits = await anyio.to_thread.run_sync(
                        _search_meeting_transcripts, snapshot["segments"], q_arg, k_arg
                    )
                    for h in hits:
                        hkey = (h.get("timestamp"), str(h.get("snippet") or "")[:60])
                        if hkey not in seen_transcript_keys:
                            seen_transcript_keys.add(hkey)
                            transcript_hits.append(h)
                    tr_t = _make_trace(
                        step_no,
                        "transcript_search",
                        f"[Tool-Call] 检索转写命中 {len(hits)} 条带时间戳片段（query={q_arg[:30]}）",
                        int((time.perf_counter() - t_tool) * 1000),
                    )
                    traces.append(tr_t)
                    step_no += 1
                    yield {"event": "trace", "data": tr_t}
                    tool_out = "\n".join(f"[{h['timestamp']}] {h['speaker']}: {h['snippet']}" for h in hits) or "无匹配转写"
                    plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": tool_out[:1800]})

                elif fn_name == "retrieve_knowledge" and include_rag:
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("query") or question)
                    k_arg = max(1, min(12, int(fn_args.get("top_k") or 6)))
                    rag_res = await anyio.to_thread.run_sync(
                        lambda qv=q_arg, kv=k_arg: retrieve_knowledge(
                            db, meeting_id, query_text=qv, top_k=kv, log_run=False
                        )
                    )
                    for cit in rag_res["citations"]:
                        rkey = (str(cit.get("source_type") or ""), str(cit.get("title") or ""))
                        if rkey not in seen_rag_keys:
                            seen_rag_keys.add(rkey)
                            rag_hits.append(cit)
                    if rag_res["context_text"]:
                        rag_context_parts.append(rag_res["context_text"])
                    rag_context_text = "\n\n".join(rag_context_parts)
                    tr_r = _make_trace(
                        step_no,
                        "retrieve_knowledge",
                        f"[Tool-Call] 检索知识库命中 {len(rag_res['citations'])} 条资料（query={q_arg[:30]}）",
                        int((time.perf_counter() - t_tool) * 1000),
                    )
                    traces.append(tr_r)
                    step_no += 1
                    yield {"event": "trace", "data": tr_r}
                    plan_messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": (rag_res["context_text"] or "无匹配资料")[:1800]}
                    )

                elif fn_name == "meeting_sql_agent" and include_sql:
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("question") or question)
                    try:
                        sql_res = await anyio.to_thread.run_sync(
                            lambda qv=q_arg: meeting_sql_agent(db, question=qv, meeting_id=meeting_id)
                        )
                        sql_result_payload = {
                            "sql": sql_res["sql"],
                            "columns": sql_res["columns"],
                            "rows": sql_res["rows"],
                            "row_count": sql_res["row_count"],
                            "summary": sql_res["summary"],
                        }
                        part_text = (
                            f"SQL: {sql_res['sql']}\nSummary: {sql_res['summary']}\n"
                            f"Rows: {json.dumps(sql_res['rows'][:10], ensure_ascii=False)}"
                        )
                        sql_context_parts.append(part_text)
                        sql_context_text = "\n\n".join(sql_context_parts)
                        tr_s = _make_trace(
                            step_no,
                            "meeting_sql_agent",
                            f"[Tool-Call] 执行只读 SELECT 返回 {sql_res['row_count']} 行",
                            int((time.perf_counter() - t_tool) * 1000),
                        )
                        traces.append(tr_s)
                        step_no += 1
                        yield {"event": "trace", "data": tr_s}
                        yield {"event": "sql_result", "data": sql_result_payload}
                        plan_messages.append(
                            {"role": "tool", "tool_call_id": tc["id"], "content": part_text[:1800]}
                        )
                    except SqlSafetyError as sec_err:
                        tr_s = _make_trace(
                            step_no,
                            "meeting_sql_agent",
                            str(sec_err),
                            int((time.perf_counter() - t_tool) * 1000),
                            status="blocked",
                        )
                        traces.append(tr_s)
                        step_no += 1
                        yield {"event": "trace", "data": tr_s}
                        sql_context_parts.append(str(sec_err))
                        sql_context_text = "\n\n".join(sql_context_parts)
                        plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": str(sec_err)})
                    except Exception as exc:
                        logger.warning("SQL Tool-Call inside QA failed: %s", exc)
                        plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": f"SQL 查询失败：{exc}"})
                else:
                    # Always return a tool message so strict OpenAI-compatible multi-round APIs never break
                    plan_messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": f"工具 `{fn_name}` 当前未启用或不受支持。"}
                    )
            if not any_new_exec:
                break

    if not used_llm_tool_calling:
        t0 = time.perf_counter()
        use_sql = include_sql and _should_trigger_sql(question)
        route_desc = (
            "触发：转写检索"
            + (" + 混合 RAG 知识检索" if include_rag else "")
            + (" + 只读 SQL Agent" if use_sql else "")
        )
        tr_route = _make_trace(step_no, "intent_router", route_desc, int((time.perf_counter() - t0) * 1000))
        traces.append(tr_route)
        step_no += 1
        yield {"event": "trace", "data": tr_route}

        # 2. Meeting Transcript Search
        t1 = time.perf_counter()
        transcript_hits = await anyio.to_thread.run_sync(
            _search_meeting_transcripts, snapshot["segments"], question, 5
        )
        tr_trans = _make_trace(
            step_no,
            "transcript_search",
            f"匹配到 {len(transcript_hits)} 条带时间戳发言片段",
            int((time.perf_counter() - t1) * 1000),
        )
        traces.append(tr_trans)
        step_no += 1
        yield {"event": "trace", "data": tr_trans}

        # 3. Hybrid RAG Knowledge Retrieval (offloaded off event loop)
        if include_rag:
            t2 = time.perf_counter()
            rag_res = await anyio.to_thread.run_sync(
                lambda: retrieve_knowledge(db, meeting_id, query_text=question, top_k=6, log_run=False)
            )
            rag_hits = rag_res["citations"]
            rag_context_text = rag_res["context_text"]
            tr_rag = _make_trace(
                step_no,
                "retrieve_knowledge",
                f"检索知识库命中 {len(rag_hits)} 条参考资料",
                int((time.perf_counter() - t2) * 1000),
            )
            traces.append(tr_rag)
            step_no += 1
            yield {"event": "trace", "data": tr_rag}

        # 4. Optional Read-Only SQL Agent (offloaded off event loop)
        if use_sql:
            t3 = time.perf_counter()
            try:
                sql_res = await anyio.to_thread.run_sync(
                    lambda: meeting_sql_agent(db, question=question, meeting_id=meeting_id)
                )
                sql_result_payload = {
                    "sql": sql_res["sql"],
                    "columns": sql_res["columns"],
                    "rows": sql_res["rows"],
                    "row_count": sql_res["row_count"],
                    "summary": sql_res["summary"],
                }
                sql_context_text = f"SQL: {sql_res['sql']}\nSummary: {sql_res['summary']}\nRows: {json.dumps(sql_res['rows'][:10], ensure_ascii=False)}"
                tr_sql = _make_trace(
                    step_no,
                    "meeting_sql_agent",
                    f"执行只读 SELECT 返回 {sql_res['row_count']} 行",
                    int((time.perf_counter() - t3) * 1000),
                )
                traces.append(tr_sql)
                step_no += 1
                yield {"event": "trace", "data": tr_sql}
                yield {"event": "sql_result", "data": sql_result_payload}
            except SqlSafetyError as sec_err:
                tr_sql = _make_trace(
                    step_no,
                    "meeting_sql_agent",
                    str(sec_err),
                    int((time.perf_counter() - t3) * 1000),
                    status="blocked",
                )
                traces.append(tr_sql)
                step_no += 1
                yield {"event": "trace", "data": tr_sql}
                sql_context_text = str(sec_err)
            except Exception as exc:
                logger.warning("SQL Agent inside QA failed: %s", exc)

    # 5. Emit Combined Citations
    combined_citations: list[dict[str, Any]] = list(transcript_hits[:4])
    for r in rag_hits[:4]:
        combined_citations.append(
            {
                "source_type": r.get("source_type", "project_doc"),
                "title": r.get("title", "参考资料"),
                "snippet": str(r.get("snippet") or "")[:220],
                "score": r.get("score"),
            }
        )
    if combined_citations:
        yield {"event": "citations", "data": {"citations": combined_citations}}

    # 6. Prepare Context & Stream Tokens
    transcript_context_text = "\n".join(
        f"[{h['timestamp']}] {h['speaker']}: {h['snippet']}" for h in transcript_hits
    )
    messages = llm_service.build_qa_messages(
        meeting_title=meeting_title,
        question=question,
        transcript_context=transcript_context_text,
        minutes_context=snapshot["minutes_context_text"],
        rag_context=rag_context_text,
        sql_context=sql_context_text,
        history=history,
    )
    fallback_answer = await anyio.to_thread.run_sync(
        lambda: llm_service.compose_offline_qa_answer(
            meeting_title=meeting_title,
            question=question,
            transcript_hits=transcript_hits,
            minutes_data=snapshot["minutes_data"],
            rag_hits=rag_hits,
            sql_result=sql_result_payload,
            action_items=snapshot["action_dicts"],
        )
    )

    t4 = time.perf_counter()
    answer_chunks: list[str] = []
    if direct_planner_answer and not transcript_hits and not rag_hits and sql_result_payload is None:
        for pos in range(0, len(direct_planner_answer), 24):
            piece = direct_planner_answer[pos : pos + 24]
            answer_chunks.append(piece)
            yield {"event": "token", "data": {"token": piece}}
    else:
        async for chunk in llm_service.stream_chat(
            messages=messages,
            db=None,
            fallback_text=fallback_answer,
            chunk_size=18,
            delay_sec=0.004,
            llm_config=snapshot["llm_config"],
        ):
            answer_chunks.append(chunk)
            yield {"event": "token", "data": {"token": chunk}}

    full_answer = "".join(answer_chunks)
    traces.append(
        _make_trace(
            step_no,
            "stream_voice_qa",
            f"流式生成回答完成（共 {len(full_answer)} 字）",
            int((time.perf_counter() - t4) * 1000),
        )
    )
    run_log = await anyio.to_thread.run_sync(
        lambda: _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="stream_voice_qa",
            status="completed",
            input_summary=question,
            output_summary=full_answer[:300],
            tool_traces=traces,
        )
    )
    yield {
        "event": "done",
        "data": {
            "status": "completed",
            "answer_length": len(full_answer),
            "run_id": run_log.id,
        },
    }


# ---------------------------------------------------------------------------
# Tool 9: Generate Follow-Up Email Draft
# ---------------------------------------------------------------------------
def generate_email_draft(
    db: Session,
    meeting_id: int,
    language: str = "zh",
    recipients: str | None = None,
    custom_note: str | None = None,
) -> EmailDraft:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)

    # Collect participant emails if not overridden
    resolved_recipients = (recipients or "").strip()
    if not resolved_recipients:
        emails = [
            p["email"].strip()
            for p in _meeting_participants_as_dicts(meeting)
            if p.get("email") and p["email"].strip()
        ]
        resolved_recipients = ", ".join(dict.fromkeys(emails))

    summary = ""
    decisions: list[Any] = []
    risks: list[Any] = []
    if meeting.minutes:
        summary, decisions, risks = _minutes_highlights(db, meeting.minutes)
    elif meeting.transcripts:
        seg_dicts = [_segment_to_dict(s) for s in meeting.transcripts]
        summary = llm_service.generate_summary(
            db=db,
            meeting_title=meeting.title,
            scene_type=meeting.scene_type,
            segments=seg_dicts,
            participants=[p["name"] for p in _meeting_participants_as_dicts(meeting)],
            language="en" if language == "en" else "zh",
        )
        decisions = llm_service.extract_decisions(
            db=db, meeting_title=meeting.title, segments=seg_dicts, language="en" if language == "en" else "zh"
        )
        risks = llm_service.extract_risks(
            db=db, meeting_title=meeting.title, segments=seg_dicts, language="en" if language == "en" else "zh"
        )

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in meeting.action_items
    ]
    meeting_date = desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()).strftime("%Y-%m-%d")
    glossary_rows = db.query(GlossaryTerm).all()
    glossary_dicts = [
        {"source_term": g.source_term, "target_term": g.target_term}
        for g in glossary_rows
        if g.source_term and g.target_term
    ]

    subject, body_markdown = llm_service.generate_email_draft(
        db=db,
        meeting_title=meeting.title,
        meeting_date=meeting_date,
        recipients=resolved_recipients,
        summary=summary,
        decisions=decisions,
        action_items=action_dicts,
        risks=risks,
        language=language,
        custom_note=custom_note,
        glossary_terms=glossary_dicts,
    )

    draft = EmailDraft(
        meeting_id=meeting_id,
        subject=subject[:300],
        recipients=resolved_recipients,
        body_markdown=body_markdown,
        language=language,
        status="draft",
        created_at=utc_now(),
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    traces = [
        _make_trace(
            1,
            "generate_email_draft",
            f"已生成 {language} 跟进邮件草稿《{draft.subject[:40]}》",
            elapsed_ms,
        )
    ]
    _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="generate_email_draft",
        status="completed",
        input_summary=f"会议 #{meeting_id} 邮件草稿（语言：{language}）",
        output_summary=draft.subject,
        tool_traces=traces,
    )
    return draft


# ---------------------------------------------------------------------------

def quick_translate_text(
    db: Session,
    text: str,
    source_language: str = "zh",
    target_language: str = "en",
    organization_id: int | None = None,
) -> str:
    """Lightweight single-utterance glossary-aware translation helper (usable by realtime ASR)."""
    if not text or not text.strip():
        return ""
    query = db.query(GlossaryTerm)
    if organization_id is not None:
        terms = query.filter(
            (GlossaryTerm.organization_id == organization_id) | (GlossaryTerm.organization_id.is_(None))
        ).all()
    else:
        terms = query.all()
    glossary_dicts = [
        {"source_term": g.source_term, "target_term": g.target_term, "aliases": g.aliases}
        for g in terms
    ]
    return llm_service.translate_text(
        db=db,
        content=text.strip(),
        source_language=source_language,
        target_language=target_language,
        glossary_terms=glossary_dicts,
        polish=True,
    )


# ---------------------------------------------------------------------------
# Autonomous Multi-Tool Meeting Agent (All 9 Registered Tools via Function-Calling)
# ---------------------------------------------------------------------------
def _has_transcript_content(meeting: Meeting) -> bool:
    return any((s.cleaned_text or s.text or "").strip() for s in meeting.transcripts)


def _dispatch_agent_tool(
    db: Session,
    meeting: Meeting,
    fn_name: str,
    fn_args: dict[str, Any],
    artifacts: dict[str, Any],
    completed_tools: set[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Execute one of the 9 registered meeting tools and return (summary_text, detail_payload)."""
    meeting_id = meeting.id
    done_set = completed_tools if completed_tools is not None else set()

    if fn_name in {"organize_transcript", "correct_terminology", "generate_minutes", "extract_action_items"}:
        if not _has_transcript_content(meeting):
            raise ValueError("当前会议尚无转写内容，请先上传录音、导入文字或添加实时发言。")

    if fn_name == "organize_transcript":
        res = organize_transcript(db, meeting_id, merge_adjacent=bool(fn_args.get("merge_adjacent", True)))
        artifacts["organize_transcript"] = {"updated_count": res["updated_count"], "merged_count": res["merged_count"]}
        done_set.add("organize_transcript")
        return res["summary"], artifacts["organize_transcript"]

    if fn_name == "correct_terminology":
        res = correct_terminology(db, meeting_id)
        artifacts["correct_terminology"] = {"corrected_count": len(res.get("diffs") or []), "updated_segments": res.get("updated_segments", 0)}
        done_set.add("correct_terminology")
        return res["summary"], artifacts["correct_terminology"]

    if fn_name == "retrieve_knowledge":
        q_arg = str(fn_args.get("query") or meeting.title)
        k_arg = max(1, min(12, int(fn_args.get("top_k") or 6)))
        res = retrieve_knowledge(db, meeting_id, query_text=q_arg, top_k=k_arg, log_run=False)
        artifacts["rag_citations"] = res["citations"][:8]
        done_set.add("retrieve_knowledge")
        return f"检索知识库命中 {res['total_hits']} 条资料", {"hits": res["total_hits"], "query": q_arg}

    if fn_name == "search_meeting_transcripts":
        q_arg = str(fn_args.get("query") or "")
        k_arg = max(1, min(10, int(fn_args.get("top_k") or 5)))
        seg_dicts = [_segment_to_dict(s) for s in sorted(meeting.transcripts, key=lambda x: x.seq_no)]
        hits = _search_meeting_transcripts(seg_dicts, q_arg, top_k=k_arg)
        artifacts["transcript_hits"] = hits
        preview = "\n".join(f"[{h['timestamp']}] {h['speaker']}: {h['snippet']}" for h in hits) or "无匹配转写"
        done_set.add("search_meeting_transcripts")
        return f"检索本场转写命中 {len(hits)} 条：{preview[:240]}", {"hits": len(hits)}

    if fn_name == "generate_minutes":
        extract_actions_flag = bool(fn_args.get("extract_actions", True))
        res = generate_minutes(
            db,
            meeting_id=meeting_id,
            template_id=fn_args.get("template_id"),
            language=fn_args.get("language"),
            extract_actions=extract_actions_flag,
            custom_instructions=fn_args.get("custom_instructions"),
            skip_organize="organize_transcript" in done_set,
            skip_terminology="correct_terminology" in done_set,
        )
        doc = res["minutes"]
        artifacts["minutes"] = {"id": doc.id, "version": doc.current_version, "title": doc.title}
        done_set.add("generate_minutes")
        if extract_actions_flag:
            done_set.add("actions_extracted_in_minutes")
        return f"已生成会议纪要 v{doc.current_version}（提取待办 {len(res['action_items'])} 条）", artifacts["minutes"]

    if fn_name == "extract_action_items":
        if "actions_extracted_in_minutes" in done_set:
            count = len(meeting.action_items)
            artifacts["action_items_count"] = count
            done_set.add("extract_action_items")
            return f"已复用本轮纪要生成阶段抽取的 {count} 条待办事项", {"count": count, "reused": True}
        res = extract_action_items(db, meeting_id)
        artifacts["action_items_count"] = len(res["action_items"])
        done_set.add("extract_action_items")
        return res["summary"], {"count": len(res["action_items"])}

    if fn_name == "translate_and_polish":
        scope = str(fn_args.get("scope") or "both").strip().lower()
        include_transcripts = (
            bool(fn_args["include_transcripts"])
            if "include_transcripts" in fn_args
            else scope in {"both", "transcripts", "all"}
        )
        include_minutes = (
            bool(fn_args["include_minutes"])
            if "include_minutes" in fn_args
            else scope in {"both", "minutes", "all"}
        )
        if not include_transcripts and not include_minutes:
            include_transcripts = True
            include_minutes = True
        if include_transcripts and not _has_transcript_content(meeting) and not (include_minutes and meeting.minutes):
            raise ValueError("当前会议尚无转写内容，请先上传录音、导入文字或添加实时发言。")
        src_lang = fn_args.get("source_language")
        default_tgt = "zh" if (meeting.language or "zh").lower().startswith("en") else "en"
        tgt = str(fn_args.get("target_language") or meeting.target_language or default_tgt)
        res = translate_and_polish(
            db,
            meeting_id,
            target_language=tgt,
            source_language=src_lang,
            include_minutes=include_minutes,
            include_transcripts=include_transcripts,
        )
        artifacts["translation"] = {
            "scope": scope,
            "target_language": res["target_language"],
            "translated_segments": res.get("translated_count", 0),
            "translated_minutes": bool(res.get("translated_markdown")),
        }
        done_set.add("translate_and_polish")
        return res["summary"], artifacts["translation"]

    if fn_name == "meeting_sql_agent":
        q_arg = str(fn_args.get("question") or "统计全部会议待办状态分布")
        res = meeting_sql_agent(db, question=q_arg, meeting_id=meeting_id)
        artifacts["sql_result"] = {"sql": res["sql"], "row_count": res["row_count"], "summary": res["summary"], "rows": res["rows"][:15]}
        done_set.add("meeting_sql_agent")
        return res["summary"], {"sql": res["sql"], "row_count": res["row_count"]}

    if fn_name == "generate_email_draft":
        lang = str(fn_args.get("language") or "zh")
        draft = generate_email_draft(
            db,
            meeting_id=meeting_id,
            language=lang,
            recipients=fn_args.get("recipients"),
            custom_note=fn_args.get("custom_note"),
        )
        artifacts["email_draft"] = {"id": draft.id, "subject": draft.subject, "language": draft.language}
        done_set.add("generate_email_draft")
        return f"已生成邮件草稿《{draft.subject}》", artifacts["email_draft"]

    return f"未知工具 `{fn_name}`", {"error": "unknown_tool"}


def _plan_offline_autonomous_tools(instruction: str, meeting: Meeting) -> list[tuple[str, dict[str, Any]]]:
    """Deterministically plan a multi-tool execution sequence from a natural-language instruction when offline."""
    low = instruction.lower()
    tgt = "zh" if (meeting.language or "zh").lower().startswith("en") else "en"
    email_lang = (
        "bilingual"
        if any(k in low for k in ("双语邮件", "中英双语邮件", "中英邮件", "bilingual email"))
        or (any(k in low for k in ("双语", "中英", "bilingual")) and any(k in low for k in ("邮件", "email", "mail")) and not any(k in low for k in ("翻译", "译文", "translate")))
        else (
            "en"
            if any(k in low for k in ("英文邮件", "english email"))
            or (any(k in low for k in ("英文", "english")) and any(k in low for k in ("邮件", "email", "mail")) and not any(k in low for k in ("翻译", "译文", "translate")))
            else "zh"
        )
    )

    if any(k in low for k in ("全链路", "全流程", "一键闭环", "全部处理", "autopilot", "端到端")):
        return [
            ("organize_transcript", {"merge_adjacent": True}),
            ("correct_terminology", {}),
            ("generate_minutes", {"extract_actions": True}),
            ("translate_and_polish", {"scope": "both", "target_language": tgt}),
            ("generate_email_draft", {"language": email_lang}),
        ]

    plan: list[tuple[str, dict[str, Any]]] = []
    if any(k in low for k in ("整理", "口水词", "清洗", "顺滑", "organize", "clean")):
        plan.append(("organize_transcript", {"merge_adjacent": True}))
    if any(k in low for k in ("术语", "纠偏", "替换", "修正", "terminology", "glossary")):
        plan.append(("correct_terminology", {}))
    if any(k in low for k in ("资料", "知识库", "历史纪要", "rag", "检索", "参考")):
        plan.append(("retrieve_knowledge", {"query": instruction, "top_k": 6}))
    if any(k in low for k in ("纪要", "摘要", "总结", "minutes", "summary")):
        plan.append(("generate_minutes", {"extract_actions": True}))
    elif any(k in low for k in ("待办", "行动项", "任务", "action", "todo")) and not any(
        k in low for k in ("统计", "排行", "分布", "sql", "多少", "查")
    ):
        plan.append(("extract_action_items", {}))

    explicit_translate = any(k in low for k in ("翻译", "译文", "translate"))
    wants_email = any(k in low for k in ("邮件", "草稿", "发信", "email", "mail"))
    if explicit_translate or (
        any(k in low for k in ("双语", "英文", "english")) and not wants_email
    ):
        plan.append(("translate_and_polish", {"scope": "both", "target_language": tgt}))
    if _should_trigger_sql(instruction) or "sql" in low:
        plan.append(("meeting_sql_agent", {"question": instruction}))
    if wants_email:
        plan.append(("generate_email_draft", {"language": email_lang}))
    if not plan:
        plan.append(("retrieve_knowledge", {"query": instruction, "top_k": 6}))
        plan.append(("search_meeting_transcripts", {"query": instruction, "top_k": 5}))
    return plan


def run_autonomous_meeting_agent(
    db: Session,
    meeting_id: int,
    instruction: str,
    max_steps: int = 6,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Autonomous multi-tool Meeting Agent exposing all 9 registered tools via Function-Calling (with offline planner)."""
    def _emit_step(idx: int, trace: dict[str, Any]) -> None:
        if on_step is not None:
            try:
                on_step(idx, trace)
            except Exception:
                pass

    meeting = _require_meeting(db, meeting_id)
    cleaned_instruction = (instruction or "").strip()
    if not cleaned_instruction:
        raise ValueError("Agent 指令不能为空")

    llm_cfg = get_llm_config(db)
    traces: list[dict[str, Any]] = []
    executed_tools: list[str] = []
    completed_tools: set[str] = set()
    artifacts: dict[str, Any] = {}
    step_no = 1
    mode = "offline_planner"
    final_answer = ""

    if llm_cfg.is_configured:
        mode = "llm_function_calling"
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"你是 MeetingMind 自主会议协同 Agent（当前会议：《{meeting.title}》，ID={meeting_id}）。"
                    "你可以自主编排调用 9 个标准工具完成用户下达的复合任务（如转写整理、术语修正、知识检索、纪要生成、待办抽取、双语翻译、SQL 数据查询、邮件草稿）。"
                    "请按依赖顺序调用所需工具，全部完成后给出简洁清晰的中文执行总结。"
                ),
            },
            {"role": "user", "content": cleaned_instruction},
        ]
        executed_keys: set[tuple[str, str]] = set()
        max_rounds = max(1, min(6, max_steps))
        for _round in range(max_rounds):
            plan = llm_service.chat_with_tools(
                messages=messages,
                tools=AGENT_TOOL_SCHEMAS,
                db=None,
                llm_config=llm_cfg,
            )
            if plan is None:
                mode = "offline_planner"
                break
            tool_calls = plan.get("tool_calls") or []
            if not tool_calls:
                final_answer = str(plan.get("content") or "").strip()
                break
            messages.append(plan["raw_message"])
            any_new_exec = False
            for tc in tool_calls:
                if len(executed_tools) >= max_steps:
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": "已达最大工具调用步数上限。"})
                    continue
                fn_name = tc["name"]
                fn_args = tc.get("arguments") or {}
                call_key = (fn_name, json.dumps(fn_args, ensure_ascii=False, sort_keys=True))
                if call_key in executed_keys:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": "该工具已在当前会话以相同参数执行完毕，请推进下一步或输出总结。",
                        }
                    )
                    continue
                executed_keys.add(call_key)
                any_new_exec = True
                step_idx = step_no - 1
                _emit_step(
                    step_idx,
                    _make_trace(
                        step_no,
                        fn_name,
                        f"正在执行 {TOOL_LABELS.get(fn_name, fn_name)}...",
                        1,
                        status="running",
                    ),
                )
                t_tool = time.perf_counter()
                try:
                    fresh_meeting = _require_meeting(db, meeting_id)
                    summary_txt, detail_obj = _dispatch_agent_tool(
                        db, fresh_meeting, fn_name, fn_args, artifacts, completed_tools=completed_tools
                    )
                    executed_tools.append(fn_name)
                    done_trace = _make_trace(
                        step_no,
                        fn_name,
                        f"[Autonomous Tool] {summary_txt}",
                        int((time.perf_counter() - t_tool) * 1000),
                        detail=detail_obj,
                    )
                    traces.append(done_trace)
                    _emit_step(step_idx, done_trace)
                    step_no += 1
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": summary_txt[:1500]})
                except Exception as exc:
                    err_trace = _make_trace(
                        step_no,
                        fn_name,
                        f"工具执行失败：{exc}",
                        int((time.perf_counter() - t_tool) * 1000),
                        status="error",
                    )
                    traces.append(err_trace)
                    _emit_step(step_idx, err_trace)
                    step_no += 1
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": f"执行失败：{exc}"})
            if not any_new_exec:
                break
        if mode == "llm_function_calling" and not final_answer:
            final_answer = (
                f"自主 Agent 已完成 {len(executed_tools)} 个工具调度（{' → '.join(executed_tools)}）。"
                if executed_tools
                else "已完成分析，未触发额外写操作工具。"
            )

    if mode == "offline_planner":
        planned = _plan_offline_autonomous_tools(cleaned_instruction, meeting)[:max_steps]
        summaries: list[str] = []
        for fn_name, fn_args in planned:
            step_idx = step_no - 1
            _emit_step(
                step_idx,
                _make_trace(
                    step_no,
                    fn_name,
                    f"正在执行 {TOOL_LABELS.get(fn_name, fn_name)}...",
                    1,
                    status="running",
                ),
            )
            t_tool = time.perf_counter()
            try:
                fresh_meeting = _require_meeting(db, meeting_id)
                summary_txt, detail_obj = _dispatch_agent_tool(
                    db, fresh_meeting, fn_name, fn_args, artifacts, completed_tools=completed_tools
                )
                executed_tools.append(fn_name)
                summaries.append(f"- **{TOOL_LABELS.get(fn_name, fn_name)}**：{summary_txt}")
                done_trace = _make_trace(
                    step_no,
                    fn_name,
                    summary_txt,
                    int((time.perf_counter() - t_tool) * 1000),
                    detail=detail_obj,
                )
                traces.append(done_trace)
                _emit_step(step_idx, done_trace)
                step_no += 1
            except Exception as exc:
                summaries.append(f"- **{TOOL_LABELS.get(fn_name, fn_name)}**：执行受限（{exc}）")
                err_trace = _make_trace(
                    step_no,
                    fn_name,
                    f"执行受限：{exc}",
                    int((time.perf_counter() - t_tool) * 1000),
                    status="error",
                )
                traces.append(err_trace)
                _emit_step(step_idx, err_trace)
                step_no += 1
        final_answer = "已根据指令编排执行以下工具：\n" + "\n".join(summaries)

    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="autonomous_agent",
        status="completed",
        input_summary=cleaned_instruction[:300],
        output_summary=final_answer[:300],
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "instruction": cleaned_instruction,
        "mode": mode,
        "executed_tools": executed_tools,
        "answer": final_answer,
        "artifacts": artifacts,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Standalone Conversational & Task-Executing AI Agent (Global or Meeting Scope)
# ---------------------------------------------------------------------------
_WRITE_AGENT_TOOLS = frozenset(
    {
        "organize_transcript",
        "correct_terminology",
        "generate_minutes",
        "extract_action_items",
        "translate_and_polish",
        "generate_email_draft",
    }
)
_GLOBAL_SAFE_TOOL_NAMES = frozenset(
    {"list_workspace_meetings", "retrieve_knowledge", "meeting_sql_agent"}
)
_READONLY_MEETING_TOOL_NAMES = frozenset(
    {"list_workspace_meetings", "search_meeting_transcripts", "retrieve_knowledge", "meeting_sql_agent"}
)


def _list_workspace_meetings_summary(
    db: Session, query: str = "", limit: int = 10
) -> tuple[str, list[dict[str, Any]]]:
    """Return a concise overview of recent workspace meetings for conversational Agent tools."""
    q = (query or "").strip().lower()
    cap = max(1, min(25, int(limit or 10)))
    rows = (
        db.query(Meeting)
        .options(
            selectinload(Meeting.transcripts),
            joinedload(Meeting.minutes),
            selectinload(Meeting.action_items),
        )
        .order_by(Meeting.updated_at.desc(), Meeting.id.desc())
        .all()
    )
    items: list[dict[str, Any]] = []
    for m in rows:
        if q and q not in (m.title or "").lower() and q not in (m.scene_type or "").lower():
            continue
        pending_actions = sum(1 for a in m.action_items if a.status == "pending_confirm")
        items.append(
            {
                "id": m.id,
                "title": m.title,
                "scene_type": m.scene_type,
                "status": m.status,
                "transcript_count": len(m.transcripts),
                "has_minutes": m.minutes is not None,
                "action_item_count": len(m.action_items),
                "pending_action_count": pending_actions,
            }
        )
        if len(items) >= cap:
            break
    if not items:
        return "当前工作区暂无匹配的会议记录。", []
    status_zh = {
        "scheduled": "待开始",
        "in_progress": "进行中",
        "completed": "已完成",
        "archived": "已归档",
    }
    lines = [
        f"- **#{it['id']} 《{it['title']}》**（{status_zh.get(str(it['status']), it['status'])} · 转写 {it['transcript_count']} 句 · "
        f"{'已有纪要' if it['has_minutes'] else '未生成纪要'} · 待办 {it['action_item_count']} 条 / 待确认 {it['pending_action_count']} 条）"
        for it in items
    ]
    return f"共检索到 {len(items)} 场会议：\n" + "\n".join(lines), items


def _resolve_mentioned_meeting(db: Session, message: str) -> Meeting | None:
    """Resolve a meeting explicitly referenced via `#ID` or unambiguous title match in global chat."""
    text = (message or "").strip()
    if not text:
        return None
    id_match = re.search(r"(?:会议\s*#?|#|ID\s*[=:：]\s*)(\d+)\b", text, re.IGNORECASE)
    if id_match:
        mid = int(id_match.group(1))
        found = db.get(Meeting, mid)
        if found is not None:
            return found
    low = text.lower()
    quoted = re.findall(r"[《「\"']([^》」\"']{2,80})[》」\"']", text)
    meetings = db.query(Meeting).order_by(Meeting.updated_at.desc(), Meeting.id.desc()).limit(30).all()
    for q_title in quoted:
        ql = q_title.strip().lower()
        matches = [m for m in meetings if ql in (m.title or "").lower() or (m.title or "").lower() in ql]
        if len(matches) == 1:
            return matches[0]
    direct_matches = [m for m in meetings if len((m.title or "").strip()) >= 4 and m.title.strip().lower() in low]
    if len(direct_matches) == 1:
        return direct_matches[0]
    return None


def _is_greeting_or_help(message: str) -> bool:
    low = (message or "").strip().lower()
    if not low:
        return True
    pure_greetings = {
        "你好", "您好", "hi", "hello", "hey", "在吗", "在不在", "哈喽", "早上好", "下午好", "晚上好",
        "help", "帮助", "怎么用", "你是谁", "你能做什么", "你可以做什么", "介绍一下", "功能介绍",
    }
    if low.rstrip("？?！!。.") in pure_greetings:
        return True
    if len(low) <= 24 and any(
        k in low for k in ("你能做什么", "你可以做什么", "怎么使用", "你是谁", "能帮我干嘛", "能帮我做什么")
    ):
        return True
    return False


def _is_explicit_task_request(message: str) -> bool:
    low = (message or "").lower()
    if any(k in low for k in ("全链路", "全流程", "一键闭环", "全部处理", "autopilot", "端到端")):
        return True
    action_verbs = ("生成", "提取", "抽取", "整理", "清洗", "纠偏", "修正", "翻译", "润色", "起草", "写一封", "发一封", "帮我做", "执行", "跑一遍", "一键")
    targets = ("纪要", "待办", "行动项", "转写", "术语", "双语", "英文", "译文", "邮件", "草稿")
    return any(v in low for v in action_verbs) and any(t in low for t in targets)


def _dispatch_conversational_tool(
    db: Session,
    meeting: Meeting | None,
    fn_name: str,
    fn_args: dict[str, Any],
    artifacts: dict[str, Any],
    completed_tools: set[str],
    allow_actions: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Dispatch read-only global tools or meeting-scoped tools safely."""
    if fn_name == "list_workspace_meetings":
        q_arg = str(fn_args.get("query") or "")
        lim_arg = int(fn_args.get("limit") or 10)
        summary_txt, items = _list_workspace_meetings_summary(db, query=q_arg, limit=lim_arg)
        artifacts["meetings_preview"] = items
        completed_tools.add("list_workspace_meetings")
        return summary_txt, {"count": len(items), "query": q_arg}

    if not allow_actions and fn_name in _WRITE_AGENT_TOOLS:
        raise ValueError(f"当前对话为「仅咨询与分析」模式，已阻止执行修改类工具 `{fn_name}`。开启执行权限后可继续。")

    if meeting is None:
        if fn_name == "retrieve_knowledge":
            q_arg = str(fn_args.get("query") or "会议纪要 术语 项目资料")
            k_arg = max(1, min(12, int(fn_args.get("top_k") or 6)))
            search_res = search_knowledge_with_meta(db, query=q_arg, top_k=k_arg)
            hits = search_res.get("hits") or []
            citations = [
                {
                    "source_type": h.get("source_type", "project_doc"),
                    "source_id": h.get("source_id"),
                    "title": h.get("title", "参考资料"),
                    "snippet": str(h.get("snippet") or "")[:240],
                    "score": h.get("score"),
                }
                for h in hits[:k_arg]
            ]
            artifacts["rag_citations"] = citations
            completed_tools.add("retrieve_knowledge")
            preview = "\n".join(f"- [{c['title']}] {c['snippet']}" for c in citations[:5]) or "暂无匹配资料"
            return f"全局知识库检索命中 {len(citations)} 条资料：\n{preview}", {"hits": len(citations), "query": q_arg}

        if fn_name == "meeting_sql_agent":
            q_arg = str(fn_args.get("question") or "统计全部会议与待办分布")
            res = meeting_sql_agent(db, question=q_arg, meeting_id=None)
            artifacts["sql_result"] = {
                "sql": res["sql"],
                "columns": res["columns"],
                "row_count": res["row_count"],
                "summary": res["summary"],
                "rows": res["rows"][:20],
            }
            completed_tools.add("meeting_sql_agent")
            return res["summary"], {"sql": res["sql"], "row_count": res["row_count"]}

        raise ValueError("该操作需要指定目标会议。请先在顶部下拉框选择一场会议，或在对话中指明会议名称或 #ID。")

    return _dispatch_agent_tool(db, meeting, fn_name, fn_args, artifacts, completed_tools=completed_tools)


def run_conversational_agent(
    db: Session,
    message: str,
    meeting_id: int | None = None,
    history: list[dict[str, str]] | None = None,
    max_steps: int = 6,
    allow_actions: bool = True,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Standalone multi-turn conversational & task-executing Agent supporting both Global Workspace and Meeting scope."""
    def _emit_step(idx: int, trace: dict[str, Any]) -> None:
        if on_step is not None:
            try:
                on_step(idx, trace)
            except Exception:
                pass

    cleaned_message = (message or "").strip()
    if not cleaned_message:
        raise ValueError("消息内容不能为空")

    target_meeting: Meeting | None = None
    if meeting_id is not None:
        target_meeting = _require_meeting(db, meeting_id)
    else:
        target_meeting = _resolve_mentioned_meeting(db, cleaned_message)

    llm_cfg = get_llm_config(db)
    traces: list[dict[str, Any]] = []
    executed_tools: list[str] = []
    completed_tools: set[str] = set()
    artifacts: dict[str, Any] = {}
    step_no = 1
    mode = "offline_conversational"
    final_answer = ""

    # Select available tool schemas according to scope & allow_actions flag
    all_schemas = list(WORKSPACE_EXTRA_TOOL_SCHEMAS) + list(AGENT_TOOL_SCHEMAS)
    if target_meeting is not None:
        if allow_actions:
            active_tools = all_schemas
        else:
            active_tools = [t for t in all_schemas if t["function"]["name"] in _READONLY_MEETING_TOOL_NAMES]
    else:
        active_tools = [t for t in all_schemas if t["function"]["name"] in _GLOBAL_SAFE_TOOL_NAMES]

    if llm_cfg.is_configured:
        mode = "llm_function_calling"
        if target_meeting is not None:
            scope_desc = (
                f"当前已绑定目标会议：《{target_meeting.title}》（ID={target_meeting.id}，场景={target_meeting.scene_type}，"
                f"状态={target_meeting.status}，转写 {len(target_meeting.transcripts)} 句，"
                f"{'已有纪要' if target_meeting.minutes else '尚未生成纪要'}，待办 {len(target_meeting.action_items)} 条）。"
            )
        else:
            scope_desc = (
                "当前处于【全局工作区模式】（未绑定单场会议）。你可以使用 list_workspace_meetings 查看所有会议、"
                "retrieve_knowledge 检索 5 大知识源、meeting_sql_agent 执行跨会议只读 SQL 数据分析。"
                "如果用户要求对某场具体会议执行生成纪要/翻译/邮件等任务，请先列出可选会议并引导用户在顶部选择会议或在对话中说明会议 #ID。"
            )
        action_policy = (
            "当用户只是闲聊、讨论思路、咨询建议或追问细节时，请直接自然对话回答，不要盲目触发写入工具；"
            "当用户需要查数据或查资料时，调用只读检索/SQL工具；"
            "当用户明确要求执行处理任务（如整理转写、术语纠偏、生成纪要、提取待办、双语翻译、起草跟进邮件或全流程闭环）时，自主按序调用工具并汇报清晰结果。"
            if allow_actions
            else "当前为「仅咨询分析」模式，仅可调用只读检索与分析工具，不可修改会议数据。"
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "你是 MeetingMind 独立 AI Agent 助手，既可以像伙伴一样自然对话沟通、梳理会议与工作思路，"
                    "也可以自主调用工具落地执行任务。\n"
                    f"{scope_desc}\n"
                    f"{action_policy}\n"
                    "请始终使用清晰、友好、结构化的中文回复。"
                ),
            }
        ]
        for turn in (history or [])[-8:]:
            role = turn.get("role")
            content = str(turn.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                messages.append({"role": role, "content": content[:1200]})
        messages.append({"role": "user", "content": cleaned_message})

        executed_keys: set[tuple[str, str]] = set()
        max_rounds = max(1, min(6, max_steps))
        for _round in range(max_rounds):
            plan = llm_service.chat_with_tools(
                messages=messages,
                tools=active_tools,
                db=None,
                llm_config=llm_cfg,
            )
            if plan is None:
                mode = "offline_conversational"
                break
            tool_calls = plan.get("tool_calls") or []
            if not tool_calls:
                final_answer = str(plan.get("content") or "").strip()
                break
            messages.append(plan["raw_message"])
            any_new_exec = False
            for tc in tool_calls:
                if len(executed_tools) >= max_steps:
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": "已达最大工具调用步数上限，请输出总结。"})
                    continue
                fn_name = tc["name"]
                fn_args = tc.get("arguments") or {}
                call_key = (fn_name, json.dumps(fn_args, ensure_ascii=False, sort_keys=True))
                if call_key in executed_keys:
                    messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": "该工具已在当前轮次以相同参数执行完毕，请直接给出答复。"}
                    )
                    continue
                executed_keys.add(call_key)
                any_new_exec = True
                step_idx = step_no - 1
                _emit_step(
                    step_idx,
                    _make_trace(
                        step_no,
                        fn_name,
                        f"正在执行 {TOOL_LABELS.get(fn_name, fn_name)}...",
                        1,
                        status="running",
                    ),
                )
                t_tool = time.perf_counter()
                try:
                    fresh_meeting = _require_meeting(db, target_meeting.id) if target_meeting is not None else None
                    summary_txt, detail_obj = _dispatch_conversational_tool(
                        db,
                        fresh_meeting,
                        fn_name,
                        fn_args,
                        artifacts,
                        completed_tools=completed_tools,
                        allow_actions=allow_actions,
                    )
                    executed_tools.append(fn_name)
                    trace_brief = summary_txt.splitlines()[0].rstrip("：:")[:120] if summary_txt else "执行完成"
                    done_trace = _make_trace(
                        step_no,
                        fn_name,
                        trace_brief,
                        int((time.perf_counter() - t_tool) * 1000),
                        detail=detail_obj,
                    )
                    traces.append(done_trace)
                    _emit_step(step_idx, done_trace)
                    step_no += 1
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": summary_txt[:2000]})
                except Exception as exc:
                    err_trace = _make_trace(
                        step_no,
                        fn_name,
                        f"工具执行失败：{exc}",
                        int((time.perf_counter() - t_tool) * 1000),
                        status="error",
                    )
                    traces.append(err_trace)
                    _emit_step(step_idx, err_trace)
                    step_no += 1
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": f"执行失败：{exc}"})
            if not any_new_exec:
                break

        if mode == "llm_function_calling" and not final_answer:
            final_answer = (
                f"已完成 {len(executed_tools)} 项工具调用（{' → '.join(TOOL_LABELS.get(t, t) for t in executed_tools)}），"
                "结果已同步更新到工作区。"
                if executed_tools
                else "我已了解你的需求，请问还需要我继续处理哪项会议任务？"
            )

    if mode == "offline_conversational":
        low = cleaned_message.lower()

        def _run_offline_tool(fn_name: str, fn_args: dict[str, Any]) -> tuple[bool, str]:
            nonlocal step_no
            step_idx = step_no - 1
            _emit_step(
                step_idx,
                _make_trace(
                    step_no,
                    fn_name,
                    f"正在执行 {TOOL_LABELS.get(fn_name, fn_name)}...",
                    1,
                    status="running",
                ),
            )
            t_tool = time.perf_counter()
            try:
                fresh_meeting = _require_meeting(db, target_meeting.id) if target_meeting is not None else None
                summary_txt, detail_obj = _dispatch_conversational_tool(
                    db,
                    fresh_meeting,
                    fn_name,
                    fn_args,
                    artifacts,
                    completed_tools=completed_tools,
                    allow_actions=allow_actions,
                )
                executed_tools.append(fn_name)
                trace_brief = summary_txt.splitlines()[0].rstrip("：:")[:120] if summary_txt else "执行完成"
                done_trace = _make_trace(
                    step_no,
                    fn_name,
                    trace_brief,
                    int((time.perf_counter() - t_tool) * 1000),
                    detail=detail_obj,
                )
                traces.append(done_trace)
                _emit_step(step_idx, done_trace)
                step_no += 1
                return True, summary_txt
            except Exception as exc:
                err_trace = _make_trace(
                    step_no,
                    fn_name,
                    f"执行受限：{exc}",
                    int((time.perf_counter() - t_tool) * 1000),
                    status="error",
                )
                traces.append(err_trace)
                _emit_step(step_idx, err_trace)
                step_no += 1
                return False, str(exc)

        if _is_greeting_or_help(cleaned_message):
            if target_meeting is not None:
                final_answer = (
                    f"你好！我是 **MeetingMind AI Agent**，当前已连接会议 **《{target_meeting.title}》**（#{target_meeting.id}）。\n\n"
                    "你可以直接用自然语言和我沟通，例如：\n"
                    "- **一键执行任务**：说「一键全流程闭环」「生成会议纪要并提取待办」「翻译成双语并起草跟进邮件」\n"
                    "- **追问会议细节**：说「总结本次会议的核心决议和风险点」「查找关于预算/排期的发言」\n"
                    "- **跨库分析**：说「统计全部未确认的待办事项」「检索知识库相关术语和历史方案」\n\n"
                    "当前处于离线规则引擎模式；如需开启多轮自由对话与大模型自主推理，可在左侧 **模型与设置** 填入 API Key。"
                )
            else:
                final_answer = (
                    "你好！我是 **MeetingMind AI Agent**，当前处于 **全局工作区模式**。\n\n"
                    "你可以直接和我交流或下达任务：\n"
                    "- **全局盘点与统计**：「查看最近的会议进展」「统计所有待确认和高优先级待办」「各会议室使用情况如何」\n"
                    "- **知识库检索**：「检索知识库中关于扫码入库/项目架构的资料和术语」\n"
                    "- **单场会议执行**：在上方下拉框选择一场会议（或在对话里提到会议 `#ID` / 名称），即可直接让我生成纪要、翻译双语、抽取待办或起草跟进邮件。\n\n"
                    "提示：在左侧 **模型与设置** 配置 DeepSeek / OpenAI 等大模型后，可解锁更自然的多轮对话与 Function-Calling 自主规划。"
                )
        elif any(
            k in low
            for k in (
                "有哪些会议",
                "最近会议",
                "最近的会议",
                "会议列表",
                "会议清单",
                "列出会议",
                "列出最近",
                "会议进展",
                "几场会议",
                "全部会议",
            )
        ):
            ok, summary_txt = _run_offline_tool("list_workspace_meetings", {"limit": 10})
            final_answer = summary_txt if ok else f"获取会议列表失败：{summary_txt}"
        elif _is_explicit_task_request(cleaned_message):
            if target_meeting is None:
                ok_list, list_txt = _run_offline_tool("list_workspace_meetings", {"limit": 8})
                final_answer = (
                    "你下达的是一项面向单场会议的执行任务，但当前处于 **全局工作区模式**，尚未指定目标会议。\n\n"
                    "请先在上方 **目标范围** 下拉框中选中一场会议，或在消息中注明会议 `#ID`（例如：「帮我把会议 #1 生成纪要并起草邮件」）。\n\n"
                    + (list_txt if ok_list else "")
                )
            elif not allow_actions:
                final_answer = (
                    f"当前对话已开启 **仅咨询分析模式**，暂不直接修改会议《{target_meeting.title}》的数据。"
                    "如需让我自动执行生成纪要、双语翻译或起草邮件，请开启「允许执行任务」开关后再试。"
                )
            else:
                planned = _plan_offline_autonomous_tools(cleaned_message, target_meeting)[:max_steps]
                summaries: list[str] = []
                for fn_name, fn_args in planned:
                    ok, out_txt = _run_offline_tool(fn_name, fn_args)
                    label = TOOL_LABELS.get(fn_name, fn_name)
                    summaries.append(f"- **{label}**：{out_txt if ok else f'执行受限（{out_txt}）'}")
                final_answer = (
                    f"已针对会议 **《{target_meeting.title}》** 完成以下任务调度：\n"
                    + "\n".join(summaries)
                    + "\n\n你可以点击下方「前往工作台查看」检查产出，或继续告诉我下一步需要调整的内容。"
                )
        elif _should_trigger_sql(cleaned_message) or "sql" in low:
            ok, out_txt = _run_offline_tool("meeting_sql_agent", {"question": cleaned_message})
            if ok:
                sql_art = artifacts.get("sql_result") or {}
                rows_preview = sql_art.get("rows") or []
                lines = [f"已完成跨会议只读 SQL 分析：\n\n**结论摘要**：{out_txt}"]
                if rows_preview:
                    lines.append("\n**查询明细（前 8 行）**：")
                    for row in rows_preview[:8]:
                        if isinstance(row, dict):
                            pairs = " · ".join(f"{k}: {v}" for k, v in row.items())
                            lines.append(f"- {pairs}")
                final_answer = "\n".join(lines)
            else:
                final_answer = f"SQL 分析未完成：{out_txt}"
        elif target_meeting is not None:
            _run_offline_tool("search_meeting_transcripts", {"query": cleaned_message, "top_k": 5})
            _run_offline_tool("retrieve_knowledge", {"query": cleaned_message, "top_k": 5})
            minutes_data: Optional[dict[str, Any]] = None
            if target_meeting.minutes:
                summary, decs, rsks = _minutes_highlights(db, target_meeting.minutes)
                minutes_data = {"title": target_meeting.minutes.title, "summary": summary, "decisions": decs, "risks": rsks}
            action_dicts = [
                {
                    "title": a.title,
                    "assignee_name": a.assignee_name,
                    "due_date": a.due_date,
                    "priority": a.priority,
                    "status": a.status,
                }
                for a in target_meeting.action_items
            ]
            final_answer = llm_service.compose_offline_qa_answer(
                meeting_title=target_meeting.title,
                question=cleaned_message,
                transcript_hits=artifacts.get("transcript_hits") or [],
                minutes_data=minutes_data,
                rag_hits=artifacts.get("rag_citations") or [],
                sql_result=artifacts.get("sql_result"),
                action_items=action_dicts,
            )
        else:
            ok_rag, rag_txt = _run_offline_tool("retrieve_knowledge", {"query": cleaned_message, "top_k": 6})
            rag_cits = artifacts.get("rag_citations") or []
            if ok_rag and rag_cits:
                lines = [f"我在全局知识库中为你检索到 **{len(rag_cits)}** 条相关参考资料：\n"]
                for idx, cit in enumerate(rag_cits[:5], 1):
                    lines.append(f"{idx}. **{cit['title']}**：{cit['snippet']}")
                lines.append("\n如需深入分析某场会议或执行任务，可在上方选择目标会议继续对话。")
                final_answer = "\n".join(lines)
            else:
                ok_list, list_txt = _run_offline_tool("list_workspace_meetings", {"limit": 6})
                final_answer = (
                    f"针对「{cleaned_message[:80]}」，全局知识库暂未命中直接资料。\n\n"
                    "你可以尝试：\n"
                    "1. 询问结构化统计问题（如「统计待确认待办」「各会议室使用次数」）\n"
                    "2. 在顶部选择一场具体会议，让我检索原话转写或执行纪要/翻译/邮件任务\n\n"
                    + (list_txt if ok_list else "")
                )

    mutated = any(t in _WRITE_AGENT_TOOLS for t in executed_tools)
    resolved_mid = target_meeting.id if target_meeting is not None else None
    resolved_title = target_meeting.title if target_meeting is not None else None

    run_log = _record_agent_run(
        db,
        meeting_id=resolved_mid,
        task_type="agent_chat",
        status="completed",
        input_summary=cleaned_message[:300],
        output_summary=final_answer[:300],
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "resolved_meeting_id": resolved_mid,
        "resolved_meeting_title": resolved_title,
        "message": cleaned_message,
        "mode": mode,
        "executed_tools": executed_tools,
        "answer": final_answer,
        "artifacts": artifacts,
        "tool_traces": traces,
        "mutated": mutated,
        "run_log": run_log,
    }


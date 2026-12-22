"""Minutes Markdown rendering and standalone Markdown / printable HTML report exporter."""

from __future__ import annotations

import html
import json
from typing import Any

from markdown_it import MarkdownIt
from sqlalchemy.orm import Session

from app.core.config import desktop_time, utc_now
from app.models.entities import ActionItem, MinutesDocument, MinutesVersion
from app.services.llm_service import format_timestamp
from app.services.minutes_content import summary_span


_UNKNOWN_SPEAKERS: frozenset[str] = frozenset(
    {"", "未标注", "待分配", "未指定", "发言人", "unknown", "unassigned", "tbd"}
)


def _require_meeting(db: Session, meeting_id: int):
    from app.services.agent_service import _require_meeting as _fn
    return _fn(db, meeting_id)


def _meeting_participants_as_dicts(meeting):
    from app.services.agent_service import _meeting_participants_as_dicts as _fn
    return _fn(meeting)


def _markdown_cell(value: Any) -> str:
    return " ".join(str(value or "").splitlines()).replace("|", "｜").strip()


def _render_minutes_markdown(
    title: str,
    summary: str,
    sections: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    risks: list[dict[str, Any]],
    action_items: list[dict[str, Any]] | None = None,
    language: str = "zh",
) -> str:
    en = language.lower().startswith("en")
    lines = [f"# {title}", "", "## Summary" if en else "## 执行摘要",
             summary or ("No summary available." if en else "暂无摘要。"), ""]

    if sections:
        lines.append("## Topics" if en else "## 核心议题与章节要点")
        for sec in sections:
            ts = f" `({sec['timestamp']})`" if sec.get("timestamp") else ""
            heading = sec.get("title") or ("Topic" if en else "章节")
            lines.append(f"### {heading}{ts}")
            if sec.get("summary"):
                lines.append(f"> {sec['summary']}")
            for pt in sec.get("points") or sec.get("bullets") or []:
                lines.append(f"- {pt}")
            lines.append("")

    lines.append("## Decisions" if en else "## 关键决议事项")
    if decisions:
        for idx, d in enumerate(decisions, 1):
            if isinstance(d, dict):
                txt = d.get("decision") or d.get("content") or ""
                meta = []
                owner = str(d.get("owner") or "").strip()
                if owner.casefold() not in _UNKNOWN_SPEAKERS:
                    meta.append(("Owner: " if en else "确认人：") + owner)
                if d.get("timestamp"):
                    meta.append(("Time: " if en else "时间：") + str(d["timestamp"]))
                suffix = ""
                if meta:
                    suffix = f" ({', '.join(meta)})" if en else f"（{'，'.join(meta)}）"
                lines.append(f"{idx}. {txt}{suffix}")
            else:
                lines.append(f"{idx}. {d}")
    else:
        lines.append("- No explicit decisions identified in the transcript." if en else "- 文字稿中未识别到明确决议。")
    lines.append("")

    lines.append("## Risks and blockers" if en else "## 风险点与阻塞项")
    if risks:
        for r in risks:
            if isinstance(r, dict):
                txt = r.get("risk") or r.get("content") or ""
                severity = str(r.get("severity") or "").strip().upper()
                if not en:
                    severity = {"LOW": "低", "MEDIUM": "中", "HIGH": "高", "CRITICAL": "严重"}.get(severity, severity)
                label = f"**[{severity}]** " if severity else ""
                mitigation = str(r.get("mitigation") or "").strip()
                mit = ((" | Mitigation: " if en else " | 建议措施：") + mitigation) if mitigation else ""
                lines.append(f"- {label}{txt}{mit}")
            else:
                lines.append(f"- {r}")
    else:
        lines.append("- No explicit risks identified in the transcript." if en else "- 文字稿中未识别到明确风险。")
    lines.append("")

    if action_items:
        lines.append("## Action items" if en else "## 行动待办清单")
        lines.append("| Task | Owner | Due | Priority |" if en else "| 待办事项 | 负责人 | 截止日期 | 优先级 |")
        lines.append("| --- | --- | --- | --- |")
        for action in action_items:
            owner = str(action.get("assignee_name") or "").strip()
            if owner.casefold() in _UNKNOWN_SPEAKERS:
                owner = "Unassigned" if en else "待分配"
            priority = action.get("priority") or "medium"
            if not en:
                priority = {"low": "低", "medium": "中", "high": "高", "urgent": "紧急"}.get(priority, priority)
            cells = (action.get("title"), owner, action.get("due_date") or ("TBD" if en else "待定"), priority)
            lines.append("| " + " | ".join(map(_markdown_cell, cells)) + " |")
        lines.append("")

    return "\n".join(lines).strip() + "\n"



def _parse_json_list_safe(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def prefers_saved_markdown(db: Session, doc: MinutesDocument) -> bool:
    """A body-only revision must not be shadowed by its older structured extract.

    Compare against the earliest snapshot sharing the current structured fields so
    structured card edits and rollbacks cleanly restore structured rendering while
    manual Markdown-only revisions keep prefer_markdown=True.
    """
    if not any(_parse_json_list_safe(raw) for raw in (doc.sections_json, doc.decisions_json, doc.risks_json)):
        return bool(doc.markdown_content)
    if doc.current_version <= 1:
        return False
    earliest = (
        db.query(MinutesVersion)
        .filter(
            MinutesVersion.minutes_id == doc.id,
            MinutesVersion.sections_json == doc.sections_json,
            MinutesVersion.decisions_json == doc.decisions_json,
            MinutesVersion.risks_json == doc.risks_json,
        )
        .order_by(MinutesVersion.version_number.asc())
        .first()
    )
    if earliest is None or earliest.version_number >= doc.current_version:
        return False
    return earliest.markdown_content != doc.markdown_content


def export_minutes_report(
    db: Session,
    meeting_id: int,
    export_format: str = "md",
) -> tuple[str, str, str]:
    """Export rich meeting minutes report as standalone Markdown (.md) or printable HTML (.html).

    Returns:
        (content_str, media_type, ascii_filename)
    """
    fmt = (export_format or "md").strip().lower()
    if fmt == "markdown":
        fmt = "md"
    if fmt not in {"md", "html"}:
        raise ValueError(f"不支持的导出格式：{export_format}（仅支持 md 或 html）")

    meeting = _require_meeting(db, meeting_id)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档，请先运行纪要 Agent")

    scene_labels = {"meeting": "项目会议", "classroom": "课程培训", "interview": "访谈评审"}
    status_labels = {"draft": "草稿", "reviewed": "已审校", "published": "已发布"}
    priority_labels = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}
    action_status_labels = {
        "pending_confirm": "待确认",
        "confirmed": "已确认",
        "in_progress": "进行中",
        "completed": "已完成",
        "cancelled": "已取消",
    }

    saved_body = prefers_saved_markdown(db, doc)
    # A manual revision already contains its own task snapshot. Appending the
    # independent live tracker could resurrect deleted tasks or contradict dates.
    body = doc.markdown_content if saved_body else ""
    show_summary = not saved_body or (bool(doc.summary) and summary_span(body) is None)
    if saved_body and body.partition("\n")[0].rstrip() == f"# {doc.title}":
        body = body.partition("\n")[2].lstrip("\r\n")
    sections = _parse_json_list_safe(doc.sections_json)
    decisions = _parse_json_list_safe(doc.decisions_json)
    risks = _parse_json_list_safe(doc.risks_json)
    participants = _meeting_participants_as_dicts(meeting)
    participant_names = "、".join(p["name"] for p in participants) or "未指定"
    org_name = meeting.organization.name if meeting.organization else "未关联组织"
    room_name = meeting.room.name if meeting.room else "线上 / 未指定会议室"
    scene_label = scene_labels.get(meeting.scene_type, meeting.scene_type)
    doc_status_label = status_labels.get(doc.status, doc.status)
    meeting_time = (
        desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()).strftime("%Y-%m-%d %H:%M")
    )
    updated_time = desktop_time(doc.updated_at or utc_now()).strftime("%Y-%m-%d %H:%M")

    if fmt == "md":
        lines: list[str] = [
            f"# {doc.title}",
            "",
            "> 由 **MeetingMind AI 智能会议同传与纪要平台** 导出",
            "",
            "## 会议元信息",
            "| 项目 | 内容 |",
            "| --- | --- |",
            f"| 关联会议 | {meeting.title} |",
            f"| 场景类型 | {scene_label} |",
            f"| 所属组织 | {org_name} |",
            f"| 会议室 | {room_name} |",
            f"| 会议时间 | {meeting_time} |",
            f"| 参会人员 | {participant_names} |",
            f"| 纪要版本 | v{doc.current_version}（{doc_status_label}） |",
            f"| 最近更新 | {updated_time} |",
            "",
        ]
        if show_summary:
            lines.extend(["## 执行摘要", doc.summary or "暂无摘要。", ""])
        if saved_body:
            lines.extend([body, ""])
        else:
            if sections:
                lines.append("## 章节议题与核心要点")
                for idx, sec in enumerate(sections, 1):
                    if isinstance(sec, dict):
                        stitle = sec.get("title") or f"章节 {idx}"
                        ts = f" `({sec['timestamp']})`" if sec.get("timestamp") else ""
                        lines.append(f"### {stitle}{ts}")
                        if sec.get("summary"):
                            lines.append(f"> {sec['summary']}")
                        for pt in sec.get("points") or sec.get("bullets") or []:
                            lines.append(f"- {pt}")
                        lines.append("")
                    else:
                        lines.append(f"- {sec}")

            lines.append("## 关键决议事项")
            if decisions:
                for idx, d in enumerate(decisions, 1):
                    if isinstance(d, dict):
                        txt = d.get("decision") or d.get("content") or d.get("title") or ""
                        meta = " · ".join(x for x in [d.get("owner"), d.get("timestamp")] if x)
                        lines.append(f"{idx}. {txt}" + (f" *({meta})*" if meta else ""))
                    else:
                        lines.append(f"{idx}. {d}")
            else:
                lines.append("- 暂无明确决议事项。")
            lines.append("")

            lines.append("## 风险点与阻塞项")
            if risks:
                for r in risks:
                    if isinstance(r, dict):
                        txt = r.get("risk") or r.get("content") or r.get("title") or ""
                        sev = str(r.get("severity") or "medium").upper()
                        mit = f"（缓解建议：{r['mitigation']}）" if r.get("mitigation") else ""
                        lines.append(f"- **[{sev}]** {txt}{mit}")
                    else:
                        lines.append(f"- {r}")
            else:
                lines.append("- 当前未识别到显著风险或阻塞项。")
            lines.append("")

            lines.append("## 待办事项清单")
            if meeting.action_items:
                lines.append("| 待办事项 | 负责人 | 截止日期 | 优先级 | 状态 |")
                lines.append("| --- | --- | --- | --- | --- |")
                for a in meeting.action_items:
                    cells = (a.title, a.assignee_name or "待分配", a.due_date or "待定",
                             priority_labels.get(a.priority, a.priority), action_status_labels.get(a.status, a.status))
                    lines.append("| " + " | ".join(map(_markdown_cell, cells)) + " |")
            else:
                lines.append("- 本次会议暂无待办事项。")
            lines.append("")

        if doc.translated_markdown and doc.translated_markdown.strip():
            lines.extend(
                [
                    "---",
                    "",
                    "## 双语纪要译文 (Bilingual Translation)",
                    doc.translated_markdown.strip(),
                    "",
                ]
            )

        return (
            "\n".join(lines).strip() + "\n",
            "text/markdown; charset=utf-8",
            f"meeting_{meeting_id}_minutes_v{doc.current_version}.md",
        )

    # Standalone Printable HTML Report with Inline Styles & @media print
    esc = html.escape

    sections_html_parts: list[str] = []
    for idx, sec in enumerate(sections, 1):
        if isinstance(sec, dict):
            stitle = esc(str(sec.get("title") or f"章节 {idx}"))
            ts = str(sec.get("timestamp") or "").strip()
            ts_badge = f'<span class="ts-pill">{esc(ts)}</span>' if ts else ""
            sec_sum = f'<p class="sec-summary">{esc(str(sec["summary"]))}</p>' if sec.get("summary") else ""
            pts = sec.get("points") or sec.get("bullets") or []
            pts_li = "".join(f"<li>{esc(str(p))}</li>" for p in pts)
            pts_ul = f'<ul class="bullet-list">{pts_li}</ul>' if pts_li else ""
            sections_html_parts.append(
                f'<div class="section-card"><div class="section-head"><h3>{stitle}</h3>{ts_badge}</div>{sec_sum}{pts_ul}</div>'
            )
        else:
            sections_html_parts.append(f'<div class="section-card"><p>{esc(str(sec))}</p></div>')
    sections_block = (
        "".join(sections_html_parts)
        if sections_html_parts
        else '<p class="empty-hint">暂无结构化章节记录。</p>'
    )

    decisions_li = []
    for idx, d in enumerate(decisions, 1):
        if isinstance(d, dict):
            txt = esc(str(d.get("decision") or d.get("content") or d.get("title") or ""))
            meta = " · ".join(x for x in [d.get("owner"), d.get("timestamp")] if x)
            meta_html = f'<span class="meta-inline">{esc(meta)}</span>' if meta else ""
            decisions_li.append(f'<li><span class="tag-d">D{idx}</span><div>{txt}{meta_html}</div></li>')
        else:
            decisions_li.append(f'<li><span class="tag-d">D{idx}</span><div>{esc(str(d))}</div></li>')
    decisions_block = (
        f'<ul class="decision-list">{"".join(decisions_li)}</ul>'
        if decisions_li
        else '<p class="empty-hint">本次会议暂无书面决议。</p>'
    )

    risks_li = []
    for r in risks:
        if isinstance(r, dict):
            txt = esc(str(r.get("risk") or r.get("content") or r.get("title") or ""))
            sev = str(r.get("severity") or "medium").lower()
            sev_cls = "sev-high" if sev in {"high", "critical"} else "sev-med"
            mit = f'<div class="mitigation">缓解建议：{esc(str(r["mitigation"]))}</div>' if r.get("mitigation") else ""
            risks_li.append(
                f'<li><span class="sev-badge {sev_cls}">{esc(sev.upper())}</span><div>{txt}{mit}</div></li>'
            )
        else:
            risks_li.append(f'<li><span class="sev-badge sev-med">RISK</span><div>{esc(str(r))}</div></li>')
    risks_block = (
        f'<ul class="risk-list">{"".join(risks_li)}</ul>'
        if risks_li
        else '<p class="empty-hint">当前未识别到显著风险或阻塞项。</p>'
    )

    actions_rows = []
    for a in (() if saved_body else meeting.action_items):
        p_cls = f"prio-{a.priority if a.priority in {'urgent', 'high', 'medium', 'low'} else 'medium'}"
        s_cls = f"st-{a.status if a.status in {'pending_confirm', 'confirmed', 'in_progress', 'completed', 'cancelled'} else 'pending_confirm'}"
        actions_rows.append(
            "<tr>"
            f'<td class="col-title">{esc(a.title)}</td>'
            f'<td>{esc(a.assignee_name or "待分配")}</td>'
            f'<td class="mono">{esc(a.due_date or "待定")}</td>'
            f'<td><span class="pill {p_cls}">{esc(priority_labels.get(a.priority, a.priority))}</span></td>'
            f'<td><span class="pill {s_cls}">{esc(action_status_labels.get(a.status, a.status))}</span></td>'
            "</tr>"
        )
    actions_block = (
        '<table class="action-table"><thead><tr>'
        "<th>待办事项</th><th>负责人</th><th>截止日期</th><th>优先级</th><th>状态</th>"
        f'</tr></thead><tbody>{"".join(actions_rows)}</tbody></table>'
        if actions_rows
        else '<p class="empty-hint">本次会议暂无待办事项。</p>'
    )

    bilingual_block = ""
    if doc.translated_markdown and doc.translated_markdown.strip():
        bilingual_block = (
            '<section class="block page-break">'
            '<h2 class="block-title">双语纪要译文 · Bilingual Translation</h2>'
            f'<pre class="bilingual-pre">{esc(doc.translated_markdown.strip())}</pre>'
            "</section>"
        )

    summary_block = ""
    if show_summary:
        summary_block = f"""<section class="block">
        <h2 class="block-title">{"一、" if not saved_body else ""}执行摘要 · Executive Summary</h2>
        <div class="summary-box">{esc(doc.summary or "暂无摘要。")}</div>
      </section>"""

    if saved_body:
        # Use the same saved source as the editor. Keep printable reports
        # self-contained, with embedded HTML and remote images disabled.
        body_html = MarkdownIt("js-default").disable("image").render(body)
        minutes_block = f'<section class="block edited-body">{body_html}</section>'
    else:
        minutes_block = f"""<section class="block">
        <h2 class="block-title">二、章节议题与核心要点 ({len(sections)})</h2>
        {sections_block}
      </section>

      <section class="two-col">
        <div class="panel panel-dec">
          <h2>三、关键决议事项 ({len(decisions)})</h2>
          {decisions_block}
        </div>
        <div class="panel panel-risk">
          <h2>四、风险点与阻塞项 ({len(risks)})</h2>
          {risks_block}
        </div>
      </section>

      <section class="block">
        <h2 class="block-title">五、行动待办与责任追踪 ({len(meeting.action_items)})</h2>
        {actions_block}
      </section>"""

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc(doc.title)} - MeetingMind 纪要报告</title>
  <style>
    :root {{
      --indigo: #4f46e5;
      --violet: #7c3aed;
      --slate-900: #0f172a;
      --slate-700: #334155;
      --slate-500: #64748b;
      --slate-200: #e2e8f0;
      --slate-50: #f8fafc;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 28px 20px 56px;
      background: #f1f5f9;
      color: var(--slate-900);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      line-height: 1.65;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .edited-body {{ overflow-wrap: anywhere; }}
    .edited-body h1, .edited-body h2, .edited-body h3 {{
      break-after: avoid; margin: 1em 0 .4em; line-height: 1.35; color: #312e81;
    }}
    .edited-body h1 {{ font-size: 1.35em; }}
    .edited-body h2 {{ font-size: 1.15em; }}
    .edited-body pre {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
    .edited-body blockquote {{ margin: 10px 0; padding-left: 12px; border-left: 3px solid #a5b4fc; }}
    .edited-body table {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
    .edited-body td, .edited-body th {{ padding: 6px; border: 1px solid var(--slate-200); }}
    .edited-body th {{ background: var(--slate-50); }}
    .report-shell {{
      max-width: 920px;
      margin: 0 auto;
      background: #ffffff;
      border-radius: 18px;
      box-shadow: 0 12px 36px rgba(15, 23, 42, 0.08);
      overflow: hidden;
      border: 1px solid #e2e8f0;
    }}
    .cover {{
      background: linear-gradient(135deg, #312e81 0%, #4f46e5 55%, #7c3aed 100%);
      color: #ffffff;
      padding: 32px 36px 28px;
    }}
    .cover-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 14px;
    }}
    .brand {{
      font-size: 12px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      opacity: 0.88;
      font-weight: 600;
    }}
    .cover-badges {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .cover-badge {{
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      background: rgba(255, 255, 255, 0.18);
      border: 1px solid rgba(255, 255, 255, 0.28);
    }}
    .cover h1 {{
      margin: 0;
      font-size: 24px;
      line-height: 1.35;
      font-weight: 700;
    }}
    .cover-sub {{
      margin: 8px 0 0;
      font-size: 13px;
      opacity: 0.88;
    }}
    .content {{ padding: 28px 36px 36px; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}
    .meta-card {{
      background: var(--slate-50);
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 10px 14px;
    }}
    .meta-label {{ font-size: 11px; color: var(--slate-500); margin-bottom: 2px; }}
    .meta-val {{ font-size: 13px; font-weight: 600; color: var(--slate-900); word-break: break-word; }}
    .block {{ margin-bottom: 26px; }}
    .block-title {{
      font-size: 15px;
      font-weight: 700;
      color: var(--slate-900);
      margin: 0 0 12px;
      padding-bottom: 6px;
      border-bottom: 2px solid #eef2ff;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .summary-box {{
      background: #eef2ff;
      border-left: 4px solid var(--indigo);
      border-radius: 10px;
      padding: 14px 18px;
      font-size: 14px;
      color: #1e293b;
      white-space: pre-wrap;
    }}
    .section-card {{
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 14px 18px;
      margin-bottom: 12px;
      background: #ffffff;
    }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 6px;
    }}
    .section-head h3 {{ margin: 0; font-size: 14px; color: #1e1b4b; }}
    .ts-pill {{
      font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
      font-size: 11px;
      background: #f1f5f9;
      color: #475569;
      padding: 2px 8px;
      border-radius: 6px;
      white-space: nowrap;
    }}
    .sec-summary {{ margin: 0 0 8px; font-size: 12.5px; color: var(--slate-500); }}
    .bullet-list {{ margin: 0; padding-left: 18px; font-size: 13px; color: var(--slate-700); }}
    .bullet-list li {{ margin-bottom: 4px; }}
    .two-col {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 16px;
      margin-bottom: 26px;
    }}
    .panel {{
      border-radius: 12px;
      padding: 16px;
      border: 1px solid var(--slate-200);
    }}
    .panel-dec {{ background: #ecfdf5; border-color: #a7f3d0; }}
    .panel-risk {{ background: #fffbeb; border-color: #fde68a; }}
    .panel h2 {{ margin: 0 0 10px; font-size: 14px; }}
    .panel-dec h2 {{ color: #065f46; }}
    .panel-risk h2 {{ color: #92400e; }}
    .decision-list, .risk-list {{ list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }}
    .decision-list li, .risk-list li {{ display: flex; gap: 8px; align-items: flex-start; font-size: 12.5px; color: #1e293b; }}
    .tag-d {{
      background: #d1fae5;
      color: #047857;
      font-family: ui-monospace, monospace;
      font-size: 10px;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      flex-shrink: 0;
      margin-top: 2px;
    }}
    .meta-inline {{ display: block; font-size: 11px; color: #64748b; margin-top: 2px; }}
    .sev-badge {{
      font-size: 10px;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      flex-shrink: 0;
      margin-top: 2px;
    }}
    .sev-high {{ background: #fee2e2; color: #b91c1c; }}
    .sev-med {{ background: #fef3c7; color: #b45309; }}
    .mitigation {{ font-size: 11.5px; color: #78350f; margin-top: 2px; }}
    .action-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 12.5px;
      border: 1px solid var(--slate-200);
      border-radius: 10px;
      overflow: hidden;
    }}
    .action-table th {{
      background: #f8fafc;
      color: #475569;
      text-align: left;
      padding: 9px 12px;
      font-weight: 600;
      border-bottom: 1px solid var(--slate-200);
    }}
    .action-table td {{
      padding: 9px 12px;
      border-bottom: 1px solid #f1f5f9;
      vertical-align: top;
    }}
    .col-title {{ font-weight: 600; color: var(--slate-900); }}
    .mono {{ font-family: ui-monospace, monospace; font-size: 12px; }}
    .pill {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      white-space: nowrap;
    }}
    .prio-urgent {{ background: #ffe4e6; color: #be123c; }}
    .prio-high {{ background: #fef3c7; color: #b45309; }}
    .prio-medium {{ background: #e0e7ff; color: #3730a3; }}
    .prio-low {{ background: #f1f5f9; color: #475569; }}
    .st-pending_confirm {{ background: #fef3c7; color: #92400e; }}
    .st-confirmed {{ background: #e0e7ff; color: #3730a3; }}
    .st-in_progress {{ background: #dbeafe; color: #1d4ed8; }}
    .st-completed {{ background: #d1fae5; color: #047857; }}
    .st-cancelled {{ background: #f1f5f9; color: #64748b; }}
    .bilingual-pre {{
      background: #f8fafc;
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 16px;
      white-space: pre-wrap;
      font-family: inherit;
      font-size: 13px;
      color: #334155;
      margin: 0;
    }}
    .empty-hint {{ font-size: 12.5px; color: var(--slate-500); margin: 4px 0; }}
    .footer {{
      border-top: 1px solid var(--slate-200);
      padding: 14px 36px;
      background: var(--slate-50);
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 11.5px;
      color: var(--slate-500);
    }}
    .print-bar {{
      max-width: 920px;
      margin: 0 auto 14px;
      display: flex;
      justify-content: flex-end;
      gap: 10px;
    }}
    .print-btn {{
      background: var(--indigo);
      color: #ffffff;
      border: none;
      border-radius: 10px;
      padding: 8px 16px;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
    }}
    .print-btn:hover {{ background: #4338ca; }}
    @media print {{
      @page {{ margin: 14mm; }}
      body {{ background: #ffffff; padding: 0; }}
      .no-print {{ display: none !important; }}
      .report-shell {{ box-shadow: none; border: none; border-radius: 0; max-width: 100%; }}
      .section-card, .panel, .meta-card {{ break-inside: avoid; }}
      .page-break {{ page-break-before: auto; }}
    }}
    @media (max-width: 720px) {{
      .meta-grid, .two-col {{ grid-template-columns: 1fr; }}
      .cover, .content, .footer {{ padding-left: 20px; padding-right: 20px; }}
    }}
  </style>
</head>
<body>
  <div class="print-bar no-print">
    <button class="print-btn" onclick="window.print()">打印报告 / 另存为 PDF</button>
  </div>
  <article class="report-shell">
    <header class="cover">
      <div class="cover-top">
        <span class="brand">MeetingMind · AI 会议纪要正式报告</span>
        <div class="cover-badges">
          <span class="cover-badge">{esc(scene_label)}</span>
          <span class="cover-badge">版本 v{doc.current_version}</span>
          <span class="cover-badge">{esc(doc_status_label)}</span>
        </div>
      </div>
      <h1>{esc(doc.title)}</h1>
      <p class="cover-sub">关联会议：{esc(meeting.title)}</p>
    </header>

    <div class="content">
      <section class="meta-grid">
        <div class="meta-card"><div class="meta-label">所属组织</div><div class="meta-val">{esc(org_name)}</div></div>
        <div class="meta-card"><div class="meta-label">会议室</div><div class="meta-val">{esc(room_name)}</div></div>
        <div class="meta-card"><div class="meta-label">会议时间</div><div class="meta-val">{esc(meeting_time)}</div></div>
        <div class="meta-card" style="grid-column: span 2;"><div class="meta-label">参会人员</div><div class="meta-val">{esc(participant_names)}</div></div>
        <div class="meta-card"><div class="meta-label">最后更新</div><div class="meta-val">{esc(updated_time)}</div></div>
      </section>

      {summary_block}

      {minutes_block}

      {bilingual_block}
    </div>

    <footer class="footer">
      <span>生成系统：MeetingMind AI 会议纪要与多语种同传平台</span>
      <span>文档编号：MM-{meeting_id}-V{doc.current_version}</span>
    </footer>
  </article>
</body>
</html>
"""
    return (
        html_doc,
        "text/html; charset=utf-8",
        f"meeting_{meeting_id}_minutes_v{doc.current_version}.html",
    )

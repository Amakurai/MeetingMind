"""Minutes revision control, unified diffing, rollback, and knowledge base archiving."""

from __future__ import annotations

import difflib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import utc_now
from app.models.entities import KnowledgeDocument, MinutesDocument, MinutesVersion
from app.services.minutes_content import apply_text_revision
from app.services.rag_service import invalidate_rag_cache


def _require_meeting(db: Session, meeting_id: int):
    from app.services.agent_service import _require_meeting as _fn
    return _fn(db, meeting_id)


def _begin_meeting_write(db: Session, meeting, expected_version: int | None = None) -> None:
    from app.services.agent_service import _begin_meeting_write as _fn
    _fn(db, meeting, expected_version)


def update_minutes_with_version(
    db: Session,
    meeting_id: int,
    *,
    title: str | None = None,
    summary: str | None = None,
    sections_json: str | None = None,
    decisions_json: str | None = None,
    risks_json: str | None = None,
    markdown_content: str | None = None,
    translated_markdown: str | None = None,
    status: str | None = None,
    change_note: str = "人工编辑更新",
    created_by: str = "user",
    expected_version: int | None = None,
    draft_base_version: int | None = None,
) -> MinutesDocument:
    meeting = _require_meeting(db, meeting_id)
    _begin_meeting_write(db, meeting, expected_version)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    now = utc_now()

    if doc is None:
        doc = MinutesDocument(
            meeting_id=meeting_id,
            title=title or f"{meeting.title} - 会议纪要",
            current_version=1,
            summary=summary or "",
            sections_json=sections_json or "[]",
            decisions_json=decisions_json or "[]",
            risks_json=risks_json or "[]",
            markdown_content=markdown_content or "",
            translated_markdown=translated_markdown,
            status=status or "draft",
            created_at=now,
            updated_at=now,
        )
        db.add(doc)
        db.flush()
        new_ver = 1
    else:
        max_ver = (
            db.query(MinutesVersion.version_number)
            .filter(MinutesVersion.minutes_id == doc.id)
            .order_by(MinutesVersion.version_number.desc())
            .first()
        )
        new_ver = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
        draft_base = None
        if draft_base_version is not None and draft_base_version != doc.current_version:
            if expected_version is None or None in (title, summary, markdown_content):
                raise ValueError("另存旧草稿需要提供当前版本、标题、摘要及完整正文。")
            draft_base = db.query(MinutesVersion).filter_by(
                minutes_id=doc.id, version_number=draft_base_version,
            ).first()
            if not draft_base:
                raise ValueError("找不到草稿所依据的历史版本，请核对纪要后再保存。")
        apply_text_revision(
            doc, title=title, summary=summary, markdown_content=markdown_content,
            translated_markdown=translated_markdown, draft_base=draft_base,
        )
        if sections_json is not None:
            doc.sections_json = sections_json
        if decisions_json is not None:
            doc.decisions_json = decisions_json
        if risks_json is not None:
            doc.risks_json = risks_json
        if status is not None:
            doc.status = status
        doc.current_version = new_ver
        doc.updated_at = now

    db.add(
        MinutesVersion(
            minutes_id=doc.id,
            meeting_id=meeting_id,
            version_number=new_ver,
            title=doc.title,
            summary=doc.summary,
            sections_json=doc.sections_json,
            decisions_json=doc.decisions_json,
            risks_json=doc.risks_json,
            markdown_content=doc.markdown_content,
            change_note=change_note or "人工编辑更新",
            created_by=created_by or "user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(doc)
    invalidate_rag_cache()
    return doc


def list_minutes_versions(db: Session, meeting_id: int) -> list[MinutesVersion]:
    _require_meeting(db, meeting_id)
    return (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id)
        .order_by(MinutesVersion.version_number.desc())
        .all()
    )


def diff_minutes_versions(db: Session, meeting_id: int, v1: int, v2: int) -> dict[str, Any]:
    _require_meeting(db, meeting_id)
    ver1 = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == v1)
        .first()
    )
    ver2 = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == v2)
        .first()
    )
    if not ver1:
        raise LookupError(f"未找到会议 #{meeting_id} 的纪要版本 v{v1}")
    if not ver2:
        raise LookupError(f"未找到会议 #{meeting_id} 的纪要版本 v{v2}")

    lines1 = (ver1.markdown_content or "").splitlines()
    lines2 = (ver2.markdown_content or "").splitlines()
    diff_lines = list(
        difflib.unified_diff(
            lines1,
            lines2,
            fromfile=f"v{v1} ({ver1.created_by})",
            tofile=f"v{v2} ({ver2.created_by})",
            lineterm="",
        )
    )
    unified = "\n".join(diff_lines)
    added_lines = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed_lines = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

    field_diffs: dict[str, Any] = {}
    for field_name in ("title", "summary", "sections_json", "decisions_json", "risks_json"):
        before = getattr(ver1, field_name)
        after = getattr(ver2, field_name)
        if before != after:
            if field_name.endswith("_json"):
                try:
                    before_val = json.loads(before or "[]")
                except Exception:
                    before_val = before
                try:
                    after_val = json.loads(after or "[]")
                except Exception:
                    after_val = after
                key = field_name.replace("_json", "")
            else:
                before_val, after_val = before, after
                key = field_name
            field_diffs[key] = {"before": before_val, "after": after_val}

    return {
        "meeting_id": meeting_id,
        "v1": v1,
        "v2": v2,
        "unified_diff": unified,
        "field_diffs": field_diffs,
        "title_changed": ver1.title != ver2.title,
        "summary_changed": ver1.summary != ver2.summary,
        "added_lines": added_lines,
        "removed_lines": removed_lines,
    }


def rollback_minutes_version(
    db: Session,
    meeting_id: int,
    version_number: int,
    change_note: str | None = None,
    created_by: str = "user",
    expected_version: int | None = None,
) -> MinutesDocument:
    meeting = _require_meeting(db, meeting_id)
    _begin_meeting_write(db, meeting, expected_version)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档")

    target = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == version_number)
        .first()
    )
    if not target:
        raise LookupError(f"未找到会议 #{meeting_id} 的历史版本 v{version_number}")

    max_ver = (
        db.query(MinutesVersion.version_number)
        .filter(MinutesVersion.minutes_id == doc.id)
        .order_by(MinutesVersion.version_number.desc())
        .first()
    )
    new_ver = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
    now = utc_now()

    doc.title = target.title
    doc.summary = target.summary
    doc.sections_json = target.sections_json
    doc.decisions_json = target.decisions_json
    doc.risks_json = target.risks_json
    doc.markdown_content = target.markdown_content
    doc.translated_markdown = None
    doc.status = "draft"
    doc.current_version = new_ver
    doc.updated_at = now

    db.add(
        MinutesVersion(
            minutes_id=doc.id,
            meeting_id=meeting_id,
            version_number=new_ver,
            title=doc.title,
            summary=doc.summary,
            sections_json=doc.sections_json,
            decisions_json=doc.decisions_json,
            risks_json=doc.risks_json,
            markdown_content=doc.markdown_content,
            change_note=change_note or f"回滚至历史版本 v{version_number}",
            created_by=created_by or "user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(doc)
    invalidate_rag_cache()
    return doc



def archive_minutes_to_knowledge(db: Session, meeting_id: int) -> KnowledgeDocument:
    """Upsert a meeting's current minutes document into knowledge_documents (category='historical_minutes')."""
    meeting = _require_meeting(db, meeting_id)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档，无法归档至知识库")

    content = (doc.markdown_content or "").strip() or (doc.summary or "").strip()
    if not content:
        raise ValueError("当前纪要内容为空，无法归档至知识库")

    existing = (
        db.query(KnowledgeDocument)
        .filter(
            KnowledgeDocument.meeting_id == meeting_id,
            KnowledgeDocument.category == "historical_minutes",
        )
        .first()
    )
    now = utc_now()
    tags_parts = ["历史纪要", f"v{doc.current_version}"]
    if meeting.scene_type:
        tags_parts.append(meeting.scene_type)
    tags_str = ",".join(dict.fromkeys(tags_parts))

    if existing is not None:
        existing.title = doc.title[:300]
        existing.organization_id = meeting.organization_id
        existing.content = content
        existing.tags = tags_str
        existing.updated_at = now
        target_doc = existing
    else:
        target_doc = KnowledgeDocument(
            title=doc.title[:300],
            category="historical_minutes",
            organization_id=meeting.organization_id,
            meeting_id=meeting_id,
            content=content,
            tags=tags_str,
            source_filename=f"meeting_{meeting_id}_minutes_v{doc.current_version}.md",
            created_at=now,
            updated_at=now,
        )
        db.add(target_doc)

    if doc.status != "published":
        doc.status = "published"
        doc.updated_at = now

    db.commit()
    db.refresh(target_doc)
    invalidate_rag_cache()
    return target_doc


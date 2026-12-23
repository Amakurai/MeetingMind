"""FastAPI router for MeetingMind LLM Prompts, 9 Agent Tools, Minutes Versioning & SSE Voice QA."""

from __future__ import annotations

import asyncio
from email.message import EmailMessage
from email.utils import format_datetime
import json
import smtplib
import ssl
from typing import Any, Optional
from urllib.parse import quote

import anyio
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from markdown_it import MarkdownIt
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import utc_now
from app.core.database import get_db
from app.models.entities import AgentRunLog, EmailDraft, Meeting, MinutesDocument
from app.prompts.templates import list_prompts
from app.schemas.api_schemas import (
    ActionItemRead,
    AgentChatRequest,
    AgentChatResponse,
    AgentRunLogRead,
    AutonomousAgentRequest,
    AutonomousAgentResponse,
    EmailDraftRead,
    EmailDraftUpdate,
    KnowledgeDocumentRead,
    MinutesDocumentRead,
    MinutesDocumentUpdate,
    MinutesVersionRead,
    QARequest,
    SqlQueryRequest,
    SqlQueryResponse,
    TranscriptSegmentRead,
)
from app.services import agent_service
from app.services.agent_service import MeetingWriteConflict, SqlSafetyError

router = APIRouter(prefix="/api/agent", tags=["agent"])


# ---------------------------------------------------------------------------
# Request Schemas Specific to Agent Endpoints
# ---------------------------------------------------------------------------
class OrganizeTranscriptRequest(BaseModel):
    merge_adjacent: bool = True


class TranslateMeetingRequest(BaseModel):
    source_language: Optional[str] = None
    target_language: Optional[str] = None
    include_minutes: bool = True
    include_transcripts: bool = True
    polish: bool = True


class GenerateMinutesRequest(BaseModel):
    expected_version: Optional[int] = Field(default=None, ge=0)
    template_id: Optional[int] = None
    language: Optional[str] = None
    custom_instructions: Optional[str] = None
    extract_actions: bool = True
    change_note: Optional[str] = None


class RollbackVersionRequest(BaseModel):
    expected_version: Optional[int] = Field(default=None, ge=0)
    change_note: Optional[str] = None
    created_by: str = "user"


class EmailDraftRequest(BaseModel):
    language: str = "zh"
    recipients: Optional[str] = None
    custom_note: Optional[str] = None
    extra_note: Optional[str] = None


class TestConnectionRequest(BaseModel):
    target: str = "llm"
    llm_base_url: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_model: Optional[str] = None
    embedding_provider: Optional[str] = None
    embedding_base_url: Optional[str] = None
    embedding_api_key: Optional[str] = None
    embedding_model: Optional[str] = None
    asr_mode: Optional[str] = None
    asr_app_id: Optional[str] = None
    asr_base_url: Optional[str] = None
    asr_api_key: Optional[str] = None
    asr_model: Optional[str] = None


# ---------------------------------------------------------------------------
# Serialization Helpers
# ---------------------------------------------------------------------------
def _serialize_minutes_read(db: Session, doc: MinutesDocument, meeting_title: str | None = None) -> MinutesDocumentRead:
    data = MinutesDocumentRead.model_validate(doc)
    data.prefer_markdown = agent_service.prefers_saved_markdown(db, doc)
    data.markdown_has_summary = data.prefer_markdown and agent_service.summary_span(doc.markdown_content) is not None
    data.meeting_title = meeting_title or (doc.meeting.title if doc.meeting else None)
    return data


def _serialize_action_read(item, meeting_title: str | None = None) -> ActionItemRead:
    data = ActionItemRead.model_validate(item)
    data.meeting_title = meeting_title or (item.meeting.title if item.meeting else None)
    return data


def _format_sse(event: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


# ---------------------------------------------------------------------------
# Tool 1: Organize Transcript
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/organize-transcript")
def organize_meeting_transcript(
    meeting_id: int,
    payload: Optional[OrganizeTranscriptRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = payload or OrganizeTranscriptRequest()
    try:
        res = agent_service.organize_transcript(
            db, meeting_id=meeting_id, merge_adjacent=req.merge_adjacent
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "meeting_id": res["meeting_id"],
        "segments": [TranscriptSegmentRead.model_validate(s).model_dump(mode="json") for s in res["segments"]],
        "updated_count": res["updated_count"],
        "merged_count": res["merged_count"],
        "summary": res["summary"],
        "tool_traces": res["tool_traces"],
        "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Tool 3: Correct Terminology
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/correct-terminology")
def correct_meeting_terminology(
    meeting_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        res = agent_service.correct_terminology(db, meeting_id=meeting_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "meeting_id": res["meeting_id"],
        "corrections": res["corrections"],
        "diffs": res["diffs"],
        "corrected_count": res["corrected_count"],
        "updated_segments": res["updated_segments"],
        "segments": [TranscriptSegmentRead.model_validate(s).model_dump(mode="json") for s in res["segments"]],
        "summary": res["summary"],
        "tool_traces": res["tool_traces"],
        "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Tool 7: Translate & Polish
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/translate")
def translate_meeting(
    meeting_id: int,
    payload: Optional[TranslateMeetingRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = payload or TranslateMeetingRequest()
    try:
        res = agent_service.translate_and_polish(
            db,
            meeting_id=meeting_id,
            target_language=req.target_language,
            source_language=req.source_language,
            include_minutes=req.include_minutes,
            include_transcripts=req.include_transcripts,
            polish=req.polish,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "meeting_id": res["meeting_id"],
        "source_language": res["source_language"],
        "target_language": res["target_language"],
        "segments": [TranscriptSegmentRead.model_validate(s).model_dump(mode="json") for s in res["segments"]],
        "translated_count": res["translated_count"],
        "translated_markdown": res["translated_markdown"],
        "summary": res["summary"],
        "tool_traces": res["tool_traces"],
        "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Tool 5: Full Minutes Generation Agent Pipeline
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/generate-minutes")
def generate_meeting_minutes(
    meeting_id: int,
    payload: Optional[GenerateMinutesRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = payload or GenerateMinutesRequest()
    try:
        res = agent_service.generate_minutes(
            db,
            meeting_id=meeting_id,
            template_id=req.template_id,
            language=req.language,
            custom_instructions=req.custom_instructions,
            extract_actions=req.extract_actions,
            change_note=req.change_note,
            expected_version=req.expected_version,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    meeting = db.get(Meeting, meeting_id)
    m_title = meeting.title if meeting else None
    return {
        "minutes": _serialize_minutes_read(db, res["minutes"], m_title).model_dump(mode="json"),
        "action_items": [
            _serialize_action_read(a, m_title).model_dump(mode="json") for a in res["action_items"]
        ],
        "tool_traces": res["tool_traces"],
        "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
        "rag_citations": res["rag_citations"],
        "terminology_diffs": res["terminology_diffs"],
    }


@router.post("/meetings/{meeting_id}/generate-minutes/stream")
async def stream_generate_meeting_minutes(
    meeting_id: int,
    payload: Optional[GenerateMinutesRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """SSE streaming full minutes generation emitting real per-tool progress steps."""
    req = payload or GenerateMinutesRequest()
    meeting = await anyio.to_thread.run_sync(db.get, Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def _on_step(step_index: int, trace: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, ("step", {"step_index": step_index, "trace": trace}))

    def _worker() -> None:
        try:
            res = agent_service.generate_minutes(
                db,
                meeting_id=meeting_id,
                template_id=req.template_id,
                language=req.language,
                custom_instructions=req.custom_instructions,
                extract_actions=req.extract_actions,
                change_note=req.change_note,
                expected_version=req.expected_version,
                on_step=_on_step,
            )
            fresh_meeting = db.get(Meeting, meeting_id)
            m_title = fresh_meeting.title if fresh_meeting else None
            result_payload = {
                "minutes": _serialize_minutes_read(db, res["minutes"], m_title).model_dump(mode="json"),
                "action_items": [
                    _serialize_action_read(a, m_title).model_dump(mode="json") for a in res["action_items"]
                ],
                "tool_traces": res["tool_traces"],
                "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
                "rag_citations": res["rag_citations"],
                "terminology_diffs": res["terminology_diffs"],
            }
            loop.call_soon_threadsafe(queue.put_nowait, ("result", result_payload))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "completed"}))
        except MeetingWriteConflict as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 409, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except LookupError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 404, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except ValueError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 400, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 500, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))

    async def event_generator():
        worker_task = asyncio.create_task(anyio.to_thread.run_sync(_worker))
        try:
            while True:
                evt_name, evt_data = await queue.get()
                yield _format_sse(evt_name, evt_data)
                if evt_name == "done":
                    break
        finally:
            await worker_task

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/meetings/{meeting_id}/minutes/archive-to-knowledge", response_model=KnowledgeDocumentRead)
def archive_meeting_minutes_to_knowledge(
    meeting_id: int,
    db: Session = Depends(get_db),
) -> KnowledgeDocumentRead:
    """Publish & archive the meeting's minutes into knowledge_documents (category='historical_minutes')."""
    try:
        doc = agent_service.archive_minutes_to_knowledge(db, meeting_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = KnowledgeDocumentRead.model_validate(doc)
    data.organization_name = doc.organization.name if doc.organization else None
    return data


# ---------------------------------------------------------------------------
# Minutes Read / Edit / Versions / Diff / Rollback
# ---------------------------------------------------------------------------
@router.get("/meetings/{meeting_id}/minutes", response_model=MinutesDocumentRead)
def get_meeting_minutes(meeting_id: int, db: Session = Depends(get_db)) -> MinutesDocumentRead:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 尚未生成纪要文档")
    return _serialize_minutes_read(db, doc, meeting.title)


@router.put("/meetings/{meeting_id}/minutes", response_model=MinutesDocumentRead)
def update_meeting_minutes(
    meeting_id: int,
    payload: MinutesDocumentUpdate,
    db: Session = Depends(get_db),
) -> MinutesDocumentRead:
    sections_json = payload.sections_json
    if payload.sections is not None:
        sections_json = json.dumps(payload.sections, ensure_ascii=False)
    decisions_json = payload.decisions_json
    if payload.decisions is not None:
        decisions_json = json.dumps(payload.decisions, ensure_ascii=False)
    risks_json = payload.risks_json
    if payload.risks is not None:
        risks_json = json.dumps(payload.risks, ensure_ascii=False)

    try:
        doc = agent_service.update_minutes_with_version(
            db,
            meeting_id=meeting_id,
            title=payload.title,
            summary=payload.summary,
            sections_json=sections_json,
            decisions_json=decisions_json,
            risks_json=risks_json,
            markdown_content=payload.markdown_content,
            translated_markdown=payload.translated_markdown,
            status=payload.status,
            change_note=payload.change_note or "人工编辑更新",
            expected_version=payload.expected_version,
            draft_base_version=payload.draft_base_version,
            created_by=payload.created_by or "user",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    meeting = db.get(Meeting, meeting_id)
    return _serialize_minutes_read(db, doc, meeting.title if meeting else None)


@router.get("/meetings/{meeting_id}/minutes/export")
def export_meeting_minutes(
    meeting_id: int,
    export_format: str = Query(default="md", alias="format"),
    inline: bool = Query(default=False, description="HTML 导出时是否使用 inline 预览模式"),
    db: Session = Depends(get_db),
) -> Response:
    try:
        content, media_type, ascii_filename = agent_service.export_minutes_report(
            db, meeting_id=meeting_id, export_format=export_format
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    encoded_name = quote(ascii_filename)
    is_html_inline = inline and (export_format or "").strip().lower() == "html"
    disposition_type = "inline" if is_html_inline else "attachment"
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition_type}; filename="{ascii_filename}"; filename*=UTF-8\'\'{encoded_name}',
        },
    )


@router.get("/meetings/{meeting_id}/minutes/versions", response_model=list[MinutesVersionRead])
def get_minutes_versions(
    meeting_id: int, db: Session = Depends(get_db)
) -> list[MinutesVersionRead]:
    try:
        versions = agent_service.list_minutes_versions(db, meeting_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return [MinutesVersionRead.model_validate(v) for v in versions]


@router.get("/meetings/{meeting_id}/minutes/versions/diff")
def get_minutes_versions_diff(
    meeting_id: int,
    v1: int = Query(..., ge=1),
    v2: int = Query(..., ge=1),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return agent_service.diff_minutes_versions(db, meeting_id=meeting_id, v1=v1, v2=v2)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/meetings/{meeting_id}/minutes/versions/{version_number}/rollback",
    response_model=MinutesDocumentRead,
)
def rollback_minutes(
    meeting_id: int,
    version_number: int,
    payload: Optional[RollbackVersionRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> MinutesDocumentRead:
    req = payload or RollbackVersionRequest()
    try:
        doc = agent_service.rollback_minutes_version(
            db,
            meeting_id=meeting_id,
            version_number=version_number,
            change_note=req.change_note,
            expected_version=req.expected_version,
            created_by=req.created_by,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    meeting = db.get(Meeting, meeting_id)
    return _serialize_minutes_read(db, doc, meeting.title if meeting else None)


# ---------------------------------------------------------------------------
# Tool 6: Extract Action Items
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/extract-action-items")
def extract_meeting_action_items(
    meeting_id: int, db: Session = Depends(get_db)
) -> dict[str, Any]:
    try:
        res = agent_service.extract_action_items(db, meeting_id=meeting_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    meeting = db.get(Meeting, meeting_id)
    m_title = meeting.title if meeting else None
    return {
        "meeting_id": res["meeting_id"],
        "action_items": [
            _serialize_action_read(a, m_title).model_dump(mode="json") for a in res["action_items"]
        ],
        "count": res["count"],
        "newly_created_count": res["newly_created_count"],
        "skipped_duplicates": res["skipped_duplicates"],
        "summary": res["summary"],
        "tool_traces": res["tool_traces"],
        "run_log": AgentRunLogRead.model_validate(res["run_log"]).model_dump(mode="json"),
    }


# ---------------------------------------------------------------------------
# Tool 2: Read-Only SQL Agent
# ---------------------------------------------------------------------------
@router.post("/sql-query", response_model=SqlQueryResponse)
def run_sql_query(
    payload: SqlQueryRequest, db: Session = Depends(get_db)
) -> SqlQueryResponse:
    try:
        res = agent_service.meeting_sql_agent(
            db, question=payload.question, meeting_id=payload.meeting_id
        )
    except SqlSafetyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"SQL 查询执行失败：{exc}") from exc

    return SqlQueryResponse(
        question=res["question"],
        sql=res["sql"],
        columns=res["columns"],
        rows=res["rows"],
        row_count=res["row_count"],
        summary=res["summary"],
    )


# ---------------------------------------------------------------------------
# Tool 8: SSE Streaming Voice Meeting Q&A
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/qa/stream")
async def stream_meeting_qa(
    meeting_id: int,
    payload: QARequest,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    meeting = await anyio.to_thread.run_sync(db.get, Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")

    async def event_generator():
        try:
            async for evt in agent_service.stream_voice_qa(
                db=db,
                meeting_id=meeting_id,
                question=payload.question,
                history=payload.history,
                include_sql=payload.include_sql,
                include_rag=payload.include_rag,
            ):
                yield _format_sse(evt["event"], evt["data"])
        except Exception as exc:
            yield _format_sse("error", {"message": str(exc)})
            yield _format_sse("done", {"status": "error"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Tool 9: Follow-Up Email Drafts
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/email-draft", response_model=EmailDraftRead)
def create_email_draft(
    meeting_id: int,
    payload: Optional[EmailDraftRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> EmailDraftRead:
    req = payload or EmailDraftRequest()
    note = req.custom_note or req.extra_note
    try:
        draft = agent_service.generate_email_draft(
            db,
            meeting_id=meeting_id,
            language=req.language or "zh",
            recipients=req.recipients,
            custom_note=note,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return EmailDraftRead.model_validate(draft)


@router.get("/meetings/{meeting_id}/email-drafts", response_model=list[EmailDraftRead])
def list_email_drafts(
    meeting_id: int, db: Session = Depends(get_db)
) -> list[EmailDraftRead]:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")
    rows = (
        db.query(EmailDraft)
        .filter(EmailDraft.meeting_id == meeting_id)
        .order_by(EmailDraft.created_at.desc(), EmailDraft.id.desc())
        .all()
    )
    return [EmailDraftRead.model_validate(r) for r in rows]


@router.put("/meetings/{meeting_id}/email-drafts/{draft_id}", response_model=EmailDraftRead)
def update_email_draft(
    meeting_id: int,
    draft_id: int,
    payload: EmailDraftUpdate,
    db: Session = Depends(get_db),
) -> EmailDraftRead:
    draft = (
        db.query(EmailDraft)
        .filter(EmailDraft.id == draft_id, EmailDraft.meeting_id == meeting_id)
        .first()
    )
    if not draft:
        raise HTTPException(status_code=404, detail=f"未找到会议 #{meeting_id} 下的邮件草稿 #{draft_id}")
    for key, val in payload.model_dump(exclude_unset=True).items():
        if val is not None:
            setattr(draft, key, val)
    db.commit()
    db.refresh(draft)
    return EmailDraftRead.model_validate(draft)


@router.delete("/meetings/{meeting_id}/email-drafts/{draft_id}")
def delete_email_draft(
    meeting_id: int,
    draft_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    draft = (
        db.query(EmailDraft)
        .filter(EmailDraft.id == draft_id, EmailDraft.meeting_id == meeting_id)
        .first()
    )
    if not draft:
        raise HTTPException(status_code=404, detail=f"未找到会议 #{meeting_id} 下的邮件草稿 #{draft_id}")
    db.delete(draft)
    db.commit()
    return {"deleted": True, "id": draft_id, "meeting_id": meeting_id}


@router.get("/meetings/{meeting_id}/email-drafts/{draft_id}/export-eml")
def export_email_draft_eml(
    meeting_id: int,
    draft_id: int,
    db: Session = Depends(get_db),
) -> Response:
    draft = (
        db.query(EmailDraft)
        .filter(EmailDraft.id == draft_id, EmailDraft.meeting_id == meeting_id)
        .first()
    )
    if not draft:
        raise HTTPException(status_code=404, detail=f"未找到会议 #{meeting_id} 下的邮件草稿 #{draft_id}")

    msg = EmailMessage()
    # Stored drafts may predate header validation (or come from an LLM); keep
    # folded newlines out of the MIME headers instead of failing the export.
    subject = " ".join((draft.subject or "Meeting Follow-Up").splitlines()).strip() or "Meeting Follow-Up"
    msg["Subject"] = subject[:300]
    msg["From"] = "MeetingMind AI <noreply@meetingmind.local>"
    recipients = " ".join((draft.recipients or "").splitlines()).strip()
    if recipients:
        msg["To"] = recipients
    msg["Date"] = format_datetime(draft.created_at or utc_now())
    msg["X-Unsent"] = "1"
    plain_body = draft.body_markdown or ""
    msg.set_content(plain_body, charset="utf-8")
    body_html = MarkdownIt("js-default").disable("image").render(plain_body)
    html_wrap = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        '<body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;'
        'line-height:1.65;color:#1e293b;max-width:760px;margin:0 auto;padding:16px;">'
        f"{body_html}</body></html>"
    )
    msg.add_alternative(html_wrap, subtype="html", charset="utf-8")

    ascii_name = f"meeting_{meeting_id}_draft_{draft_id}.eml"
    return Response(
        content=msg.as_bytes(),
        media_type="message/rfc822",
        headers={
            "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(ascii_name)}',
        },
    )


@router.post("/meetings/{meeting_id}/email-drafts/{draft_id}/send")
def send_email_draft_smtp(
    meeting_id: int,
    draft_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Send an email draft via configured SMTP server (supports SSL 465 and STARTTLS 587)."""
    from app.core.config import get_runtime_settings

    draft = (
        db.query(EmailDraft)
        .filter(EmailDraft.id == draft_id, EmailDraft.meeting_id == meeting_id)
        .first()
    )
    if not draft:
        raise HTTPException(status_code=404, detail=f"未找到会议 #{meeting_id} 下的邮件草稿 #{draft_id}")

    recipients_list = [
        addr.strip()
        for addr in (draft.recipients or "").replace(";", ",").replace("，", ",").split(",")
        if addr.strip() and "@" in addr
    ]
    if not recipients_list:
        raise HTTPException(status_code=400, detail="收件人邮箱为空或格式无效，请先填写至少一个有效邮箱地址")

    runtime = get_runtime_settings(db)
    smtp_host = (runtime.get("smtp_host") or "").strip()
    smtp_port_str = (runtime.get("smtp_port") or "465").strip()
    smtp_user = (runtime.get("smtp_username") or "").strip()
    smtp_pass = (runtime.get("smtp_password") or "").strip()
    smtp_from = (runtime.get("smtp_from") or smtp_user).strip()
    use_tls = (runtime.get("smtp_use_tls") or "true").strip().lower() in {"1", "true", "yes", "on"}

    if not smtp_host or not smtp_user or not smtp_pass:
        raise HTTPException(
            status_code=400,
            detail="尚未配置 SMTP 发信服务器，请在「后台管理 → 系统设置」中填写 SMTP 主机、账号和授权码后重试",
        )
    try:
        smtp_port = int(smtp_port_str)
    except ValueError:
        smtp_port = 465

    msg = EmailMessage()
    msg["Subject"] = " ".join((draft.subject or "Meeting Follow-Up").splitlines()).strip()[:300]
    msg["From"] = smtp_from
    msg["To"] = ", ".join(recipients_list)
    msg["Date"] = format_datetime(utc_now())
    plain_body = draft.body_markdown or ""
    msg.set_content(plain_body, charset="utf-8")
    body_html = MarkdownIt("js-default").disable("image").render(plain_body)
    msg.add_alternative(
        f'<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="font-family:sans-serif;line-height:1.65;">{body_html}</body></html>',
        subtype="html",
        charset="utf-8",
    )

    try:
        context = ssl.create_default_context()
        if smtp_port == 465 and use_tls:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15, context=context) as server:
                server.login(smtp_user, smtp_pass)
                server.send_message(msg, from_addr=smtp_from, to_addrs=recipients_list)
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                if use_tls:
                    server.starttls(context=context)
                server.login(smtp_user, smtp_pass)
                server.send_message(msg, from_addr=smtp_from, to_addrs=recipients_list)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"SMTP 邮件发送失败：{exc}") from exc

    draft.status = "sent"
    db.add(
        AgentRunLog(
            meeting_id=meeting_id,
            task_type="send_email",
            status="completed",
            input_summary=f"发送会议邮件至 {len(recipients_list)} 位收件人",
            output_summary=f"已成功发送《{draft.subject[:80]}》",
            tool_traces_json=json.dumps(
                [{"step": 1, "tool": "smtp_send", "status": "completed", "summary": f"发送至 {', '.join(recipients_list[:5])}"}],
                ensure_ascii=False,
            ),
            created_at=utc_now(),
        )
    )
    db.commit()
    db.refresh(draft)
    return {
        "ok": True,
        "sent": True,
        "status": "sent",
        "draft": EmailDraftRead.model_validate(draft),
        "recipients": recipients_list,
        "message": f"邮件已成功发送给 {len(recipients_list)} 位收件人",
    }


# ---------------------------------------------------------------------------
# Agent Run Logs & Prompt Library Inspection
# ---------------------------------------------------------------------------
@router.post("/meetings/{meeting_id}/autonomous-run", response_model=AutonomousAgentResponse)
def run_autonomous_agent_api(
    meeting_id: int,
    payload: AutonomousAgentRequest,
    db: Session = Depends(get_db),
) -> AutonomousAgentResponse:
    try:
        res = agent_service.run_autonomous_meeting_agent(
            db,
            meeting_id=meeting_id,
            instruction=payload.instruction,
            max_steps=payload.max_steps,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AutonomousAgentResponse(
        meeting_id=res["meeting_id"],
        instruction=res["instruction"],
        mode=res["mode"],
        executed_tools=res["executed_tools"],
        answer=res["answer"],
        artifacts=res["artifacts"],
        tool_traces=res["tool_traces"],
        run_log=AgentRunLogRead.model_validate(res["run_log"]) if res.get("run_log") else None,
    )


@router.post("/meetings/{meeting_id}/autonomous-run/stream")
async def stream_autonomous_agent_api(
    meeting_id: int,
    payload: AutonomousAgentRequest,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """SSE streaming autonomous 9-tool meeting agent emitting live per-tool progress traces."""
    meeting = await anyio.to_thread.run_sync(db.get, Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def _on_step(step_index: int, trace: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, ("step", {"step_index": step_index, "trace": trace}))

    def _worker() -> None:
        try:
            res = agent_service.run_autonomous_meeting_agent(
                db,
                meeting_id=meeting_id,
                instruction=payload.instruction,
                max_steps=payload.max_steps,
                on_step=_on_step,
            )
            result_payload = AutonomousAgentResponse(
                meeting_id=res["meeting_id"],
                instruction=res["instruction"],
                mode=res["mode"],
                executed_tools=res["executed_tools"],
                answer=res["answer"],
                artifacts=res["artifacts"],
                tool_traces=res["tool_traces"],
                run_log=AgentRunLogRead.model_validate(res["run_log"]) if res.get("run_log") else None,
            ).model_dump(mode="json")
            loop.call_soon_threadsafe(queue.put_nowait, ("result", result_payload))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "completed"}))
        except LookupError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 404, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except ValueError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 400, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 500, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))

    async def event_generator():
        worker_task = asyncio.create_task(anyio.to_thread.run_sync(_worker))
        try:
            while True:
                evt_name, evt_data = await queue.get()
                yield _format_sse(evt_name, evt_data)
                if evt_name == "done":
                    break
        finally:
            await worker_task

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/chat", response_model=AgentChatResponse)
def agent_chat_endpoint(
    payload: AgentChatRequest,
    db: Session = Depends(get_db),
) -> AgentChatResponse:
    """Standalone multi-turn conversational & task-executing Agent (global workspace or meeting-scoped)."""
    try:
        res = agent_service.run_conversational_agent(
            db,
            message=payload.message,
            meeting_id=payload.meeting_id,
            history=payload.history,
            max_steps=payload.max_steps,
            allow_actions=payload.allow_actions,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AgentChatResponse(
        meeting_id=res["meeting_id"],
        resolved_meeting_id=res["resolved_meeting_id"],
        resolved_meeting_title=res["resolved_meeting_title"],
        message=res["message"],
        mode=res["mode"],
        executed_tools=res["executed_tools"],
        answer=res["answer"],
        artifacts=res["artifacts"],
        tool_traces=res["tool_traces"],
        mutated=res["mutated"],
        run_log=AgentRunLogRead.model_validate(res["run_log"]) if res.get("run_log") else None,
    )


@router.post("/chat/stream")
async def agent_chat_stream_endpoint(
    payload: AgentChatRequest,
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """SSE streaming endpoint for standalone conversational Agent emitting live step progress & final result."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

    def _on_step(step_index: int, trace: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(
            queue.put_nowait,
            ("step", {"step_index": step_index, "trace": trace}),
        )

    def _worker() -> None:
        try:
            res = agent_service.run_conversational_agent(
                db,
                message=payload.message,
                meeting_id=payload.meeting_id,
                history=payload.history,
                max_steps=payload.max_steps,
                allow_actions=payload.allow_actions,
                on_step=_on_step,
            )
            result_payload = AgentChatResponse(
                meeting_id=res["meeting_id"],
                resolved_meeting_id=res["resolved_meeting_id"],
                resolved_meeting_title=res["resolved_meeting_title"],
                message=res["message"],
                mode=res["mode"],
                executed_tools=res["executed_tools"],
                answer=res["answer"],
                artifacts=res["artifacts"],
                tool_traces=res["tool_traces"],
                mutated=res["mutated"],
                run_log=AgentRunLogRead.model_validate(res["run_log"]) if res.get("run_log") else None,
            ).model_dump(mode="json")
            loop.call_soon_threadsafe(queue.put_nowait, ("result", result_payload))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "completed"}))
        except LookupError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 404, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except ValueError as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 400, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            loop.call_soon_threadsafe(queue.put_nowait, ("error", {"status_code": 500, "detail": str(exc)}))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", {"status": "error"}))

    async def event_generator():
        worker_task = asyncio.create_task(anyio.to_thread.run_sync(_worker))
        try:
            while True:
                evt_name, evt_data = await queue.get()
                yield _format_sse(evt_name, evt_data)
                if evt_name == "done":
                    break
        finally:
            await worker_task

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/meetings/{meeting_id}/runs", response_model=list[AgentRunLogRead])
def list_agent_runs(
    meeting_id: int, db: Session = Depends(get_db)
) -> list[AgentRunLogRead]:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail=f"会议 #{meeting_id} 不存在")
    rows = (
        db.query(AgentRunLog)
        .filter(AgentRunLog.meeting_id == meeting_id)
        .order_by(AgentRunLog.created_at.desc(), AgentRunLog.id.desc())
        .all()
    )
    return [AgentRunLogRead.model_validate(r) for r in rows]


@router.get("/prompts")
def get_prompt_templates() -> dict[str, Any]:
    prompts = list_prompts()
    return {
        "total": len(prompts),
        "prompts": prompts,
    }


@router.get("/tools")
def get_registered_agent_tools() -> dict[str, Any]:
    tools = agent_service.get_agent_tool_schemas()
    return {
        "total": len(tools),
        "tools": tools,
    }


@router.get("/sql-examples")
def get_sql_query_examples() -> dict[str, Any]:
    examples = agent_service.get_sql_examples()
    return {
        "total": len(examples),
        "examples": examples,
        "items": examples,
    }


@router.post("/test-connection")
def test_llm_connectivity(
    payload: Optional[TestConnectionRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    req = payload or TestConnectionRequest()
    return agent_service.test_llm_connection(
        db,
        llm_base_url=req.llm_base_url,
        llm_api_key=req.llm_api_key,
        llm_model=req.llm_model,
        target=req.target or "llm",
        embedding_provider=req.embedding_provider,
        embedding_base_url=req.embedding_base_url,
        embedding_api_key=req.embedding_api_key,
        embedding_model=req.embedding_model,
        asr_mode=req.asr_mode,
        asr_app_id=req.asr_app_id,
        asr_base_url=req.asr_base_url,
        asr_api_key=req.asr_api_key,
        asr_model=req.asr_model,
    )

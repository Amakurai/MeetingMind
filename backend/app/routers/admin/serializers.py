"""Shared serializers, query loaders, validators, and labels for admin routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, text
from sqlalchemy.orm import Session, joinedload, selectinload

import app.core.config as app_config
from app.core.config import (
    SETTING_KEYS,
    get_runtime_settings,
    settings,
    update_runtime_settings,
    utc_now,
)
from app.services.asr_service import bundled_model, recognition_target
from app.services.offline_translation import model_path
from app.services.minutes_content import apply_text_revision
from app.services.transcription_service import cleanup_uploaded_audio_file
from app.core.database import get_db
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingRoom,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Organization,
    Participant,
    SystemSetting,
    TranscriptSegment,
)
from app.schemas.api_schemas import (
    ActionItemBatchConfirmRequest,
    ActionItemBatchConfirmResponse,
    ActionItemCreate,
    ActionItemRead,
    ActionItemUpdate,
    AdminAnalyticsRead,
    AgentRunLogRead,
    AgentRunTypeCountItem,
    DashboardStatsRead,
    DemoResetResponse,
    HealthResponse,
    MeetingCreate,
    MeetingDetailRead,
    MeetingParticipantInput,
    MeetingParticipantRead,
    MeetingRead,
    MeetingRoomCreate,
    MeetingRoomRead,
    MeetingRoomUpdate,
    MeetingUpdate,
    MinutesDocumentCreate,
    MinutesDocumentRead,
    MinutesDocumentUpdate,
    OrgActivityItem,
    OrganizationCreate,
    OrganizationRead,
    OrganizationUpdate,
    ParticipantCreate,
    ParticipantRead,
    ParticipantUpdate,
    PriorityCountItem,
    RoomUtilizationItem,
    SceneCountItem,
    StatusCountItem,
    SystemSettingsRead,
    SystemSettingsUpdate,
)


class ExtendedHealthResponse(HealthResponse):
    """Health response extending HealthResponse with desktop packaging & database dialect metadata."""

    desktop_mode: bool = False
    data_dir: str = ""
    db_size_bytes: int = 0
    db_dialect: str = "sqlite"
    app_version: str = ""


def _invalidate_rag_cache() -> None:
    """Safely notify RAG service that indexed entities (participants/minutes/orgs) changed."""
    try:
        from app.services.rag_service import invalidate_rag_cache

        invalidate_rag_cache()
        return
    except Exception:
        pass
    try:
        from app.services.rag_service import invalidate_index

        invalidate_index()
    except Exception:
        pass


def _get_active_db_size_bytes(db: Session) -> int:
    """Return active database size in bytes (supports both SQLite files and MySQL schemas)."""
    try:
        bind = db.get_bind()
        dialect_name = str(bind.dialect.name).lower() if bind is not None else ""
        if "mysql" in dialect_name:
            val = db.execute(
                text(
                    "SELECT COALESCE(SUM(data_length + index_length), 0) "
                    "FROM information_schema.tables WHERE table_schema = DATABASE()"
                )
            ).scalar()
            return int(val or 0)
        db_name = getattr(getattr(bind, "url", None), "database", None)
        if db_name and db_name != ":memory:":
            candidate = Path(db_name)
            if candidate.is_file():
                return int(candidate.stat().st_size)
    except Exception:
        pass
    try:
        fallback = app_config.DATABASE_PATH
        if fallback.is_file():
            return int(fallback.stat().st_size)
    except Exception:
        pass
    return 0


def _record_admin_audit(db: Session, action: str, summary: str, detail: dict[str, Any] | None = None) -> None:
    """Persist an admin CRUD audit entry into AgentRunLog without failing the main operation."""
    try:
        db.add(
            AgentRunLog(
                meeting_id=None,
                task_type="admin_audit",
                status="completed",
                input_summary=action[:300],
                output_summary=summary[:500],
                tool_traces_json=json.dumps(
                    [{"step": 1, "tool": action, "status": "completed", "summary": summary, "detail": detail or {}}],
                    ensure_ascii=False,
                ),
                created_at=utc_now(),
            )
        )
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Serialization Helpers
# ---------------------------------------------------------------------------
def _serialize_room(room: MeetingRoom) -> MeetingRoomRead:
    data = MeetingRoomRead.model_validate(room)
    data.organization_name = room.organization.name if room.organization else None
    return data


def _serialize_participant(participant: Participant) -> ParticipantRead:
    data = ParticipantRead.model_validate(participant)
    data.organization_name = participant.organization.name if participant.organization else None
    return data


def _serialize_minutes(doc: MinutesDocument) -> MinutesDocumentRead:
    data = MinutesDocumentRead.model_validate(doc)
    data.meeting_title = doc.meeting.title if doc.meeting else None
    return data


def _serialize_action_item(item: ActionItem) -> ActionItemRead:
    data = ActionItemRead.model_validate(item)
    data.meeting_title = item.meeting.title if item.meeting else None
    return data


def _serialize_meeting(
    meeting: Meeting,
    *,
    transcript_count: Optional[int] = None,
    action_item_count: Optional[int] = None,
    has_minutes: Optional[bool] = None,
) -> MeetingRead:
    participant_reads = []
    for link in meeting.participant_links:
        p_read = _serialize_participant(link.participant) if link.participant else None
        participant_reads.append(
            MeetingParticipantRead(
                id=link.id,
                meeting_id=link.meeting_id,
                participant_id=link.participant_id,
                attendance_role=link.attendance_role,
                participant=p_read,
            )
        )
    return MeetingRead(
        id=meeting.id,
        title=meeting.title,
        scene_type=meeting.scene_type,
        status=meeting.status,
        language=meeting.language,
        target_language=meeting.target_language,
        organization_id=meeting.organization_id,
        room_id=meeting.room_id,
        template_id=meeting.template_id,
        host_id=meeting.host_id,
        audio_file_path=meeting.audio_file_path,
        audio_duration_sec=meeting.audio_duration_sec,
        scheduled_start=meeting.scheduled_start,
        duration_min=int(getattr(meeting, "duration_min", None) or 60),
        created_at=meeting.created_at,
        updated_at=meeting.updated_at,
        organization_name=meeting.organization.name if meeting.organization else None,
        room_name=meeting.room.name if meeting.room else None,
        template_name=meeting.template.name if meeting.template else None,
        host_name=meeting.host.name if meeting.host else None,
        transcript_count=(
            transcript_count if transcript_count is not None else len(meeting.transcripts)
        ),
        action_item_count=(
            action_item_count if action_item_count is not None else len(meeting.action_items)
        ),
        has_minutes=(has_minutes if has_minutes is not None else meeting.minutes is not None),
        participants=participant_reads,
    )


def _serialize_meeting_detail(meeting: Meeting) -> MeetingDetailRead:
    base = _serialize_meeting(meeting)
    return MeetingDetailRead(
        **base.model_dump(),
        organization=OrganizationRead.model_validate(meeting.organization)
        if meeting.organization
        else None,
        room=_serialize_room(meeting.room) if meeting.room else None,
        template=meeting.template,
        host=_serialize_participant(meeting.host) if meeting.host else None,
        transcripts=sorted(meeting.transcripts, key=lambda s: (s.seq_no, s.start_time)),
        minutes=_serialize_minutes(meeting.minutes) if meeting.minutes else None,
        action_items=[_serialize_action_item(a) for a in meeting.action_items],
        agent_runs=sorted(meeting.agent_runs, key=lambda r: r.created_at, reverse=True),
        email_drafts=sorted(meeting.email_drafts, key=lambda e: e.created_at, reverse=True),
    )


def _load_meeting_query(db: Session):
    """Load full meeting detail using selectinload for collections (avoids 5-way Cartesian product)."""
    return db.query(Meeting).options(
        joinedload(Meeting.organization),
        joinedload(Meeting.room).joinedload(MeetingRoom.organization),
        joinedload(Meeting.template),
        joinedload(Meeting.host).joinedload(Participant.organization),
        joinedload(Meeting.minutes),
        selectinload(Meeting.participant_links)
        .joinedload(MeetingParticipant.participant)
        .joinedload(Participant.organization),
        selectinload(Meeting.transcripts),
        selectinload(Meeting.action_items),
        selectinload(Meeting.agent_runs),
        selectinload(Meeting.email_drafts),
    )


def _load_meeting_summary_query(db: Session):
    """Lightweight meeting query for list/dashboard views (skips loading full transcripts/runs/drafts)."""
    return db.query(Meeting).options(
        joinedload(Meeting.organization),
        joinedload(Meeting.room),
        joinedload(Meeting.template),
        joinedload(Meeting.host),
        selectinload(Meeting.participant_links)
        .joinedload(MeetingParticipant.participant)
        .joinedload(Participant.organization),
    )


def _serialize_meetings_summary(db: Session, meetings: list[Meeting]) -> list[MeetingRead]:
    """Serialize meeting summaries with batched SQL COUNT aggregates instead of hydrating collections."""
    if not meetings:
        return []
    meeting_ids = [m.id for m in meetings]
    transcript_counts = dict(
        db.query(TranscriptSegment.meeting_id, func.count(TranscriptSegment.id))
        .filter(TranscriptSegment.meeting_id.in_(meeting_ids))
        .group_by(TranscriptSegment.meeting_id)
        .all()
    )
    action_counts = dict(
        db.query(ActionItem.meeting_id, func.count(ActionItem.id))
        .filter(ActionItem.meeting_id.in_(meeting_ids))
        .group_by(ActionItem.meeting_id)
        .all()
    )
    minutes_meeting_ids = {
        row[0]
        for row in db.query(MinutesDocument.meeting_id)
        .filter(MinutesDocument.meeting_id.in_(meeting_ids))
        .all()
    }
    return [
        _serialize_meeting(
            m,
            transcript_count=int(transcript_counts.get(m.id, 0)),
            action_item_count=int(action_counts.get(m.id, 0)),
            has_minutes=m.id in minutes_meeting_ids,
        )
        for m in meetings
    ]


def _sync_meeting_participants(
    db: Session,
    meeting: Meeting,
    participant_ids: Optional[list[int]],
    participants_input: Optional[list[MeetingParticipantInput]],
) -> None:
    if participants_input is None and participant_ids is None:
        return

    desired: dict[int, str] = {}
    if participants_input is not None:
        for item in participants_input:
            desired[item.participant_id] = item.attendance_role or "attendee"
    elif participant_ids is not None:
        for pid in participant_ids:
            role = "host" if meeting.host_id and pid == meeting.host_id else "attendee"
            desired[pid] = role

    if meeting.host_id and meeting.host_id not in desired and desired:
        desired[meeting.host_id] = "host"

    db.query(MeetingParticipant).filter(MeetingParticipant.meeting_id == meeting.id).delete()
    db.flush()

    if not desired:
        return

    valid_ids = {
        row[0]
        for row in db.query(Participant.id).filter(Participant.id.in_(list(desired.keys()))).all()
    }
    for pid, role in desired.items():
        if pid in valid_ids:
            db.add(
                MeetingParticipant(
                    meeting_id=meeting.id,
                    participant_id=pid,
                    attendance_role=role,
                )
            )


def _build_settings_response(raw: dict[str, str]) -> SystemSettingsRead:
    extra = {k: v for k, v in raw.items() if k not in SETTING_KEYS}
    smtp_host = raw.get("smtp_host", "").strip()
    smtp_user = raw.get("smtp_username", "").strip()
    smtp_pass = raw.get("smtp_password", "").strip()
    return SystemSettingsRead(
        # Keys & passwords are write-only. UI clients use has_* for their placeholders.
        llm_base_url=raw.get("llm_base_url", "https://api.openai.com/v1"),
        llm_model=raw.get("llm_model", "gpt-4o-mini"),
        embedding_provider=raw.get("embedding_provider", "auto") or "auto",
        embedding_base_url=raw.get("embedding_base_url", ""),
        embedding_model=raw.get("embedding_model", "gemini-embedding-001"),
        rerank_base_url=raw.get("rerank_base_url", ""),
        rerank_model=raw.get("rerank_model", "BAAI/bge-reranker-v2-m3"),
        asr_mode=raw.get("asr_mode", "local"),
        asr_app_id=raw.get("asr_app_id", ""),
        has_offline_model=bundled_model() is not None,
        offline_translation_pairs=[
            f"{src}-{dst}" for src, dst in (("zh", "en"), ("en", "zh")) if model_path(src, dst)
        ],
        asr_target=recognition_target(raw),
        asr_base_url=raw.get("asr_base_url", "https://api.openai.com/v1"),
        asr_model=raw.get("asr_model", "whisper-1"),
        tts_voice=raw.get("tts_voice", "zh-CN-XiaoxiaoNeural") or "zh-CN-XiaoxiaoNeural",
        smtp_host=smtp_host,
        smtp_port=raw.get("smtp_port", "465") or "465",
        smtp_username=smtp_user,
        smtp_from=raw.get("smtp_from", ""),
        smtp_use_tls=raw.get("smtp_use_tls", "true") or "true",
        default_language=raw.get("default_language", "zh"),
        default_target_language=raw.get("default_target_language", "en"),
        has_llm_api_key=bool(raw.get("llm_api_key", "").strip()),
        has_embedding_api_key=bool(raw.get("embedding_api_key", "").strip()),
        has_rerank_api_key=bool(raw.get("rerank_api_key", "").strip()),
        has_asr_api_key=bool(raw.get("asr_api_key", "").strip()),
        has_smtp_password=bool(smtp_pass),
        has_smtp_configured=bool(smtp_host and smtp_user and smtp_pass),
        extra=extra,
    )



SCENE_LABELS: dict[str, str] = {
    "meeting": "企业会议",
    "classroom": "课程培训",
    "interview": "客户/招聘访谈",
}

MEETING_STATUS_LABELS: dict[str, str] = {
    "scheduled": "已排期",
    "in_progress": "进行中",
    "completed": "已完成",
    "archived": "已归档",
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



def _validate_org_parent(db: Session, org_id: Optional[int], parent_id: Optional[int]) -> None:
    """Validate that parent_id exists and introduces no ancestor cycle (A -> B -> ... -> A)."""
    if parent_id is None:
        return
    if org_id is not None and parent_id == org_id:
        raise HTTPException(status_code=400, detail="组织不能将自身设为上级组织")
    parent = db.get(Organization, parent_id)
    if parent is None:
        raise HTTPException(status_code=400, detail=f"上级组织 ID={parent_id} 不存在")
    if org_id is None:
        return
    visited: set[int] = {org_id}
    curr: Optional[Organization] = parent
    while curr is not None:
        if curr.id in visited:
            raise HTTPException(
                status_code=400,
                detail="不能将下级子组织设为上级组织（存在组织层级循环引用）",
            )
        visited.add(curr.id)
        curr = db.get(Organization, curr.parent_id) if curr.parent_id is not None else None


def _normalize_dt_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _find_room_schedule_conflict(
    db: Session,
    *,
    room_id: Optional[int],
    scheduled_start: Optional[datetime],
    duration_sec: float = 3600.0,
    exclude_meeting_id: Optional[int] = None,
) -> Optional[Meeting]:
    """Return the first active overlapping meeting in the same room within [start, start + duration]."""
    if room_id is None or scheduled_start is None:
        return None
    start = _normalize_dt_naive(scheduled_start)
    slot_sec = max(float(duration_sec or 0.0), 300.0)
    end = start + timedelta(seconds=slot_sec)

    query = db.query(Meeting).filter(
        Meeting.room_id == room_id,
        Meeting.scheduled_start.isnot(None),
        Meeting.status.in_(("scheduled", "in_progress")),
    )
    if exclude_meeting_id is not None:
        query = query.filter(Meeting.id != exclude_meeting_id)

    for other in query.order_by(Meeting.scheduled_start.asc()).all():
        if other.scheduled_start is None:
            continue
        other_start = _normalize_dt_naive(other.scheduled_start)
        other_dur = max(float((getattr(other, "duration_min", None) or 60) * 60), float(other.audio_duration_sec or 0.0))
        other_end = other_start + timedelta(seconds=other_dur)
        if other_start < end and start < other_end:
            return other
    return None



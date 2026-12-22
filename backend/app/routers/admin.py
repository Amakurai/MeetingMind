"""Admin, Meetings, Action Items, Dashboard, Health & System Settings REST API router."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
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

router = APIRouter(tags=["admin"])


class ExtendedHealthResponse(HealthResponse):
    """Health response extending HealthResponse with desktop packaging metadata."""

    desktop_mode: bool = False
    data_dir: str = ""
    db_size_bytes: int = 0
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
    """Return active SQLite database file size in bytes (0 if in-memory or missing)."""
    try:
        bind = db.get_bind()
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
    return SystemSettingsRead(
        # Keys are write-only. UI clients use has_* for their placeholders.
        llm_base_url=raw.get("llm_base_url", "https://api.openai.com/v1"),
        llm_model=raw.get("llm_model", "gpt-4o-mini"),
        embedding_base_url=raw.get("embedding_base_url", ""),
        embedding_model=raw.get("embedding_model", "text-embedding-3-small"),
        asr_mode=raw.get("asr_mode", "local"),
        has_offline_model=bundled_model() is not None,
        offline_translation_pairs=[
            f"{src}-{dst}" for src, dst in (("zh", "en"), ("en", "zh")) if model_path(src, dst)
        ],
        asr_target=recognition_target(raw),
        asr_base_url=raw.get("asr_base_url", "https://api.openai.com/v1"),
        asr_model=raw.get("asr_model", "whisper-1"),
        default_language=raw.get("default_language", "zh"),
        default_target_language=raw.get("default_target_language", "en"),
        has_llm_api_key=bool(raw.get("llm_api_key", "").strip()),
        has_embedding_api_key=bool(raw.get("embedding_api_key", "").strip()),
        has_asr_api_key=bool(raw.get("asr_api_key", "").strip()),
        extra=extra,
    )


# ---------------------------------------------------------------------------
# Health, Dashboard, Analytics & Demo Reset
# ---------------------------------------------------------------------------
SCENE_LABELS: dict[str, str] = {
    "meeting": "企业会议",
    "classroom": "高校课堂",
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


@router.get("/api/health", response_model=ExtendedHealthResponse)
def health_check(request: Request, db: Session = Depends(get_db)) -> ExtendedHealthResponse:
    db.execute(text("SELECT 1"))
    loaded_routers = getattr(request.app.state, "loaded_routers", ["admin"])
    runtime = get_runtime_settings(db)
    has_key = bool(runtime.get("llm_api_key", "").strip())
    llm_mode = "configured" if has_key else "offline_fallback"
    llm_model = (
        runtime.get("llm_model", settings.llm_model)
        if has_key
        else "MeetingMind Local NLP Engine"
    )
    return ExtendedHealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=settings.app_version,
        app_version=settings.app_version,
        desktop_mode=settings.desktop_mode,
        data_dir=str(app_config.DATA_DIR),
        db_size_bytes=_get_active_db_size_bytes(db),
        port=settings.backend_port,
        frontend_port=settings.frontend_port,
        environment=settings.environment,
        llm_mode=llm_mode,
        llm_model=llm_model,
        asr_mode=runtime.get("asr_mode", settings.asr_mode) or "local",
        database="connected",
        loaded_routers=list(loaded_routers),
        timestamp=utc_now(),
    )


@router.get("/api/admin/analytics", response_model=AdminAnalyticsRead)
def get_admin_analytics(db: Session = Depends(get_db)) -> AdminAnalyticsRead:
    scene_counts = {
        sc: int(cnt)
        for sc, cnt in db.query(Meeting.scene_type, func.count(Meeting.id))
        .group_by(Meeting.scene_type)
        .all()
    }
    scene_order = ["meeting", "classroom", "interview"]
    extra_scenes = sorted(k for k in scene_counts if k not in scene_order)
    meetings_by_scene = [
        SceneCountItem(
            scene_type=sc,
            label=SCENE_LABELS.get(sc, sc),
            count=scene_counts.get(sc, 0),
        )
        for sc in (*scene_order, *extra_scenes)
        if scene_counts.get(sc, 0) > 0 or sc in scene_order
    ]

    m_status_counts = {
        st: int(cnt)
        for st, cnt in db.query(Meeting.status, func.count(Meeting.id))
        .group_by(Meeting.status)
        .all()
    }
    m_status_order = ["scheduled", "in_progress", "completed", "archived"]
    extra_m_status = sorted(k for k in m_status_counts if k not in m_status_order)
    meetings_by_status = [
        StatusCountItem(
            status=st,
            label=MEETING_STATUS_LABELS.get(st, st),
            count=m_status_counts.get(st, 0),
        )
        for st in (*m_status_order, *extra_m_status)
        if m_status_counts.get(st, 0) > 0 or st in m_status_order
    ]

    a_status_counts = {
        st: int(cnt)
        for st, cnt in db.query(ActionItem.status, func.count(ActionItem.id))
        .group_by(ActionItem.status)
        .all()
    }
    a_status_order = ["pending_confirm", "confirmed", "in_progress", "completed", "cancelled"]
    extra_a_status = sorted(k for k in a_status_counts if k not in a_status_order)
    action_items_by_status = [
        StatusCountItem(
            status=st,
            label=ACTION_STATUS_LABELS.get(st, st),
            count=a_status_counts.get(st, 0),
        )
        for st in (*a_status_order, *extra_a_status)
        if a_status_counts.get(st, 0) > 0 or st in a_status_order
    ]

    prio_counts = {
        pr: int(cnt)
        for pr, cnt in db.query(ActionItem.priority, func.count(ActionItem.id))
        .group_by(ActionItem.priority)
        .all()
    }
    prio_order = ["urgent", "high", "medium", "low"]
    extra_prio = sorted(k for k in prio_counts if k not in prio_order)
    action_items_by_priority = [
        PriorityCountItem(
            priority=pr,
            label=PRIORITY_LABELS.get(pr, pr),
            count=prio_counts.get(pr, 0),
        )
        for pr in (*prio_order, *extra_prio)
        if prio_counts.get(pr, 0) > 0 or pr in prio_order
    ]

    room_meeting_counts = {
        rid: int(cnt)
        for rid, cnt in db.query(Meeting.room_id, func.count(Meeting.id))
        .filter(Meeting.room_id.isnot(None))
        .group_by(Meeting.room_id)
        .all()
    }
    rooms = db.query(MeetingRoom).all()
    room_utilization = sorted(
        [
            RoomUtilizationItem(
                room_id=r.id,
                room_name=r.name,
                status=r.status,
                capacity=r.capacity,
                meeting_count=room_meeting_counts.get(r.id, 0),
            )
            for r in rooms
        ],
        key=lambda item: (-item.meeting_count, item.room_id),
    )

    org_meeting_counts = {
        oid: int(cnt)
        for oid, cnt in db.query(Meeting.organization_id, func.count(Meeting.id))
        .filter(Meeting.organization_id.isnot(None))
        .group_by(Meeting.organization_id)
        .all()
    }
    org_participant_counts = {
        oid: int(cnt)
        for oid, cnt in db.query(Participant.organization_id, func.count(Participant.id))
        .filter(Participant.organization_id.isnot(None))
        .group_by(Participant.organization_id)
        .all()
    }
    orgs = db.query(Organization).all()
    org_activity = sorted(
        [
            OrgActivityItem(
                organization_id=o.id,
                organization_name=o.name,
                code=o.code,
                meeting_count=org_meeting_counts.get(o.id, 0),
                participant_count=org_participant_counts.get(o.id, 0),
            )
            for o in orgs
        ],
        key=lambda item: (-item.meeting_count, -item.participant_count, item.organization_id),
    )

    agent_run_rows = (
        db.query(AgentRunLog.task_type, func.count(AgentRunLog.id).label("cnt"))
        .group_by(AgentRunLog.task_type)
        .order_by(func.count(AgentRunLog.id).desc(), AgentRunLog.task_type.asc())
        .all()
    )
    agent_runs_by_type = [
        AgentRunTypeCountItem(task_type=tt, count=int(cnt))
        for tt, cnt in agent_run_rows
    ]

    audio_agg = db.query(
        func.coalesce(func.sum(Meeting.audio_duration_sec), 0.0),
        func.coalesce(
            func.sum(
                case(
                    (and_(Meeting.audio_file_path.isnot(None), Meeting.audio_file_path != ""), 1),
                    else_=0,
                )
            ),
            0,
        ),
    ).first()
    total_audio_duration_sec = round(float(audio_agg[0] or 0.0), 2) if audio_agg else 0.0
    meetings_with_audio_count = int(audio_agg[1] or 0) if audio_agg else 0

    transcript_agg = db.query(
        func.count(TranscriptSegment.id),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            TranscriptSegment.translated_text.isnot(None),
                            func.trim(TranscriptSegment.translated_text) != "",
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ),
    ).first()
    total_transcript_segments = int(transcript_agg[0] or 0) if transcript_agg else 0
    bilingual_translated_segments = int(transcript_agg[1] or 0) if transcript_agg else 0

    knowledge_doc_count = int(db.query(func.count(KnowledgeDocument.id)).scalar() or 0)
    glossary_count = int(db.query(func.count(GlossaryTerm.id)).scalar() or 0)

    return AdminAnalyticsRead(
        meetings_by_scene=meetings_by_scene,
        meetings_by_status=meetings_by_status,
        action_items_by_status=action_items_by_status,
        action_items_by_priority=action_items_by_priority,
        room_utilization=room_utilization,
        org_activity=org_activity,
        agent_runs_by_type=agent_runs_by_type,
        total_transcript_segments=total_transcript_segments,
        total_audio_duration_sec=total_audio_duration_sec,
        knowledge_doc_count=knowledge_doc_count,
        glossary_count=glossary_count,
        meetings_with_audio_count=meetings_with_audio_count,
        bilingual_translated_segments=bilingual_translated_segments,
    )


@router.post("/api/admin/demo/reset", response_model=DemoResetResponse)
def reset_demo_database(db: Session = Depends(get_db)) -> DemoResetResponse:
    from app.seed.seed_data import seed_demo_data

    with db.begin():
        # Delete dependents first. SQLite holds its write lock before we collect
        # the exact recording paths belonging to the meetings being removed.
        for model in (
            MinutesVersion,
            ActionItem,
            AgentRunLog,
            EmailDraft,
            TranscriptSegment,
            MeetingParticipant,
            MinutesDocument,
            KnowledgeDocument,
            GlossaryTerm,
        ):
            db.query(model).delete(synchronize_session=False)
        recordings = (
            db.query(Meeting.audio_file_path)
            .filter(Meeting.audio_file_path.is_not(None))
            .distinct()
            .all()
        )
        for model in (Meeting, MeetingTemplate, Participant, MeetingRoom, Organization, SystemSetting):
            db.query(model).delete(synchronize_session=False)
        summary = seed_demo_data(db, force=True, commit=False)

    # A failed reset must leave every user's recording in place.
    for (path,) in recordings:
        cleanup_uploaded_audio_file(path)
    _invalidate_rag_cache()

    # Refresh in-memory hybrid RAG index if knowledge service is present
    try:
        from app.services.rag_service import rebuild_index

        summary["rag_index"] = rebuild_index(db)
    except Exception:
        pass

    return DemoResetResponse(
        reset=True,
        message="演示数据库已安全重置并重新灌入全套多场景示例数据（含预置演示录音）",
        summary=summary,
    )


@router.get("/api/admin/dashboard", response_model=DashboardStatsRead)
def get_admin_dashboard(db: Session = Depends(get_db)) -> DashboardStatsRead:
    organizations_count = int(db.query(func.count(Organization.id)).scalar() or 0)
    room_agg = db.query(
        func.count(MeetingRoom.id),
        func.coalesce(func.sum(case((MeetingRoom.status == "available", 1), else_=0)), 0),
    ).first()
    rooms_count = int(room_agg[0] or 0) if room_agg else 0
    available_rooms_count = int(room_agg[1] or 0) if room_agg else 0

    participants_count = int(db.query(func.count(Participant.id)).scalar() or 0)
    templates_count = int(db.query(func.count(MeetingTemplate.id)).scalar() or 0)
    knowledge_documents_count = int(db.query(func.count(KnowledgeDocument.id)).scalar() or 0)
    glossary_terms_count = int(db.query(func.count(GlossaryTerm.id)).scalar() or 0)
    agent_runs_count = int(db.query(func.count(AgentRunLog.id)).scalar() or 0)

    meetings_by_status = {
        st: int(cnt)
        for st, cnt in db.query(Meeting.status, func.count(Meeting.id))
        .group_by(Meeting.status)
        .all()
    }
    meetings_by_scene = {
        sc: int(cnt)
        for sc, cnt in db.query(Meeting.scene_type, func.count(Meeting.id))
        .group_by(Meeting.scene_type)
        .all()
    }
    meetings_count = sum(meetings_by_status.values())

    minutes_by_status = {
        st: int(cnt)
        for st, cnt in db.query(MinutesDocument.status, func.count(MinutesDocument.id))
        .group_by(MinutesDocument.status)
        .all()
    }
    minutes_count = sum(minutes_by_status.values())

    action_items_by_status = {
        st: int(cnt)
        for st, cnt in db.query(ActionItem.status, func.count(ActionItem.id))
        .group_by(ActionItem.status)
        .all()
    }
    action_items_count = sum(action_items_by_status.values())

    recent_meetings_orm = (
        _load_meeting_summary_query(db)
        .order_by(Meeting.created_at.desc(), Meeting.id.desc())
        .limit(5)
        .all()
    )
    recent_meetings = _serialize_meetings_summary(db, recent_meetings_orm)

    pending_action_rows = (
        db.query(ActionItem)
        .options(joinedload(ActionItem.meeting))
        .filter(ActionItem.status.in_(("pending_confirm", "confirmed", "in_progress")))
        .order_by(ActionItem.created_at.desc(), ActionItem.id.desc())
        .limit(8)
        .all()
    )
    pending_actions = [_serialize_action_item(a) for a in pending_action_rows]

    return DashboardStatsRead(
        organizations_count=organizations_count,
        rooms_count=rooms_count,
        available_rooms_count=available_rooms_count,
        participants_count=participants_count,
        templates_count=templates_count,
        meetings_count=meetings_count,
        meetings_by_status=meetings_by_status,
        meetings_by_scene=meetings_by_scene,
        minutes_count=minutes_count,
        minutes_by_status=minutes_by_status,
        action_items_count=action_items_count,
        action_items_by_status=action_items_by_status,
        knowledge_documents_count=knowledge_documents_count,
        glossary_terms_count=glossary_terms_count,
        agent_runs_count=agent_runs_count,
        recent_meetings=recent_meetings,
        pending_action_items=pending_actions,
    )


# ---------------------------------------------------------------------------
# Organizations CRUD
# ---------------------------------------------------------------------------
@router.get("/api/admin/organizations", response_model=list[OrganizationRead])
def list_organizations(
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[OrganizationRead]:
    query = db.query(Organization)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Organization.name.ilike(like),
                Organization.code.ilike(like),
                Organization.description.ilike(like),
            )
        )
    rows = query.order_by(Organization.id.asc()).all()
    return [OrganizationRead.model_validate(r) for r in rows]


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
    slot_sec = max(float(duration_sec or 0.0), 3600.0)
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
        other_end = other_start + timedelta(seconds=max(float(other.audio_duration_sec or 0.0), 3600.0))
        if other_start < end and start < other_end:
            return other
    return None


@router.post(
    "/api/admin/organizations",
    response_model=OrganizationRead,
    status_code=status.HTTP_201_CREATED,
)
def create_organization(
    payload: OrganizationCreate,
    db: Session = Depends(get_db),
) -> OrganizationRead:
    dup = db.query(Organization).filter(Organization.code == payload.code).first()
    if dup:
        raise HTTPException(status_code=400, detail=f"组织编码 '{payload.code}' 已存在")
    _validate_org_parent(db, org_id=None, parent_id=payload.parent_id)
    org = Organization(**payload.model_dump())
    db.add(org)
    db.commit()
    db.refresh(org)
    return OrganizationRead.model_validate(org)


@router.get("/api/admin/organizations/{org_id}", response_model=OrganizationRead)
def get_organization(org_id: int, db: Session = Depends(get_db)) -> OrganizationRead:
    org = db.get(Organization, org_id)
    if not org:
        raise HTTPException(status_code=404, detail="组织不存在")
    return OrganizationRead.model_validate(org)


@router.put("/api/admin/organizations/{org_id}", response_model=OrganizationRead)
def update_organization(
    org_id: int,
    payload: OrganizationUpdate,
    db: Session = Depends(get_db),
) -> OrganizationRead:
    org = db.get(Organization, org_id)
    if not org:
        raise HTTPException(status_code=404, detail="组织不存在")
    updates = payload.model_dump(exclude_unset=True)
    if "code" in updates and updates["code"] != org.code:
        dup = db.query(Organization).filter(Organization.code == updates["code"]).first()
        if dup:
            raise HTTPException(status_code=400, detail=f"组织编码 '{updates['code']}' 已存在")
    if "parent_id" in updates:
        _validate_org_parent(db, org_id=org_id, parent_id=updates.get("parent_id"))
    for k, v in updates.items():
        setattr(org, k, v)
    org.updated_at = utc_now()
    db.commit()
    db.refresh(org)
    _invalidate_rag_cache()
    return OrganizationRead.model_validate(org)


@router.delete("/api/admin/organizations/{org_id}")
def delete_organization(org_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    org = db.get(Organization, org_id)
    if not org:
        raise HTTPException(status_code=404, detail="组织不存在")
    db.delete(org)
    db.commit()
    _invalidate_rag_cache()
    return {"deleted": True, "id": org_id}


# ---------------------------------------------------------------------------
# Meeting Rooms CRUD
# ---------------------------------------------------------------------------
@router.get("/api/admin/rooms", response_model=list[MeetingRoomRead])
def list_rooms(
    q: Optional[str] = Query(default=None),
    room_status: Optional[str] = Query(default=None, alias="status"),
    organization_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[MeetingRoomRead]:
    query = db.query(MeetingRoom).options(joinedload(MeetingRoom.organization))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                MeetingRoom.name.ilike(like),
                MeetingRoom.location.ilike(like),
                MeetingRoom.equipment.ilike(like),
            )
        )
    if room_status:
        query = query.filter(MeetingRoom.status == room_status)
    if organization_id is not None:
        query = query.filter(MeetingRoom.organization_id == organization_id)
    rows = query.order_by(MeetingRoom.id.asc()).all()
    return [_serialize_room(r) for r in rows]


@router.post(
    "/api/admin/rooms",
    response_model=MeetingRoomRead,
    status_code=status.HTTP_201_CREATED,
)
def create_room(payload: MeetingRoomCreate, db: Session = Depends(get_db)) -> MeetingRoomRead:
    room = MeetingRoom(**payload.model_dump())
    db.add(room)
    db.commit()
    room = (
        db.query(MeetingRoom)
        .options(joinedload(MeetingRoom.organization))
        .filter(MeetingRoom.id == room.id)
        .first()
    )
    return _serialize_room(room)


@router.get("/api/admin/rooms/check-conflict")
def check_room_schedule_conflict(
    room_id: int = Query(...),
    scheduled_start: datetime = Query(...),
    duration_min: int = Query(default=60, ge=15, le=480),
    exclude_meeting_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    conflict = _find_room_schedule_conflict(
        db,
        room_id=room_id,
        scheduled_start=scheduled_start,
        duration_sec=float(duration_min * 60),
        exclude_meeting_id=exclude_meeting_id,
    )
    if conflict is None:
        return {"conflict": False, "conflicting_meeting": None, "message": "该会议室时段可用"}
    return {
        "conflict": True,
        "conflicting_meeting": {
            "id": conflict.id,
            "title": conflict.title,
            "status": conflict.status,
            "scheduled_start": conflict.scheduled_start.isoformat() if conflict.scheduled_start else None,
        },
        "message": f"会议室排期冲突：该时段已安排会议《{conflict.title}》",
    }


@router.get("/api/admin/rooms/{room_id}", response_model=MeetingRoomRead)
def get_room(room_id: int, db: Session = Depends(get_db)) -> MeetingRoomRead:
    room = (
        db.query(MeetingRoom)
        .options(joinedload(MeetingRoom.organization))
        .filter(MeetingRoom.id == room_id)
        .first()
    )
    if not room:
        raise HTTPException(status_code=404, detail="会议室不存在")
    return _serialize_room(room)


@router.put("/api/admin/rooms/{room_id}", response_model=MeetingRoomRead)
def update_room(
    room_id: int,
    payload: MeetingRoomUpdate,
    db: Session = Depends(get_db),
) -> MeetingRoomRead:
    room = db.get(MeetingRoom, room_id)
    if not room:
        raise HTTPException(status_code=404, detail="会议室不存在")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(room, k, v)
    db.commit()
    room = (
        db.query(MeetingRoom)
        .options(joinedload(MeetingRoom.organization))
        .filter(MeetingRoom.id == room_id)
        .first()
    )
    return _serialize_room(room)


@router.delete("/api/admin/rooms/{room_id}")
def delete_room(room_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    room = db.get(MeetingRoom, room_id)
    if not room:
        raise HTTPException(status_code=404, detail="会议室不存在")
    db.delete(room)
    db.commit()
    return {"deleted": True, "id": room_id}


# ---------------------------------------------------------------------------
# Participants CRUD
# ---------------------------------------------------------------------------
@router.get("/api/admin/participants", response_model=list[ParticipantRead])
def list_participants(
    q: Optional[str] = Query(default=None),
    organization_id: Optional[int] = Query(default=None),
    department: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[ParticipantRead]:
    query = db.query(Participant).options(joinedload(Participant.organization))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Participant.name.ilike(like),
                Participant.email.ilike(like),
                Participant.role_title.ilike(like),
                Participant.department.ilike(like),
                Participant.aliases.ilike(like),
                Participant.expertise.ilike(like),
            )
        )
    if organization_id is not None:
        query = query.filter(Participant.organization_id == organization_id)
    if department:
        query = query.filter(Participant.department.ilike(f"%{department.strip()}%"))
    rows = query.order_by(Participant.id.asc()).all()
    return [_serialize_participant(p) for p in rows]


@router.post(
    "/api/admin/participants",
    response_model=ParticipantRead,
    status_code=status.HTTP_201_CREATED,
)
def create_participant(
    payload: ParticipantCreate,
    db: Session = Depends(get_db),
) -> ParticipantRead:
    participant = Participant(**payload.model_dump())
    db.add(participant)
    db.commit()
    _invalidate_rag_cache()
    participant = (
        db.query(Participant)
        .options(joinedload(Participant.organization))
        .filter(Participant.id == participant.id)
        .first()
    )
    return _serialize_participant(participant)


@router.get("/api/admin/participants/{participant_id}", response_model=ParticipantRead)
def get_participant(participant_id: int, db: Session = Depends(get_db)) -> ParticipantRead:
    participant = (
        db.query(Participant)
        .options(joinedload(Participant.organization))
        .filter(Participant.id == participant_id)
        .first()
    )
    if not participant:
        raise HTTPException(status_code=404, detail="参会人不存在")
    return _serialize_participant(participant)


@router.put("/api/admin/participants/{participant_id}", response_model=ParticipantRead)
def update_participant(
    participant_id: int,
    payload: ParticipantUpdate,
    db: Session = Depends(get_db),
) -> ParticipantRead:
    participant = db.get(Participant, participant_id)
    if not participant:
        raise HTTPException(status_code=404, detail="参会人不存在")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(participant, k, v)
    db.commit()
    _invalidate_rag_cache()
    participant = (
        db.query(Participant)
        .options(joinedload(Participant.organization))
        .filter(Participant.id == participant_id)
        .first()
    )
    return _serialize_participant(participant)


@router.delete("/api/admin/participants/{participant_id}")
def delete_participant(participant_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    participant = db.get(Participant, participant_id)
    if not participant:
        raise HTTPException(status_code=404, detail="参会人不存在")
    db.delete(participant)
    db.commit()
    _invalidate_rag_cache()
    return {"deleted": True, "id": participant_id}


# ---------------------------------------------------------------------------
# Meetings CRUD & Detail Aggregation
# ---------------------------------------------------------------------------
@router.get("/api/meetings", response_model=list[MeetingRead])
def list_meetings(
    q: Optional[str] = Query(default=None),
    scene_type: Optional[str] = Query(default=None),
    meeting_status: Optional[str] = Query(default=None, alias="status"),
    organization_id: Optional[int] = Query(default=None),
    room_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[MeetingRead]:
    query = _load_meeting_summary_query(db)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(Meeting.title.ilike(like))
    if scene_type:
        query = query.filter(Meeting.scene_type == scene_type)
    if meeting_status:
        query = query.filter(Meeting.status == meeting_status)
    if organization_id is not None:
        query = query.filter(Meeting.organization_id == organization_id)
    if room_id is not None:
        query = query.filter(Meeting.room_id == room_id)
    rows = query.order_by(Meeting.created_at.desc(), Meeting.id.desc()).all()
    return _serialize_meetings_summary(db, rows)


@router.post(
    "/api/meetings",
    response_model=MeetingRead,
    status_code=status.HTTP_201_CREATED,
)
def create_meeting(payload: MeetingCreate, db: Session = Depends(get_db)) -> MeetingRead:
    data = payload.model_dump(exclude={"participant_ids", "participants", "force_schedule"})
    explicit_start = "scheduled_start" in payload.model_fields_set and data.get("scheduled_start") is not None
    if data.get("scheduled_start") is None:
        data["scheduled_start"] = utc_now()
    if (
        explicit_start
        and not payload.force_schedule
        and data.get("room_id") is not None
        and data.get("status", "scheduled") in {"scheduled", "in_progress"}
    ):
        conflict = _find_room_schedule_conflict(
            db,
            room_id=data.get("room_id"),
            scheduled_start=data.get("scheduled_start"),
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=f"会议室排期冲突：该时段已安排会议《{conflict.title}》（如需强制预约请勾选允许冲突预约或更换时段/会议室）",
            )
    meeting = Meeting(**data)
    db.add(meeting)
    db.flush()

    _sync_meeting_participants(
        db,
        meeting,
        participant_ids=payload.participant_ids,
        participants_input=payload.participants,
    )
    db.commit()

    loaded = _load_meeting_summary_query(db).filter(Meeting.id == meeting.id).first()
    return _serialize_meetings_summary(db, [loaded])[0]


@router.get("/api/meetings/{meeting_id}", response_model=MeetingDetailRead)
def get_meeting_detail(meeting_id: int, db: Session = Depends(get_db)) -> MeetingDetailRead:
    meeting = _load_meeting_query(db).filter(Meeting.id == meeting_id).first()
    if not meeting:
        raise HTTPException(status_code=404, detail="会议不存在")
    return _serialize_meeting_detail(meeting)


@router.put("/api/meetings/{meeting_id}", response_model=MeetingRead)
def update_meeting(
    meeting_id: int,
    payload: MeetingUpdate,
    db: Session = Depends(get_db),
) -> MeetingRead:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议不存在")
    updates = payload.model_dump(
        exclude_unset=True,
        exclude={"participant_ids", "participants", "force_schedule"},
    )
    next_room_id = updates.get("room_id", meeting.room_id)
    next_start = updates.get("scheduled_start", meeting.scheduled_start)
    next_status = updates.get("status", meeting.status)
    schedule_touched = any(k in payload.model_fields_set for k in ("room_id", "scheduled_start"))
    if (
        schedule_touched
        and not payload.force_schedule
        and next_room_id is not None
        and next_start is not None
        and next_status in {"scheduled", "in_progress"}
    ):
        conflict = _find_room_schedule_conflict(
            db,
            room_id=next_room_id,
            scheduled_start=next_start,
            duration_sec=float(updates.get("audio_duration_sec", meeting.audio_duration_sec) or 3600.0),
            exclude_meeting_id=meeting_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=f"会议室排期冲突：该时段已安排会议《{conflict.title}》（如需强制调整请勾选允许冲突或更换时段/会议室）",
            )
    for k, v in updates.items():
        setattr(meeting, k, v)
    meeting.updated_at = utc_now()

    if "participant_ids" in payload.model_fields_set or "participants" in payload.model_fields_set:
        _sync_meeting_participants(
            db,
            meeting,
            participant_ids=payload.participant_ids,
            participants_input=payload.participants,
        )

    db.commit()
    _invalidate_rag_cache()
    loaded = _load_meeting_summary_query(db).filter(Meeting.id == meeting_id).first()
    return _serialize_meetings_summary(db, [loaded])[0]


@router.delete("/api/meetings/{meeting_id}")
def delete_meeting(meeting_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议不存在")
    audio_file_to_cleanup = meeting.audio_file_path
    db.delete(meeting)
    db.commit()
    cleanup_uploaded_audio_file(audio_file_to_cleanup)
    _invalidate_rag_cache()
    return {"deleted": True, "id": meeting_id}


@router.post("/api/meetings/{meeting_id}/participants", response_model=MeetingRead)
def add_meeting_participant(
    meeting_id: int,
    payload: MeetingParticipantInput,
    db: Session = Depends(get_db),
) -> MeetingRead:
    meeting = db.get(Meeting, meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议不存在")
    participant = db.get(Participant, payload.participant_id)
    if not participant:
        raise HTTPException(status_code=404, detail="参会人不存在")
    existing = (
        db.query(MeetingParticipant)
        .filter(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.participant_id == payload.participant_id,
        )
        .first()
    )
    if existing:
        existing.attendance_role = payload.attendance_role
    else:
        db.add(
            MeetingParticipant(
                meeting_id=meeting_id,
                participant_id=payload.participant_id,
                attendance_role=payload.attendance_role,
            )
        )
    db.commit()
    loaded = _load_meeting_summary_query(db).filter(Meeting.id == meeting_id).first()
    return _serialize_meetings_summary(db, [loaded])[0]


@router.delete("/api/meetings/{meeting_id}/participants/{participant_id}")
def remove_meeting_participant(
    meeting_id: int,
    participant_id: int,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    deleted = (
        db.query(MeetingParticipant)
        .filter(
            MeetingParticipant.meeting_id == meeting_id,
            MeetingParticipant.participant_id == participant_id,
        )
        .delete()
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="会议参会关联不存在")
    db.commit()
    return {"deleted": True, "meeting_id": meeting_id, "participant_id": participant_id}


# ---------------------------------------------------------------------------
# Admin Minutes Management CRUD
# ---------------------------------------------------------------------------
@router.get("/api/admin/minutes", response_model=list[MinutesDocumentRead])
def list_admin_minutes(
    q: Optional[str] = Query(default=None),
    doc_status: Optional[str] = Query(default=None, alias="status"),
    meeting_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[MinutesDocumentRead]:
    query = db.query(MinutesDocument).options(joinedload(MinutesDocument.meeting))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                MinutesDocument.title.ilike(like),
                MinutesDocument.summary.ilike(like),
                MinutesDocument.markdown_content.ilike(like),
            )
        )
    if doc_status:
        query = query.filter(MinutesDocument.status == doc_status)
    if meeting_id is not None:
        query = query.filter(MinutesDocument.meeting_id == meeting_id)
    rows = query.order_by(MinutesDocument.updated_at.desc()).all()
    return [_serialize_minutes(d) for d in rows]


@router.post(
    "/api/admin/minutes",
    response_model=MinutesDocumentRead,
    status_code=status.HTTP_201_CREATED,
)
def create_admin_minutes(
    payload: MinutesDocumentCreate,
    db: Session = Depends(get_db),
) -> MinutesDocumentRead:
    meeting = db.get(Meeting, payload.meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="关联会议不存在")
    existing = (
        db.query(MinutesDocument).filter(MinutesDocument.meeting_id == payload.meeting_id).first()
    )
    if existing:
        raise HTTPException(status_code=400, detail="该会议已存在纪要文档，请使用更新接口")

    doc = MinutesDocument(
        meeting_id=payload.meeting_id,
        title=payload.title,
        current_version=1,
        summary=payload.summary,
        sections_json=payload.sections_json,
        decisions_json=payload.decisions_json,
        risks_json=payload.risks_json,
        markdown_content=payload.markdown_content,
        translated_markdown=payload.translated_markdown,
        status=payload.status,
    )
    db.add(doc)
    db.flush()

    db.add(
        MinutesVersion(
            minutes_id=doc.id,
            meeting_id=doc.meeting_id,
            version_number=1,
            title=doc.title,
            summary=doc.summary,
            sections_json=doc.sections_json,
            decisions_json=doc.decisions_json,
            risks_json=doc.risks_json,
            markdown_content=doc.markdown_content,
            change_note=payload.change_note or "初始创建",
            created_by=payload.created_by or "user",
        )
    )
    db.commit()
    _invalidate_rag_cache()
    loaded = (
        db.query(MinutesDocument)
        .options(joinedload(MinutesDocument.meeting))
        .filter(MinutesDocument.id == doc.id)
        .first()
    )
    return _serialize_minutes(loaded)


@router.get("/api/admin/minutes/{minutes_id}", response_model=MinutesDocumentRead)
def get_admin_minutes(minutes_id: int, db: Session = Depends(get_db)) -> MinutesDocumentRead:
    doc = (
        db.query(MinutesDocument)
        .options(joinedload(MinutesDocument.meeting))
        .filter(MinutesDocument.id == minutes_id)
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="纪要文档不存在")
    return _serialize_minutes(doc)


@router.put("/api/admin/minutes/{minutes_id}", response_model=MinutesDocumentRead)
def update_admin_minutes(
    minutes_id: int,
    payload: MinutesDocumentUpdate,
    db: Session = Depends(get_db),
) -> MinutesDocumentRead:
    doc = (
        db.query(MinutesDocument)
        .options(joinedload(MinutesDocument.meeting))
        .filter(MinutesDocument.id == minutes_id)
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="纪要文档不存在")

    try:
        content_changed = apply_text_revision(
            doc, title=payload.title, summary=payload.summary, markdown_content=payload.markdown_content,
            translated_markdown=payload.translated_markdown,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.sections is not None:
        new_val = json.dumps(payload.sections, ensure_ascii=False)
        if new_val != doc.sections_json:
            doc.sections_json = new_val
            content_changed = True
    elif payload.sections_json is not None and payload.sections_json != doc.sections_json:
        doc.sections_json = payload.sections_json
        content_changed = True
    if payload.decisions is not None:
        new_val = json.dumps(payload.decisions, ensure_ascii=False)
        if new_val != doc.decisions_json:
            doc.decisions_json = new_val
            content_changed = True
    elif payload.decisions_json is not None and payload.decisions_json != doc.decisions_json:
        doc.decisions_json = payload.decisions_json
        content_changed = True
    if payload.risks is not None:
        new_val = json.dumps(payload.risks, ensure_ascii=False)
        if new_val != doc.risks_json:
            doc.risks_json = new_val
            content_changed = True
    elif payload.risks_json is not None and payload.risks_json != doc.risks_json:
        doc.risks_json = payload.risks_json
        content_changed = True
    if payload.status is not None:
        doc.status = payload.status

    doc.updated_at = utc_now()
    doc.meeting.updated_at = doc.updated_at
    if content_changed:
        max_ver = (
            db.query(func.max(MinutesVersion.version_number))
            .filter(MinutesVersion.minutes_id == doc.id)
            .scalar()
        )
        next_version = max(doc.current_version or 0, int(max_ver or 0)) + 1
        doc.current_version = next_version
        db.add(
            MinutesVersion(
                minutes_id=doc.id,
                meeting_id=doc.meeting_id,
                version_number=next_version,
                title=doc.title,
                summary=doc.summary,
                sections_json=doc.sections_json,
                decisions_json=doc.decisions_json,
                risks_json=doc.risks_json,
                markdown_content=doc.markdown_content,
                change_note=payload.change_note or "后台编辑更新",
                created_by=payload.created_by or "admin",
            )
        )

    db.commit()
    db.refresh(doc)
    _invalidate_rag_cache()
    return _serialize_minutes(doc)


@router.delete("/api/admin/minutes/{minutes_id}")
def delete_admin_minutes(minutes_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    doc = db.get(MinutesDocument, minutes_id)
    if not doc:
        raise HTTPException(status_code=404, detail="纪要文档不存在")
    db.delete(doc)
    db.commit()
    _invalidate_rag_cache()
    return {"deleted": True, "id": minutes_id}


# ---------------------------------------------------------------------------
# Action Items CRUD + Batch Confirm
# ---------------------------------------------------------------------------
@router.get("/api/action-items", response_model=list[ActionItemRead])
def list_action_items(
    meeting_id: Optional[int] = Query(default=None),
    item_status: Optional[str] = Query(default=None, alias="status"),
    priority: Optional[str] = Query(default=None),
    assignee_name: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[ActionItemRead]:
    query = db.query(ActionItem).options(joinedload(ActionItem.meeting))
    if meeting_id is not None:
        query = query.filter(ActionItem.meeting_id == meeting_id)
    if item_status:
        query = query.filter(ActionItem.status == item_status)
    if priority:
        query = query.filter(ActionItem.priority == priority)
    if assignee_name:
        query = query.filter(ActionItem.assignee_name.ilike(f"%{assignee_name.strip()}%"))
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                ActionItem.title.ilike(like),
                ActionItem.description.ilike(like),
                ActionItem.assignee_name.ilike(like),
            )
        )
    rows = query.order_by(ActionItem.created_at.desc(), ActionItem.id.desc()).all()
    return [_serialize_action_item(a) for a in rows]


@router.post(
    "/api/action-items",
    response_model=ActionItemRead,
    status_code=status.HTTP_201_CREATED,
)
def create_action_item(
    payload: ActionItemCreate,
    db: Session = Depends(get_db),
) -> ActionItemRead:
    meeting = db.get(Meeting, payload.meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="关联会议不存在")

    data = payload.model_dump()
    if data.get("assignee_id") is None and data.get("assignee_name"):
        matched = (
            db.query(Participant)
            .filter(Participant.name == data["assignee_name"].strip())
            .first()
        )
        if matched:
            data["assignee_id"] = matched.id
    if data.get("minutes_id") is None and meeting.minutes is not None:
        data["minutes_id"] = meeting.minutes.id

    item = ActionItem(**data)
    db.add(item)
    db.commit()
    loaded = (
        db.query(ActionItem)
        .options(joinedload(ActionItem.meeting))
        .filter(ActionItem.id == item.id)
        .first()
    )
    return _serialize_action_item(loaded)


@router.post("/api/action-items/batch-confirm", response_model=ActionItemBatchConfirmResponse)
def batch_confirm_action_items(
    payload: ActionItemBatchConfirmRequest,
    db: Session = Depends(get_db),
) -> ActionItemBatchConfirmResponse:
    allowed_statuses = {"pending_confirm", "confirmed", "in_progress", "completed", "cancelled"}
    if payload.status not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的待办状态 '{payload.status}'，允许值: {sorted(allowed_statuses)}",
        )
    items = (
        db.query(ActionItem)
        .options(joinedload(ActionItem.meeting))
        .filter(ActionItem.id.in_(payload.ids))
        .all()
    )
    now = utc_now()
    if payload.pending_only:
        items = [item for item in items if item.status == "pending_confirm"]
    for item in items:
        item.status = payload.status
        item.updated_at = now
    db.commit()
    return ActionItemBatchConfirmResponse(
        updated_count=len(items),
        status=payload.status,
        items=[_serialize_action_item(i) for i in items],
    )


@router.get("/api/action-items/{item_id}", response_model=ActionItemRead)
def get_action_item(item_id: int, db: Session = Depends(get_db)) -> ActionItemRead:
    item = (
        db.query(ActionItem)
        .options(joinedload(ActionItem.meeting))
        .filter(ActionItem.id == item_id)
        .first()
    )
    if not item:
        raise HTTPException(status_code=404, detail="待办事项不存在")
    return _serialize_action_item(item)


@router.put("/api/action-items/{item_id}", response_model=ActionItemRead)
def update_action_item(
    item_id: int,
    payload: ActionItemUpdate,
    db: Session = Depends(get_db),
) -> ActionItemRead:
    item = db.get(ActionItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="待办事项不存在")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(item, k, v)
    item.updated_at = utc_now()
    db.commit()
    loaded = (
        db.query(ActionItem)
        .options(joinedload(ActionItem.meeting))
        .filter(ActionItem.id == item_id)
        .first()
    )
    return _serialize_action_item(loaded)


@router.delete("/api/action-items/{item_id}")
def delete_action_item(item_id: int, db: Session = Depends(get_db)) -> dict[str, object]:
    item = db.get(ActionItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="待办事项不存在")
    db.delete(item)
    db.commit()
    return {"deleted": True, "id": item_id}


# ---------------------------------------------------------------------------
# Global Agent Audit Run Logs
# ---------------------------------------------------------------------------
@router.get("/api/admin/agent-runs", response_model=list[AgentRunLogRead])
def list_admin_agent_runs(
    task_type: Optional[str] = Query(default=None),
    run_status: Optional[str] = Query(default=None, alias="status"),
    meeting_id: Optional[int] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[AgentRunLogRead]:
    query = db.query(AgentRunLog).options(joinedload(AgentRunLog.meeting))
    if task_type:
        query = query.filter(AgentRunLog.task_type == task_type)
    if run_status:
        query = query.filter(AgentRunLog.status == run_status)
    if meeting_id is not None:
        query = query.filter(AgentRunLog.meeting_id == meeting_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                AgentRunLog.task_type.ilike(like),
                AgentRunLog.input_summary.ilike(like),
                AgentRunLog.output_summary.ilike(like),
            )
        )
    rows = (
        query.order_by(AgentRunLog.created_at.desc(), AgentRunLog.id.desc())
        .limit(limit)
        .all()
    )
    results: list[AgentRunLogRead] = []
    for row in rows:
        item = AgentRunLogRead.model_validate(row)
        item.meeting_title = row.meeting.title if row.meeting else None
        results.append(item)
    return results


# ---------------------------------------------------------------------------
# System Settings
# ---------------------------------------------------------------------------
@router.get("/api/admin/settings", response_model=SystemSettingsRead)
def read_system_settings(db: Session = Depends(get_db)) -> SystemSettingsRead:
    return _build_settings_response(get_runtime_settings(db))


@router.put("/api/admin/settings", response_model=SystemSettingsRead)
def save_system_settings(
    payload: SystemSettingsUpdate,
    db: Session = Depends(get_db),
) -> SystemSettingsRead:
    updates = payload.model_dump(exclude_unset=True, exclude={"extra"})
    if payload.extra:
        updates.update(payload.extra)
    runtime = update_runtime_settings(db, updates)
    return _build_settings_response(runtime)

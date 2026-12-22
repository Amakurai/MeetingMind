"""Health, dashboard, analytics, workspace reset, agent run logs, and settings routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
    KnowledgeEmbeddingCache,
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


from app.routers.admin.serializers import (
    ACTION_STATUS_LABELS,
    ExtendedHealthResponse,
    MEETING_STATUS_LABELS,
    PRIORITY_LABELS,
    SCENE_LABELS,
    _build_settings_response,
    _get_active_db_size_bytes,
    _invalidate_rag_cache,
    _load_meeting_summary_query,
    _serialize_action_item,
    _serialize_meetings_summary,
)

router = APIRouter(tags=["admin"])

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
    bind = db.get_bind()
    db_dialect = str(bind.dialect.name).lower() if bind is not None else "sqlite"
    return ExtendedHealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=settings.app_version,
        app_version=settings.app_version,
        desktop_mode=settings.desktop_mode,
        data_dir=str(app_config.DATA_DIR),
        db_size_bytes=_get_active_db_size_bytes(db),
        db_dialect=db_dialect,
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
            KnowledgeEmbeddingCache,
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
        message="工作区已安全重置并重新载入默认示例数据（含配套音频）",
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
# Global Agent Audit Run Logs
# ---------------------------------------------------------------------------
@router.get("/api/admin/agent-runs", response_model=list[AgentRunLogRead])
def list_admin_agent_runs(
    response: Response,
    task_type: Optional[str] = Query(default=None),
    run_status: Optional[str] = Query(default=None, alias="status"),
    meeting_id: Optional[int] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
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
    total = query.count()
    response.headers["X-Total-Count"] = str(total)
    rows = (
        query.order_by(AgentRunLog.created_at.desc(), AgentRunLog.id.desc())
        .offset(offset)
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
    try:
        changed_keys = sorted(k for k, v in updates.items() if v is not None)
        if changed_keys:
            db.add(
                AgentRunLog(
                    meeting_id=None,
                    task_type="admin_audit",
                    status="completed",
                    input_summary="更新系统模型与引擎配置",
                    output_summary=f"变更配置项：{', '.join(changed_keys)}",
                    tool_traces_json=json.dumps(
                        [{"step": 1, "tool": "admin_settings", "status": "completed", "summary": f"更新 {len(changed_keys)} 项配置"}],
                        ensure_ascii=False,
                    ),
                    created_at=utc_now(),
                )
            )
            db.commit()
    except Exception:
        db.rollback()
    return _build_settings_response(runtime)

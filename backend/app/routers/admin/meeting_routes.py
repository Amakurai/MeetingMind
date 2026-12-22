"""Meetings, meeting participants, admin minutes, and action items CRUD routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import csv
import io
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
from app.services.agent_service import _begin_meeting_write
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


from app.routers.admin.serializers import (
    _find_room_schedule_conflict,
    _invalidate_rag_cache,
    _load_meeting_query,
    _load_meeting_summary_query,
    _serialize_action_item,
    _serialize_meeting,
    _serialize_meeting_detail,
    _serialize_meetings_summary,
    _serialize_minutes,
    _sync_meeting_participants,
)

router = APIRouter(tags=["admin"])


def _validate_meeting_refs(db: Session, data: dict[str, Any]) -> None:
    """Reject missing foreign keys with a clear 404 instead of a late integrity error."""
    for field, model, label in (
        ("organization_id", Organization, "组织"),
        ("room_id", MeetingRoom, "会议室"),
        ("template_id", MeetingTemplate, "会议模板"),
        ("host_id", Participant, "主持人"),
    ):
        value = data.get(field)
        if field in data and value is not None and db.get(model, value) is None:
            raise HTTPException(status_code=404, detail=f"关联的{label}不存在（ID={value}）")


# ---------------------------------------------------------------------------
# Meetings CRUD & Detail Aggregation
# ---------------------------------------------------------------------------
@router.get("/api/meetings", response_model=list[MeetingRead])
def list_meetings(
    response: Response,
    q: Optional[str] = Query(default=None),
    scene_type: Optional[str] = Query(default=None),
    meeting_status: Optional[str] = Query(default=None, alias="status"),
    organization_id: Optional[int] = Query(default=None),
    room_id: Optional[int] = Query(default=None),
    limit: Optional[int] = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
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
    total = query.count()
    response.headers["X-Total-Count"] = str(total)
    ordered = query.order_by(Meeting.created_at.desc(), Meeting.id.desc())
    if limit is not None:
        ordered = ordered.offset(offset).limit(limit)
    rows = ordered.all()
    return _serialize_meetings_summary(db, rows)


@router.post(
    "/api/meetings",
    response_model=MeetingRead,
    status_code=status.HTTP_201_CREATED,
)
def create_meeting(payload: MeetingCreate, db: Session = Depends(get_db)) -> MeetingRead:
    data = payload.model_dump(exclude={"participant_ids", "participants", "force_schedule"})
    _validate_meeting_refs(db, data)
    if data.get("scheduled_start") is None:
        data["scheduled_start"] = utc_now()
    if (
        not payload.force_schedule
        and data.get("room_id") is not None
        and data.get("status", "scheduled") in {"scheduled", "in_progress"}
    ):
        conflict = _find_room_schedule_conflict(
            db,
            room_id=data.get("room_id"),
            scheduled_start=data.get("scheduled_start"),
            duration_sec=float((data.get("duration_min") or 60) * 60),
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
    _validate_meeting_refs(db, updates)
    next_room_id = updates.get("room_id", meeting.room_id)
    next_start = updates.get("scheduled_start", meeting.scheduled_start)
    next_status = updates.get("status", meeting.status)
    next_dur_min = updates.get("duration_min", getattr(meeting, "duration_min", 60) or 60)
    schedule_touched = any(
        k in payload.model_fields_set for k in ("room_id", "scheduled_start", "status", "duration_min")
    )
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
            duration_sec=max(float(next_dur_min * 60), float(meeting.audio_duration_sec or 0.0)),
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
    cleanup_uploaded_audio_file(audio_file_to_cleanup, meeting_id=meeting_id)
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

    # Same optimistic-write guard as the workbench endpoint: reject stale editors
    # and serialize version allocation before mutating the document.
    _begin_meeting_write(db, doc.meeting, payload.expected_version)
    draft_base = None
    if payload.draft_base_version is not None and payload.draft_base_version != doc.current_version:
        if payload.expected_version is None or None in (
            payload.title, payload.summary, payload.markdown_content,
        ):
            raise HTTPException(
                status_code=400,
                detail="另存旧草稿需要提供当前版本、标题、摘要及完整正文。",
            )
        draft_base = (
            db.query(MinutesVersion)
            .filter_by(minutes_id=doc.id, version_number=payload.draft_base_version)
            .first()
        )
        if not draft_base:
            raise HTTPException(status_code=400, detail="找不到草稿所依据的历史版本，请核对纪要后再保存。")

    try:
        content_changed = apply_text_revision(
            doc, title=payload.title, summary=payload.summary, markdown_content=payload.markdown_content,
            translated_markdown=payload.translated_markdown, draft_base=draft_base,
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
    response: Response,
    meeting_id: Optional[int] = Query(default=None),
    item_status: Optional[str] = Query(default=None, alias="status"),
    priority: Optional[str] = Query(default=None),
    assignee_name: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    limit: Optional[int] = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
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
    total = query.count()
    response.headers["X-Total-Count"] = str(total)
    ordered = query.order_by(ActionItem.created_at.desc(), ActionItem.id.desc())
    if limit is not None:
        ordered = ordered.offset(offset).limit(limit)
    rows = ordered.all()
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
    if data.get("minutes_id") is not None:
        minutes_doc = db.get(MinutesDocument, data["minutes_id"])
        if minutes_doc is None or minutes_doc.meeting_id != meeting.id:
            raise HTTPException(status_code=400, detail="关联的纪要文档不存在或不属于当前会议")
    if data.get("assignee_id") is not None and db.get(Participant, data["assignee_id"]) is None:
        raise HTTPException(status_code=404, detail=f"关联的负责人不存在（ID={data['assignee_id']}）")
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


@router.get("/api/action-items/export")
def export_action_items_csv(
    meeting_id: Optional[int] = Query(default=None),
    item_status: Optional[str] = Query(default=None, alias="status"),
    priority: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    """Export filtered action items as UTF-8 BOM CSV for Excel/WPS."""
    query = db.query(ActionItem).options(joinedload(ActionItem.meeting))
    if meeting_id is not None:
        query = query.filter(ActionItem.meeting_id == meeting_id)
    if item_status:
        query = query.filter(ActionItem.status == item_status)
    if priority:
        query = query.filter(ActionItem.priority == priority)
    rows = query.order_by(ActionItem.created_at.desc(), ActionItem.id.desc()).all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "待办事项", "关联会议", "负责人", "截止日期", "优先级", "状态", "创建时间"])
    priority_labels = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}
    status_labels = {
        "pending_confirm": "待确认",
        "confirmed": "已确认",
        "in_progress": "进行中",
        "completed": "已完成",
        "cancelled": "已取消",
    }
    for a in rows:
        writer.writerow(
            [
                a.id,
                a.title,
                a.meeting.title if a.meeting else f"会议 #{a.meeting_id}",
                a.assignee_name or "待分配",
                a.due_date or "",
                priority_labels.get(a.priority, a.priority),
                status_labels.get(a.status, a.status),
                a.created_at.isoformat() if a.created_at else "",
            ]
        )
    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="action_items.csv"'},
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
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("assignee_id") is not None and db.get(Participant, updates["assignee_id"]) is None:
        raise HTTPException(status_code=404, detail=f"关联的负责人不存在（ID={updates['assignee_id']}）")
    for k, v in updates.items():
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


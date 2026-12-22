"""Organizations, meeting rooms (with conflict checks), and participants CRUD routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import csv
import io
import json
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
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


from app.routers.admin.serializers import (
    _find_room_schedule_conflict,
    _invalidate_rag_cache,
    _serialize_participant,
    _serialize_room,
    _validate_org_parent,
)

router = APIRouter(tags=["admin"])


def _validate_organization_ref(db: Session, organization_id: Optional[int]) -> None:
    if organization_id is not None and db.get(Organization, organization_id) is None:
        raise HTTPException(status_code=404, detail=f"关联的组织不存在（ID={organization_id}）")


# ---------------------------------------------------------------------------
# Organizations CRUD
# ---------------------------------------------------------------------------
@router.get("/api/admin/organizations", response_model=list[OrganizationRead])
def list_organizations(
    response: Response,
    q: Optional[str] = Query(default=None),
    limit: Optional[int] = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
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
    total = query.count()
    response.headers["X-Total-Count"] = str(total)
    ordered = query.order_by(Organization.id.asc())
    if limit is not None:
        ordered = ordered.offset(offset).limit(limit)
    rows = ordered.all()
    return [OrganizationRead.model_validate(r) for r in rows]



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
    _validate_organization_ref(db, payload.organization_id)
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
    updates = payload.model_dump(exclude_unset=True)
    if "organization_id" in updates:
        _validate_organization_ref(db, updates["organization_id"])
    for k, v in updates.items():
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
    _validate_organization_ref(db, payload.organization_id)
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
    updates = payload.model_dump(exclude_unset=True)
    if "organization_id" in updates:
        _validate_organization_ref(db, updates["organization_id"])
    for k, v in updates.items():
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


@router.post("/api/admin/participants/import-csv")
async def import_participants_csv(
    file: UploadFile = File(...),
    organization_id: Optional[int] = Form(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bulk import participants from CSV (columns: name, email, role_title, department, aliases, expertise)."""
    _validate_organization_ref(db, organization_id)
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传 CSV 文件为空")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("gb18030", errors="replace")
    reader = csv.DictReader(io.StringIO(content))
    existing_keys = {
        ((r[0] or "").strip().lower(), (r[1] or "").strip().lower())
        for r in db.query(Participant.name, Participant.email).all()
    }
    created = 0
    skipped = 0
    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        name = norm.get("name") or norm.get("姓名") or ""
        email = norm.get("email") or norm.get("邮箱") or ""
        if not name or (name.lower(), email.lower()) in existing_keys:
            skipped += 1
            continue
        db.add(
            Participant(
                name=name[:120],
                email=email[:200],
                role_title=(norm.get("role_title") or norm.get("职位") or norm.get("角色") or "")[:120],
                department=(norm.get("department") or norm.get("部门") or "")[:120],
                aliases=norm.get("aliases") or norm.get("别名") or "",
                expertise=norm.get("expertise") or norm.get("专长") or "",
                organization_id=organization_id,
            )
        )
        existing_keys.add((name.lower(), email.lower()))
        created += 1
    db.commit()
    if created:
        _invalidate_rag_cache()
    return {
        "imported": created,
        "created": created,
        "updated": 0,
        "skipped": skipped,
        "total_rows": created + skipped,
    }


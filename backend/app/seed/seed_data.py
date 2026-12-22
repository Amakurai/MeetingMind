"""Idempotent & upgrade-safe initial workspace seed data for MeetingMind."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

import app.core.config as app_config
from app.core.config import utc_now
from app.models.entities import (
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingRoom,
    MeetingTemplate,
    Organization,
    Participant,
)
from app.seed.audio_assets import ensure_sample_wav
from app.seed.reference_catalog import (
    GLOSSARY_SPECS,
    ORGANIZATION_SPECS,
    PARTICIPANT_SPECS,
    ROOM_SPECS,
    TEMPLATE_SPECS,
    build_knowledge_document_specs,
    serialize_template_sections,
)
from app.seed.sample_meetings import seed_sample_meetings


def seed_demo_data(db: Session, force: bool = False, *, commit: bool = True) -> dict[str, Any]:
    """Populate initial example workspace data. Pass commit=False to join caller transaction."""
    had_existing_data = db.query(Organization).count() > 0 or db.query(Meeting).count() > 0
    added = 0
    now = utc_now()

    # 1. Organizations (5)
    orgs: dict[str, Organization] = {}
    for spec in ORGANIZATION_SPECS:
        obj = db.query(Organization).filter(Organization.code == spec["code"]).first()
        if obj is None:
            parent_id = orgs[spec["parent_code"]].id if "parent_code" in spec else None
            obj = Organization(
                code=spec["code"],
                name=spec["name"],
                description=spec["description"],
                parent_id=parent_id,
                created_at=now - timedelta(days=spec["days_ago"]),
                updated_at=now - timedelta(days=spec["updated_days_ago"]),
            )
            db.add(obj)
            db.flush()
            added += 1
        orgs[spec["code"]] = obj

    # 2. Meeting Rooms (6)
    rooms: dict[str, MeetingRoom] = {}
    for spec in ROOM_SPECS:
        obj = db.query(MeetingRoom).filter(MeetingRoom.name == spec["name"]).first()
        if obj is None:
            obj = MeetingRoom(
                name=spec["name"],
                location=spec["location"],
                capacity=spec["capacity"],
                equipment=spec["equipment"],
                status=spec["status"],
                organization_id=orgs[spec["org_code"]].id,
                created_at=now - timedelta(days=spec["days_ago"]),
            )
            db.add(obj)
            db.flush()
            added += 1
        rooms[spec["name"]] = obj

    # 3. Participants (12)
    people: dict[str, Participant] = {}
    for spec in PARTICIPANT_SPECS:
        obj = db.query(Participant).filter(Participant.name == spec["name"]).first()
        if obj is None:
            obj = Participant(
                name=spec["name"],
                email=spec["email"],
                role_title=spec["role_title"],
                department=spec["department"],
                aliases=spec["aliases"],
                expertise=spec["expertise"],
                organization_id=orgs[spec["org_code"]].id,
            )
            db.add(obj)
            db.flush()
            added += 1
        people[spec["key"]] = obj

    # 4. Meeting Templates (6)
    templates: dict[str, MeetingTemplate] = {}
    for spec in TEMPLATE_SPECS:
        obj = db.query(MeetingTemplate).filter(MeetingTemplate.name == spec["name"]).first()
        if obj is None:
            obj = MeetingTemplate(
                name=spec["name"],
                scene_type=spec["scene_type"],
                description=spec["description"],
                sections_schema=serialize_template_sections(spec["sections"]),
                prompt_instructions=spec["prompt_instructions"],
                is_default=spec["is_default"],
            )
            db.add(obj)
            db.flush()
            added += 1
        templates[spec["key"]] = obj

    # 5. Glossary Terms (32 across 5 domains)
    for spec in GLOSSARY_SPECS:
        existing = (
            db.query(GlossaryTerm)
            .filter(GlossaryTerm.source_term == spec["source_term"])
            .first()
        )
        if existing is None:
            db.add(
                GlossaryTerm(
                    source_term=spec["source_term"],
                    target_term=spec["target_term"],
                    category=spec["category"],
                    aliases=spec["aliases"],
                    description=spec["description"],
                    organization_id=orgs[spec["org_code"]].id,
                )
            )
            added += 1
    db.flush()

    # 6. Knowledge Documents (10)
    for spec in build_knowledge_document_specs(now):
        existing = (
            db.query(KnowledgeDocument)
            .filter(KnowledgeDocument.title == spec["title"])
            .first()
        )
        if existing is None:
            db.add(
                KnowledgeDocument(
                    title=spec["title"],
                    category=spec["category"],
                    organization_id=orgs[spec["org_code"]].id,
                    content=spec["content"],
                    tags=spec["tags"],
                    source_filename=spec["source_filename"],
                    created_at=spec["created_at"],
                    updated_at=spec["updated_at"],
                )
            )
            added += 1
    db.flush()

    # 7. Ensure sample WAV audio recordings exist in active UPLOADS_DIR
    uploads_dir = app_config.UPLOADS_DIR
    audio_assets = {
        "weekly": ensure_sample_wav(
            uploads_dir / "demo_meeting_weekly.wav",
            chords=[
                (0.25, 2.25, (261.63, 329.63, 392.00)),
                (2.65, 4.75, (293.66, 369.99, 440.00)),
                (5.15, 7.35, (329.63, 415.30, 493.88)),
                (7.75, 10.15, (261.63, 329.63, 523.25)),
            ],
            duration_sec=10.5,
        ),
        "classroom": ensure_sample_wav(
            uploads_dir / "demo_meeting_classroom.wav",
            chords=[
                (0.20, 2.60, (220.00, 261.63, 329.63)),
                (3.00, 5.60, (174.61, 220.00, 261.63)),
                (6.00, 9.10, (196.00, 246.94, 293.66)),
            ],
            duration_sec=9.5,
        ),
        "eu_ops": ensure_sample_wav(
            uploads_dir / "demo_meeting_eu_ops_en.wav",
            chords=[
                (0.25, 2.35, (349.23, 440.00, 523.25)),
                (2.75, 4.85, (392.00, 493.88, 587.33)),
                (5.25, 7.45, (329.63, 392.00, 493.88)),
                (7.85, 9.75, (261.63, 329.63, 392.00)),
            ],
            duration_sec=10.0,
        ),
    }

    # 8. Sample Meetings (6 cross-scene meetings)
    added += seed_sample_meetings(
        db,
        now=now,
        orgs=orgs,
        rooms=rooms,
        people=people,
        templates=templates,
        audio_assets=audio_assets,
    )
    db.flush()

    totals = {
        "organizations": db.query(Organization).count(),
        "rooms": db.query(MeetingRoom).count(),
        "participants": db.query(Participant).count(),
        "templates": db.query(MeetingTemplate).count(),
        "glossary_terms": db.query(GlossaryTerm).count(),
        "knowledge_documents": db.query(KnowledgeDocument).count(),
        "meetings": db.query(Meeting).count(),
    }

    if commit:
        db.commit()

    if added == 0 and not force:
        return {"seeded": False, "reason": "database_already_populated", **totals}

    return {
        "seeded": True,
        "upgraded": had_existing_data and not force,
        "added_records": added,
        **totals,
        "demo_audio_files": [
            "demo_meeting_weekly.wav",
            "demo_meeting_classroom.wav",
            "demo_meeting_eu_ops_en.wav",
        ],
    }

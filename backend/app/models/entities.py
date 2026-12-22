"""SQLAlchemy 2.0 ORM models for all 15 MeetingMind tables."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import DATETIME as MYSQL_DATETIME, LONGTEXT as MYSQL_LONGTEXT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.config import utc_now
from app.core.database import Base

LONG_TEXT = Text().with_variant(MYSQL_LONGTEXT(), "mysql")
PRECISE_DT = DateTime().with_variant(MYSQL_DATETIME(fsp=6), "mysql")


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    code: Mapped[str] = mapped_column(String(100), nullable=False, unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    parent: Mapped[Optional[Organization]] = relationship(
        "Organization", remote_side=[id], backref="children"
    )
    rooms: Mapped[list[MeetingRoom]] = relationship("MeetingRoom", back_populates="organization")
    participants: Mapped[list[Participant]] = relationship(
        "Participant", back_populates="organization"
    )
    meetings: Mapped[list[Meeting]] = relationship("Meeting", back_populates="organization")
    knowledge_documents: Mapped[list[KnowledgeDocument]] = relationship(
        "KnowledgeDocument", back_populates="organization"
    )
    glossary_terms: Mapped[list[GlossaryTerm]] = relationship(
        "GlossaryTerm", back_populates="organization"
    )


class MeetingRoom(Base):
    __tablename__ = "meeting_rooms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    location: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    equipment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="available")
    organization_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    organization: Mapped[Optional[Organization]] = relationship(
        "Organization", back_populates="rooms"
    )
    meetings: Mapped[list[Meeting]] = relationship("Meeting", back_populates="room")


class Participant(Base):
    __tablename__ = "participants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    role_title: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    department: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    aliases: Mapped[str] = mapped_column(Text, nullable=False, default="")
    expertise: Mapped[str] = mapped_column(Text, nullable=False, default="")
    organization_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    organization: Mapped[Optional[Organization]] = relationship(
        "Organization", back_populates="participants"
    )
    meeting_links: Mapped[list[MeetingParticipant]] = relationship(
        "MeetingParticipant", back_populates="participant", cascade="all, delete-orphan"
    )


class MeetingTemplate(Base):
    __tablename__ = "meeting_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    scene_type: Mapped[str] = mapped_column(String(50), nullable=False, default="meeting")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sections_schema: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    prompt_instructions: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    meetings: Mapped[list[Meeting]] = relationship("Meeting", back_populates="template")


class Meeting(Base):
    __tablename__ = "meetings"
    __table_args__ = (
        Index("ix_meetings_status", "status"),
        Index("ix_meetings_scene_type", "scene_type"),
        Index("ix_meetings_created_at", "created_at"),
        Index("ix_meetings_status_scene_created", "status", "scene_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    scene_type: Mapped[str] = mapped_column(String(50), nullable=False, default="meeting")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="scheduled")
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="zh")
    target_language: Mapped[str] = mapped_column(String(32), nullable=False, default="en")
    organization_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    room_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("meeting_rooms.id", ondelete="SET NULL"), nullable=True
    )
    template_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("meeting_templates.id", ondelete="SET NULL"), nullable=True
    )
    host_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL"), nullable=True
    )
    audio_file_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    audio_duration_sec: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    scheduled_start: Mapped[Optional[datetime]] = mapped_column(PRECISE_DT, nullable=True)
    duration_min: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    created_at: Mapped[datetime] = mapped_column(PRECISE_DT, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        PRECISE_DT, nullable=False, default=utc_now, onupdate=utc_now
    )

    organization: Mapped[Optional[Organization]] = relationship(
        "Organization", back_populates="meetings"
    )
    room: Mapped[Optional[MeetingRoom]] = relationship("MeetingRoom", back_populates="meetings")
    template: Mapped[Optional[MeetingTemplate]] = relationship(
        "MeetingTemplate", back_populates="meetings"
    )
    host: Mapped[Optional[Participant]] = relationship("Participant", foreign_keys=[host_id])
    participant_links: Mapped[list[MeetingParticipant]] = relationship(
        "MeetingParticipant", back_populates="meeting", cascade="all, delete-orphan"
    )
    transcripts: Mapped[list[TranscriptSegment]] = relationship(
        "TranscriptSegment",
        back_populates="meeting",
        cascade="all, delete-orphan",
        order_by="TranscriptSegment.seq_no",
    )
    minutes: Mapped[Optional[MinutesDocument]] = relationship(
        "MinutesDocument",
        back_populates="meeting",
        uselist=False,
        cascade="all, delete-orphan",
    )
    action_items: Mapped[list[ActionItem]] = relationship(
        "ActionItem", back_populates="meeting", cascade="all, delete-orphan"
    )
    agent_runs: Mapped[list[AgentRunLog]] = relationship(
        "AgentRunLog", back_populates="meeting", cascade="all, delete-orphan"
    )
    email_drafts: Mapped[list[EmailDraft]] = relationship(
        "EmailDraft", back_populates="meeting", cascade="all, delete-orphan"
    )


class MeetingParticipant(Base):
    __tablename__ = "meeting_participants"
    __table_args__ = (
        UniqueConstraint("meeting_id", "participant_id", name="uq_meeting_participant"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    participant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attendance_role: Mapped[str] = mapped_column(String(50), nullable=False, default="attendee")

    meeting: Mapped[Meeting] = relationship("Meeting", back_populates="participant_links")
    participant: Mapped[Participant] = relationship("Participant", back_populates="meeting_links")


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (
        Index("ix_transcript_segments_meeting_seq", "meeting_id", "seq_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    speaker_name: Mapped[str] = mapped_column(String(120), nullable=False, default="发言人")
    participant_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL"), nullable=True
    )
    start_time: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    end_time: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    cleaned_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    translated_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="zh")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.95)
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="audio")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    meeting: Mapped[Meeting] = relationship("Meeting", back_populates="transcripts")
    participant: Mapped[Optional[Participant]] = relationship("Participant")


class MinutesDocument(Base):
    __tablename__ = "minutes_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("meetings.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sections_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    decisions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    risks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    markdown_content: Mapped[str] = mapped_column(LONG_TEXT, nullable=False, default="")
    translated_markdown: Mapped[Optional[str]] = mapped_column(LONG_TEXT, nullable=True)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    meeting: Mapped[Meeting] = relationship("Meeting", back_populates="minutes")
    versions: Mapped[list[MinutesVersion]] = relationship(
        "MinutesVersion",
        back_populates="minutes",
        cascade="all, delete-orphan",
        order_by="MinutesVersion.version_number.desc()",
    )
    action_items: Mapped[list[ActionItem]] = relationship("ActionItem", back_populates="minutes")


class MinutesVersion(Base):
    __tablename__ = "minutes_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    minutes_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("minutes_documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sections_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    decisions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    risks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    markdown_content: Mapped[str] = mapped_column(LONG_TEXT, nullable=False, default="")
    change_note: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_by: Mapped[str] = mapped_column(String(120), nullable=False, default="agent")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    minutes: Mapped[MinutesDocument] = relationship("MinutesDocument", back_populates="versions")


class ActionItem(Base):
    __tablename__ = "action_items"
    __table_args__ = (
        Index("ix_action_items_status", "status"),
        Index("ix_action_items_priority", "priority"),
        Index("ix_action_items_status_priority", "status", "priority"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    minutes_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("minutes_documents.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    assignee_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    assignee_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL"), nullable=True
    )
    due_date: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    priority: Mapped[str] = mapped_column(String(32), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_confirm")
    source_timestamp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    meeting: Mapped[Meeting] = relationship("Meeting", back_populates="action_items")
    minutes: Mapped[Optional[MinutesDocument]] = relationship(
        "MinutesDocument", back_populates="action_items"
    )
    assignee: Mapped[Optional[Participant]] = relationship("Participant")


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(50), nullable=False, default="project_doc")
    organization_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    meeting_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="SET NULL"), nullable=True
    )
    content: Mapped[str] = mapped_column(LONG_TEXT, nullable=False, default="")
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source_filename: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    stored_file_path: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

    organization: Mapped[Optional[Organization]] = relationship(
        "Organization", back_populates="knowledge_documents"
    )


class GlossaryTerm(Base):
    __tablename__ = "glossary_terms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_term: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    target_term: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    category: Mapped[str] = mapped_column(String(100), nullable=False, default="general")
    aliases: Mapped[str] = mapped_column(Text, nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    organization_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    organization: Mapped[Optional[Organization]] = relationship(
        "Organization", back_populates="glossary_terms"
    )


class AgentRunLog(Base):
    __tablename__ = "agent_run_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="completed")
    input_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_traces_json: Mapped[str] = mapped_column(LONG_TEXT, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    meeting: Mapped[Optional[Meeting]] = relationship("Meeting", back_populates="agent_runs")


class EmailDraft(Base):
    __tablename__ = "email_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("meetings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    recipients: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_markdown: Mapped[str] = mapped_column(LONG_TEXT, nullable=False, default="")
    language: Mapped[str] = mapped_column(String(32), nullable=False, default="zh")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)

    meeting: Mapped[Meeting] = relationship("Meeting", back_populates="email_drafts")


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )


class KnowledgeEmbeddingCache(Base):
    __tablename__ = "knowledge_embedding_cache"

    cache_key: Mapped[str] = mapped_column(String(180), primary_key=True)
    model: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    vector_json: Mapped[str] = mapped_column(LONG_TEXT, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utc_now, onupdate=utc_now
    )

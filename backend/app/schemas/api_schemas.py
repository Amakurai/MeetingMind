"""Pydantic v2 schemas for all MeetingMind entities and API contracts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Annotated, Any, ClassVar, Optional

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _normalize_json_str(value: Any, default: str = "[]") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


class ORMBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class StrictUpdateModel(BaseModel):
    """Reject explicit ``null`` for non-nullable columns instead of failing at COMMIT time."""

    _non_nullable_fields: ClassVar[tuple[str, ...]] = ()

    @model_validator(mode="after")
    def _reject_null_for_required_columns(self):
        invalid = sorted(
            name
            for name in self.model_fields_set
            if name in self._non_nullable_fields and getattr(self, name) is None
        )
        if invalid:
            raise ValueError(f"字段不允许为 null：{', '.join(invalid)}")
        return self


def _reject_header_line_breaks(value: Optional[str]) -> Optional[str]:
    if value is not None and ("\r" in value or "\n" in value):
        raise ValueError("内容不能包含换行符")
    return value


# ---------------------------------------------------------------------------
# Organization
# ---------------------------------------------------------------------------
class OrganizationBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    code: str = Field(..., min_length=1, max_length=100)
    description: str = ""
    parent_id: Optional[int] = None


class OrganizationCreate(OrganizationBase):
    pass


class OrganizationUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = ("name", "code", "description")

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    code: Optional[str] = Field(default=None, min_length=1, max_length=100)
    description: Optional[str] = None
    parent_id: Optional[int] = None


class OrganizationRead(ORMBase, OrganizationBase):
    id: int
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# MeetingRoom
# ---------------------------------------------------------------------------
class MeetingRoomBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    location: str = ""
    capacity: int = Field(default=10, ge=1)
    equipment: str = ""
    status: str = "available"
    organization_id: Optional[int] = None


class MeetingRoomCreate(MeetingRoomBase):
    pass


class MeetingRoomUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "name", "location", "capacity", "equipment", "status",
    )

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    location: Optional[str] = None
    capacity: Optional[int] = Field(default=None, ge=1)
    equipment: Optional[str] = None
    status: Optional[str] = None
    organization_id: Optional[int] = None


class MeetingRoomRead(ORMBase, MeetingRoomBase):
    id: int
    created_at: datetime
    organization_name: Optional[str] = None


# ---------------------------------------------------------------------------
# Participant
# ---------------------------------------------------------------------------
class ParticipantBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: str = ""
    role_title: str = ""
    department: str = ""
    aliases: str = ""
    expertise: str = ""
    organization_id: Optional[int] = None


class ParticipantCreate(ParticipantBase):
    pass


class ParticipantUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "name", "email", "role_title", "department", "aliases", "expertise",
    )

    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    email: Optional[str] = None
    role_title: Optional[str] = None
    department: Optional[str] = None
    aliases: Optional[str] = None
    expertise: Optional[str] = None
    organization_id: Optional[int] = None


class ParticipantRead(ORMBase, ParticipantBase):
    id: int
    created_at: datetime
    organization_name: Optional[str] = None


# ---------------------------------------------------------------------------
# MeetingTemplate
# ---------------------------------------------------------------------------
class MeetingTemplateBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    scene_type: str = "meeting"
    description: str = ""
    sections_schema: str = "[]"
    prompt_instructions: str = ""
    is_default: bool = False

    @field_validator("sections_schema", mode="before")
    @classmethod
    def _coerce_sections_schema(cls, value: Any) -> str:
        return _normalize_json_str(value, "[]")


class MeetingTemplateCreate(MeetingTemplateBase):
    pass


class MeetingTemplateUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "name", "scene_type", "description", "sections_schema", "prompt_instructions", "is_default",
    )

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    scene_type: Optional[str] = None
    description: Optional[str] = None
    sections_schema: Optional[str] = None
    prompt_instructions: Optional[str] = None
    is_default: Optional[bool] = None

    @field_validator("sections_schema", mode="before")
    @classmethod
    def _coerce_sections_schema(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        return _normalize_json_str(value, "[]")


class MeetingTemplateRead(ORMBase, MeetingTemplateBase):
    id: int
    created_at: datetime

    @computed_field
    @property
    def sections(self) -> list[Any]:
        parsed = _safe_json_loads(self.sections_schema, [])
        return parsed if isinstance(parsed, list) else []


# ---------------------------------------------------------------------------
# TranscriptSegment
# ---------------------------------------------------------------------------
class TranscriptSegmentCreate(BaseModel):
    speaker_name: str = "发言人"
    participant_id: Optional[int] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    text: str = Field(..., min_length=1)
    cleaned_text: Optional[str] = None
    translated_text: Optional[str] = None
    language: str = "zh"
    confidence: float = 0.95
    source: str = "realtime"
    seq_no: Optional[int] = None


class TranscriptSegmentUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "speaker_name", "text", "language", "confidence", "start_time", "end_time",
    )

    speaker_name: Optional[str] = None
    participant_id: Optional[int] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None
    text: Optional[str] = None
    cleaned_text: Optional[str] = None
    translated_text: Optional[str] = None
    language: Optional[str] = None
    confidence: Optional[float] = None


class TranscriptSegmentRead(ORMBase):
    id: int
    meeting_id: int
    seq_no: int
    speaker_name: str
    participant_id: Optional[int] = None
    start_time: float
    end_time: float
    text: str
    cleaned_text: Optional[str] = None
    translated_text: Optional[str] = None
    language: str
    confidence: float
    source: str
    created_at: datetime


# ---------------------------------------------------------------------------
# MinutesDocument & MinutesVersion
# ---------------------------------------------------------------------------
class MinutesDocumentCreate(BaseModel):
    meeting_id: int
    title: str = Field(..., min_length=1, max_length=300)
    summary: str = ""
    sections_json: str = "[]"
    decisions_json: str = "[]"
    risks_json: str = "[]"
    markdown_content: str = ""
    translated_markdown: Optional[str] = None
    status: str = "draft"
    change_note: str = "初始创建"
    created_by: str = "user"

    @field_validator("sections_json", "decisions_json", "risks_json", mode="before")
    @classmethod
    def _coerce_json_list(cls, value: Any) -> str:
        return _normalize_json_str(value, "[]")


class MinutesDocumentUpdate(BaseModel):
    expected_version: Optional[int] = Field(default=None, ge=0)
    draft_base_version: Optional[int] = Field(default=None, ge=1)
    title: Optional[str] = None
    summary: Optional[str] = None
    sections_json: Optional[str] = None
    decisions_json: Optional[str] = None
    risks_json: Optional[str] = None
    sections: Optional[list[Any]] = None
    decisions: Optional[list[Any]] = None
    risks: Optional[list[Any]] = None
    markdown_content: Optional[str] = None
    translated_markdown: Optional[str] = None
    status: Optional[str] = None
    change_note: str = "人工编辑更新"
    created_by: str = "user"

    @field_validator("sections_json", "decisions_json", "risks_json", mode="before")
    @classmethod
    def _coerce_json_list(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        return _normalize_json_str(value, "[]")


class MinutesDocumentRead(ORMBase):
    id: int
    prefer_markdown: bool = False
    markdown_has_summary: bool = False
    meeting_id: int
    title: str
    current_version: int
    summary: str
    sections_json: str
    decisions_json: str
    risks_json: str
    markdown_content: str
    translated_markdown: Optional[str] = None
    status: str
    created_at: datetime
    updated_at: datetime
    meeting_title: Optional[str] = None

    @computed_field
    @property
    def sections(self) -> list[Any]:
        parsed = _safe_json_loads(self.sections_json, [])
        return parsed if isinstance(parsed, list) else []

    @computed_field
    @property
    def decisions(self) -> list[Any]:
        parsed = _safe_json_loads(self.decisions_json, [])
        return parsed if isinstance(parsed, list) else []

    @computed_field
    @property
    def risks(self) -> list[Any]:
        parsed = _safe_json_loads(self.risks_json, [])
        return parsed if isinstance(parsed, list) else []


class MinutesVersionRead(ORMBase):
    id: int
    minutes_id: int
    meeting_id: int
    version_number: int
    title: str
    summary: str
    sections_json: str
    decisions_json: str
    risks_json: str
    markdown_content: str
    change_note: str
    created_by: str
    created_at: datetime

    @computed_field
    @property
    def sections(self) -> list[Any]:
        parsed = _safe_json_loads(self.sections_json, [])
        return parsed if isinstance(parsed, list) else []

    @computed_field
    @property
    def decisions(self) -> list[Any]:
        parsed = _safe_json_loads(self.decisions_json, [])
        return parsed if isinstance(parsed, list) else []

    @computed_field
    @property
    def risks(self) -> list[Any]:
        parsed = _safe_json_loads(self.risks_json, [])
        return parsed if isinstance(parsed, list) else []


class MinutesDiffRead(BaseModel):
    meeting_id: int
    v1: int
    v2: int
    unified_diff: str
    field_diffs: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# ActionItem
# ---------------------------------------------------------------------------
class ActionItemCreate(BaseModel):
    meeting_id: int
    minutes_id: Optional[int] = None
    title: str = Field(..., min_length=1, max_length=300)
    description: str = ""
    assignee_name: str = ""
    assignee_id: Optional[int] = None
    due_date: Optional[str] = None
    priority: str = "medium"
    status: str = "pending_confirm"
    source_timestamp: Optional[float] = None


class ActionItemUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "title", "description", "assignee_name", "priority", "status",
    )

    title: Optional[str] = None
    description: Optional[str] = None
    assignee_name: Optional[str] = None
    assignee_id: Optional[int] = None
    due_date: Optional[str] = None
    priority: Optional[str] = None
    status: Optional[str] = None
    source_timestamp: Optional[float] = None


class ActionItemRead(ORMBase):
    id: int
    meeting_id: int
    minutes_id: Optional[int] = None
    title: str
    description: str
    assignee_name: str
    assignee_id: Optional[int] = None
    due_date: Optional[str] = None
    priority: str
    status: str
    source_timestamp: Optional[float] = None
    created_at: datetime
    updated_at: datetime
    meeting_title: Optional[str] = None


class ActionItemBatchConfirmRequest(BaseModel):
    ids: list[int] = Field(..., min_length=1)
    status: str = "confirmed"
    pending_only: bool = False


class ActionItemBatchConfirmResponse(BaseModel):
    updated_count: int
    status: str
    items: list[ActionItemRead]


# ---------------------------------------------------------------------------
# KnowledgeDocument & GlossaryTerm & RAG
# ---------------------------------------------------------------------------
class KnowledgeDocumentCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    category: str = "project_doc"
    organization_id: Optional[int] = None
    meeting_id: Optional[int] = None
    content: str = ""
    tags: str = ""
    source_filename: Optional[str] = None


class KnowledgeDocumentUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = ("title", "category", "content", "tags")

    title: Optional[str] = None
    category: Optional[str] = None
    organization_id: Optional[int] = None
    meeting_id: Optional[int] = None
    content: Optional[str] = None
    tags: Optional[str] = None
    source_filename: Optional[str] = None


class KnowledgeDocumentRead(ORMBase):
    id: int
    title: str
    category: str
    organization_id: Optional[int] = None
    meeting_id: Optional[int] = None
    content: str
    tags: str
    source_filename: Optional[str] = None
    stored_file_path: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    organization_name: Optional[str] = None

    @computed_field
    @property
    def has_attachment(self) -> bool:
        return bool(self.stored_file_path)


class GlossaryTermCreate(BaseModel):
    source_term: str = Field(..., min_length=1, max_length=200)
    target_term: str = ""
    category: str = "general"
    aliases: str = ""
    description: str = ""
    organization_id: Optional[int] = None


class GlossaryTermUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "source_term", "target_term", "category", "aliases", "description",
    )

    source_term: Optional[str] = None
    target_term: Optional[str] = None
    category: Optional[str] = None
    aliases: Optional[str] = None
    description: Optional[str] = None
    organization_id: Optional[int] = None


class GlossaryTermRead(ORMBase):
    id: int
    source_term: str
    target_term: str
    category: str
    aliases: str
    description: str
    organization_id: Optional[int] = None
    created_at: datetime


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    categories: Optional[list[str]] = None
    organization_id: Optional[int] = None
    top_k: int = Field(default=8, ge=1, le=50)


class KnowledgeSearchHit(BaseModel):
    source_type: str
    source_id: int
    title: str
    snippet: str
    score: float
    matched_terms: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class KnowledgeSearchResponse(BaseModel):
    query: str
    total: int
    hits: list[KnowledgeSearchHit]
    category_counts: dict[str, int] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# AgentRunLog, EmailDraft, SQL Agent & QA
# ---------------------------------------------------------------------------
class AgentRunLogRead(ORMBase):
    id: int
    meeting_id: Optional[int] = None
    meeting_title: Optional[str] = None
    task_type: str
    status: str
    input_summary: str
    output_summary: str
    tool_traces_json: str
    created_at: datetime

    @computed_field
    @property
    def tool_traces(self) -> list[dict[str, Any]]:
        parsed = _safe_json_loads(self.tool_traces_json, [])
        return parsed if isinstance(parsed, list) else []


class EmailDraftCreate(BaseModel):
    language: str = "zh"
    recipients: Optional[str] = None
    custom_note: Optional[str] = None

    @field_validator("recipients")
    @classmethod
    def _validate_recipients(cls, value: Optional[str]) -> Optional[str]:
        return _reject_header_line_breaks(value)


class EmailDraftUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "subject", "recipients", "body_markdown", "language", "status",
    )

    subject: Optional[str] = Field(default=None, min_length=1, max_length=300)
    recipients: Optional[str] = None
    body_markdown: Optional[str] = None
    language: Optional[str] = None
    status: Optional[str] = None

    @field_validator("subject", "recipients")
    @classmethod
    def _validate_header_fields(cls, value: Optional[str]) -> Optional[str]:
        return _reject_header_line_breaks(value)


class EmailDraftRead(ORMBase):
    id: int
    meeting_id: int
    subject: str
    recipients: str
    body_markdown: str
    language: str
    status: str
    created_at: datetime


class SqlQueryRequest(BaseModel):
    question: str = Field(..., min_length=1)
    meeting_id: Optional[int] = None


class SqlQueryResponse(BaseModel):
    question: str
    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    summary: str


class QARequest(BaseModel):
    question: str = Field(..., min_length=1)
    history: list[dict[str, str]] = Field(default_factory=list)
    include_sql: bool = True
    include_rag: bool = True


class AutonomousAgentRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=2000)
    max_steps: int = Field(default=6, ge=1, le=10)


class AutonomousAgentResponse(BaseModel):
    meeting_id: int
    instruction: str
    mode: str
    executed_tools: list[str] = Field(default_factory=list)
    answer: str
    artifacts: dict[str, Any] = Field(default_factory=dict)
    tool_traces: list[dict[str, Any]] = Field(default_factory=list)
    run_log: Optional[AgentRunLogRead] = None


class AgentChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    meeting_id: Optional[int] = None
    history: list[dict[str, str]] = Field(default_factory=list)
    max_steps: int = Field(default=6, ge=1, le=10)
    allow_actions: bool = True


class AgentChatResponse(BaseModel):
    meeting_id: Optional[int] = None
    resolved_meeting_id: Optional[int] = None
    resolved_meeting_title: Optional[str] = None
    message: str
    mode: str
    executed_tools: list[str] = Field(default_factory=list)
    answer: str
    artifacts: dict[str, Any] = Field(default_factory=dict)
    tool_traces: list[dict[str, Any]] = Field(default_factory=list)
    mutated: bool = False
    run_log: Optional[AgentRunLogRead] = None


# ---------------------------------------------------------------------------
# Meeting & MeetingParticipant
# ---------------------------------------------------------------------------
class MeetingParticipantInput(BaseModel):
    participant_id: int
    attendance_role: str = "attendee"


class MeetingParticipantRead(ORMBase):
    id: int
    meeting_id: int
    participant_id: int
    attendance_role: str
    participant: Optional[ParticipantRead] = None


def _normalize_start(value: datetime) -> datetime:
    # Normalize *before* writing SQLite's timezone-naive DateTime column.
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


MeetingStart = Annotated[datetime, AfterValidator(_normalize_start)]


class MeetingBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    scene_type: str = "meeting"
    status: str = "scheduled"
    language: str = "zh"
    target_language: str = "en"
    organization_id: Optional[int] = None
    room_id: Optional[int] = None
    template_id: Optional[int] = None
    host_id: Optional[int] = None
    scheduled_start: Optional[MeetingStart] = None
    duration_min: int = Field(default=60, ge=5, le=720)


class MeetingCreate(MeetingBase):
    participant_ids: list[int] = Field(default_factory=list)
    participants: Optional[list[MeetingParticipantInput]] = None
    force_schedule: bool = False


class MeetingUpdate(StrictUpdateModel):
    _non_nullable_fields: ClassVar[tuple[str, ...]] = (
        "title", "scene_type", "status", "language", "target_language",
    )

    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    scene_type: Optional[str] = None
    status: Optional[str] = None
    language: Optional[str] = None
    target_language: Optional[str] = None
    organization_id: Optional[int] = None
    room_id: Optional[int] = None
    template_id: Optional[int] = None
    host_id: Optional[int] = None
    scheduled_start: Optional[MeetingStart] = None
    duration_min: Optional[int] = Field(default=None, ge=5, le=720)
    participant_ids: Optional[list[int]] = None
    participants: Optional[list[MeetingParticipantInput]] = None
    force_schedule: bool = False


class MeetingRead(ORMBase, MeetingBase):
    id: int
    audio_file_path: Optional[str] = None
    audio_duration_sec: float = 0.0
    created_at: datetime
    updated_at: datetime
    organization_name: Optional[str] = None
    room_name: Optional[str] = None
    template_name: Optional[str] = None
    host_name: Optional[str] = None
    transcript_count: int = 0
    action_item_count: int = 0
    has_minutes: bool = False
    participants: list[MeetingParticipantRead] = Field(default_factory=list)


class MeetingDetailRead(MeetingRead):
    organization: Optional[OrganizationRead] = None
    room: Optional[MeetingRoomRead] = None
    template: Optional[MeetingTemplateRead] = None
    host: Optional[ParticipantRead] = None
    transcripts: list[TranscriptSegmentRead] = Field(default_factory=list)
    minutes: Optional[MinutesDocumentRead] = None
    action_items: list[ActionItemRead] = Field(default_factory=list)
    agent_runs: list[AgentRunLogRead] = Field(default_factory=list)
    email_drafts: list[EmailDraftRead] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# SystemSettings, Dashboard & Health
# ---------------------------------------------------------------------------
class SystemSettingsUpdate(BaseModel):
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    embedding_provider: Optional[str] = None
    embedding_api_key: Optional[str] = None
    embedding_base_url: Optional[str] = None
    embedding_model: Optional[str] = None
    rerank_api_key: Optional[str] = None
    rerank_base_url: Optional[str] = None
    rerank_model: Optional[str] = None
    asr_mode: Optional[str] = None
    asr_app_id: Optional[str] = None
    asr_api_key: Optional[str] = None
    asr_base_url: Optional[str] = None
    asr_model: Optional[str] = None
    tts_voice: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[str] = None
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None
    smtp_use_tls: Optional[str] = None
    default_language: Optional[str] = None
    default_target_language: Optional[str] = None
    extra: Optional[dict[str, str]] = None


class SystemSettingsRead(BaseModel):
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-flash"
    embedding_provider: str = "auto"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    embedding_model: str = "gemini-embedding-001"
    rerank_api_key: str = ""
    rerank_base_url: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    asr_mode: str = "local"
    asr_app_id: str = ""
    asr_api_key: str = ""
    asr_base_url: str = "https://api.openai.com/v1"
    asr_model: str = "whisper-1"
    tts_voice: str = "zh-CN-XiaoxiaoNeural"
    smtp_host: str = ""
    smtp_port: str = "465"
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: str = "true"
    default_language: str = "zh"
    default_target_language: str = "en"
    has_llm_api_key: bool = False
    has_embedding_api_key: bool = False
    has_rerank_api_key: bool = False
    has_asr_api_key: bool = False
    has_smtp_password: bool = False
    has_smtp_configured: bool = False
    has_offline_model: bool = False
    offline_translation_pairs: list[str] = Field(default_factory=list)
    asr_target: str = ""
    extra: dict[str, str] = Field(default_factory=dict)


class DashboardStatsRead(BaseModel):
    organizations_count: int
    rooms_count: int
    available_rooms_count: int
    participants_count: int
    templates_count: int
    meetings_count: int
    meetings_by_status: dict[str, int]
    meetings_by_scene: dict[str, int]
    minutes_count: int
    minutes_by_status: dict[str, int]
    action_items_count: int
    action_items_by_status: dict[str, int]
    knowledge_documents_count: int
    glossary_terms_count: int
    agent_runs_count: int
    recent_meetings: list[MeetingRead]
    pending_action_items: list[ActionItemRead]


class HealthResponse(BaseModel):
    status: str = "ok"
    app_name: str
    version: str
    port: int = 18080
    frontend_port: int = 15173
    environment: str = "development"
    llm_mode: str = "offline_fallback"
    llm_model: str = "MeetingMind Local NLP Engine"
    asr_mode: str = "local"
    database: str = "connected"
    loaded_routers: list[str] = Field(default_factory=list)
    timestamp: datetime


class SceneCountItem(BaseModel):
    scene_type: str
    label: str
    count: int


class StatusCountItem(BaseModel):
    status: str
    label: str = ""
    count: int


class PriorityCountItem(BaseModel):
    priority: str
    label: str = ""
    count: int


class RoomUtilizationItem(BaseModel):
    room_id: int
    room_name: str
    status: str
    capacity: int = 10
    meeting_count: int


class OrgActivityItem(BaseModel):
    organization_id: int
    organization_name: str
    code: str = ""
    meeting_count: int
    participant_count: int


class AgentRunTypeCountItem(BaseModel):
    task_type: str
    count: int


class AdminAnalyticsRead(BaseModel):
    meetings_by_scene: list[SceneCountItem]
    meetings_by_status: list[StatusCountItem]
    action_items_by_status: list[StatusCountItem]
    action_items_by_priority: list[PriorityCountItem]
    room_utilization: list[RoomUtilizationItem]
    org_activity: list[OrgActivityItem]
    agent_runs_by_type: list[AgentRunTypeCountItem]
    total_transcript_segments: int
    total_audio_duration_sec: float
    knowledge_doc_count: int
    glossary_count: int
    meetings_with_audio_count: int = 0
    bilingual_translated_segments: int = 0


class DemoResetResponse(BaseModel):
    reset: bool = True
    message: str
    summary: dict[str, Any] = Field(default_factory=dict)

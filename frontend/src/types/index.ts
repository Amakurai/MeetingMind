export type SceneType = 'meeting' | 'classroom' | 'interview';
export type MeetingStatus = 'scheduled' | 'in_progress' | 'completed' | 'archived';
export type ActionPriority = 'low' | 'medium' | 'high' | 'urgent';
export type ActionStatus = 'pending_confirm' | 'confirmed' | 'in_progress' | 'completed' | 'cancelled';
export type MinutesStatus = 'draft' | 'reviewed' | 'published';
export type KnowledgeCategory = 'project_doc' | 'historical_minutes' | 'reference';
export type RagSourceType = 'project_doc' | 'historical_minutes' | 'glossary' | 'participant' | 'template';

export interface HealthInfo {
  status: string;
  app_name?: string;
  version?: string;
  app_version?: string;
  database?: string;
  db_dialect?: string;
  loaded_routers?: string[];
  port?: number;
  environment?: string;
  llm_mode?: string;
  llm_model?: string;
  asr_mode?: string;
  desktop_mode?: boolean;
  data_dir?: string;
  db_size_bytes?: number;
  timestamp?: string;
}

export interface Organization {
  id: number;
  name: string;
  code: string;
  description?: string | null;
  parent_id?: number | null;
  created_at?: string;
  updated_at?: string;
}

export interface MeetingRoom {
  id: number;
  name: string;
  location?: string | null;
  capacity: number;
  equipment?: string | null;
  status: string;
  organization_id?: number | null;
  organization_name?: string | null;
  created_at?: string;
}

export interface Participant {
  id: number;
  name: string;
  email?: string | null;
  role_title?: string | null;
  department?: string | null;
  aliases?: string | null;
  expertise?: string | null;
  organization_id?: number | null;
  organization_name?: string | null;
  created_at?: string;
}

export interface MeetingTemplate {
  id: number;
  name: string;
  scene_type: SceneType | string;
  description?: string | null;
  sections_schema?: string | string[] | null;
  prompt_instructions?: string | null;
  is_default?: boolean;
  created_at?: string;
}

export interface MeetingParticipantBrief {
  id?: number;
  participant_id?: number;
  name?: string;
  email?: string | null;
  role_title?: string | null;
  department?: string | null;
  attendance_role?: string;
  participant?: Participant;
}

export interface Meeting {
  id: number;
  title: string;
  scene_type: SceneType | string;
  status: MeetingStatus | string;
  language: string;
  target_language: string;
  organization_id?: number | null;
  room_id?: number | null;
  template_id?: number | null;
  host_id?: number | null;
  audio_file_path?: string | null;
  audio_duration_sec?: number | null;
  scheduled_start?: string | null;
  duration_min?: number;
  created_at?: string;
  updated_at?: string;
  organization_name?: string | null;
  room_name?: string | null;
  template_name?: string | null;
  host_name?: string | null;
  participants?: MeetingParticipantBrief[];
  participant_ids?: number[];
  transcript_count?: number;
  action_item_count?: number;
  has_minutes?: boolean;
  minutes_version?: number | null;
}

export interface TranscriptSegment {
  id: number;
  meeting_id: number;
  seq_no: number;
  speaker_name: string;
  participant_id?: number | null;
  start_time: number;
  end_time: number;
  text: string;
  cleaned_text?: string | null;
  translated_text?: string | null;
  language?: string | null;
  confidence?: number | null;
  source?: string | null;
  created_at?: string;
}

export interface SpeakerStat {
  speaker_name: string;
  segment_count: number;
  char_count: number;
  duration_sec: number;
  duration_ratio: number;
  words_per_min: number;
  avg_confidence: number;
}

export interface TranscriptStats {
  meeting_id: number;
  total_segments: number;
  total_duration_sec: number;
  total_chars: number;
  avg_confidence: number;
  languages: { language: string; count: number }[];
  speakers: SpeakerStat[];
}

export interface MinutesSection {
  title: string;
  points?: string[];
  summary?: string;
  content?: string;
  timestamp?: string;
}

export interface MinutesDecision {
  title?: string;
  decision?: string;
  content?: string;
  owner?: string;
  timestamp?: string;
}

export interface MinutesRisk {
  title?: string;
  risk?: string;
  content?: string;
  severity?: string;
  mitigation?: string;
  timestamp?: string;
}

export interface MinutesDocument {
  id: number;
  prefer_markdown?: boolean;
  markdown_has_summary?: boolean;
  meeting_id: number;
  title: string;
  current_version: number;
  summary: string;
  sections_json?: string | MinutesSection[] | null;
  decisions_json?: string | (string | MinutesDecision)[] | null;
  risks_json?: string | (string | MinutesRisk)[] | null;
  sections?: MinutesSection[];
  decisions?: (string | MinutesDecision)[];
  risks?: (string | MinutesRisk)[];
  markdown_content: string;
  translated_markdown?: string | null;
  status: MinutesStatus | string;
  created_at?: string;
  updated_at?: string;
  meeting_title?: string;
}

export interface MinutesVersion {
  id: number;
  minutes_id: number;
  meeting_id: number;
  version_number: number;
  title: string;
  summary?: string | null;
  sections_json?: string | MinutesSection[] | null;
  decisions_json?: string | unknown[] | null;
  risks_json?: string | unknown[] | null;
  markdown_content: string;
  change_note?: string | null;
  created_by?: string | null;
  created_at?: string;
}

export interface MinutesVersionDiff {
  v1: number;
  v2: number;
  unified_diff: string;
  summary_changed?: boolean;
  title_changed?: boolean;
  field_diffs?: Record<string, { before: unknown; after: unknown }>;
  added_lines?: number;
  removed_lines?: number;
}

export interface ActionItem {
  id: number;
  meeting_id: number;
  minutes_id?: number | null;
  title: string;
  description?: string | null;
  assignee_name?: string | null;
  assignee_id?: number | null;
  due_date?: string | null;
  priority: ActionPriority | string;
  status: ActionStatus | string;
  source_timestamp?: number | string | null;
  created_at?: string;
  updated_at?: string;
  meeting_title?: string;
}

export interface KnowledgeDocument {
  id: number;
  title: string;
  category: KnowledgeCategory | string;
  organization_id?: number | null;
  organization_name?: string | null;
  meeting_id?: number | null;
  content: string;
  tags?: string | null;
  source_filename?: string | null;
  stored_file_path?: string | null;
  has_attachment?: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface KnowledgeChunkPreview {
  chunk_id: string;
  index: number;
  length: number;
  text: string;
  has_embedding: boolean;
  embedding_dim: number;
}

export interface KnowledgeDocumentChunksResponse {
  document_id: number;
  title: string;
  source_filename?: string | null;
  has_attachment: boolean;
  embedding_provider: string;
  embedding_model: string;
  total_chunks: number;
  vectorized_chunks: number;
  chunks: KnowledgeChunkPreview[];
}

export interface GlossaryTerm {
  id: number;
  source_term: string;
  target_term: string;
  category?: string | null;
  aliases?: string | null;
  description?: string | null;
  organization_id?: number | null;
  created_at?: string;
}

export interface GlossarySuggestion {
  source_term: string;
  suggested_target_term: string;
  category: string;
  frequency: number;
  sample_context?: string;
  suggested_aliases?: string;
}

export interface GlossarySuggestResponse {
  meeting_id?: number | null;
  analyzed_chars: number;
  suggestions: GlossarySuggestion[];
}

export interface ToolTrace {
  step?: number;
  tool: string;
  label?: string;
  status: string;
  duration_ms?: number;
  summary?: string;
  detail?: unknown;
}

export interface AgentRunLog {
  id: number;
  meeting_id?: number | null;
  meeting_title?: string | null;
  task_type: string;
  status: string;
  input_summary?: string | null;
  output_summary?: string | null;
  tool_traces_json?: string | ToolTrace[] | null;
  tool_traces?: ToolTrace[];
  created_at?: string;
}

export interface EmailDraft {
  id: number;
  meeting_id: number;
  subject: string;
  recipients: string;
  body_markdown: string;
  language?: string | null;
  status?: string | null;
  created_at?: string;
}

export interface TerminologyDiff {
  segment_id?: number;
  seq_no?: number;
  original?: string;
  corrected?: string;
  before?: string;
  after?: string;
  term?: string;
  matched_alias?: string;
  source_term?: string;
  target_term?: string;
}

export interface RagSearchResult {
  source_type: RagSourceType | string;
  source_id: number | string;
  title: string;
  snippet: string;
  full_content_preview?: string;
  score: number;
  highlights?: string[];
  matched_terms?: string[];
  metadata?: Record<string, unknown>;
}

export interface RagSearchResponse {
  query: string;
  results: RagSearchResult[];
  total?: number;
  category_counts?: Record<string, number>;
  scoring_mode?: string;
}

export interface KnowledgeStats {
  total_documents?: number;
  total_chunks?: number;
  by_category?: Record<string, number>;
  counts?: Record<string, number>;
  indexed_at?: string;
  hot_tags?: { tag: string; count: number }[];
  glossary_by_category?: { category: string; count: number }[];
  template_by_scene?: { scene_type: string; count: number }[];
  avg_chunk_length?: number;
  scoring_mode?: string;
  embedding_provider?: string;
  embedding_model?: string;
  rerank_enabled?: boolean;
  vectorized_chunks?: number;
  vector_coverage_pct?: number;
}

export interface DashboardStats {
  organizations: number;
  rooms: number;
  participants: number;
  meetings: number;
  minutes: number;
  action_items: number;
  pending_action_items?: number;
  knowledge_documents?: number;
  glossary_terms?: number;
  templates?: number;
  meetings_by_scene?: Record<string, number>;
  meetings_by_status?: Record<string, number>;
  action_items_by_status?: Record<string, number>;
}

export interface AdminAnalytics {
  meetings_by_scene: { scene_type: string; label?: string; count: number }[];
  meetings_by_status: { status: string; count: number }[];
  action_items_by_status: { status: string; count: number }[];
  action_items_by_priority: { priority: string; count: number }[];
  room_utilization: { room_id: number; room_name: string; status: string; meeting_count: number }[];
  org_activity: { organization_id: number; organization_name: string; meeting_count: number; participant_count: number }[];
  agent_runs_by_type: { task_type: string; count: number }[];
  total_transcript_segments: number;
  total_audio_duration_sec: number;
  knowledge_doc_count: number;
  glossary_count: number;
}

export interface AudioUploadResult {
  status: 'transcribed' | 'audio_only' | 'no_speech' | 'unavailable';
  engine: string;
  audio_file_path: string;
  audio_duration_sec: number;
  energy_segment_count: number;
  replaced_existing: boolean;
  segments: TranscriptSegment[];
  message: string;
}

export interface LiveAudioChunkResult {
  status: 'transcribed' | 'audio_only' | 'no_speech' | 'unavailable';
  engine: string;
  segments: TranscriptSegment[];
  message: string;
  duration_sec?: number;
}

export interface AudioSnippetResult {
  status: 'transcribed' | 'audio_only' | 'no_speech' | 'unavailable';
  engine: string;
  text: string;
  segments?: Record<string, unknown>[];
  message: string;
  duration_sec?: number;
}

export interface RoomConflictCheckResult {
  conflict: boolean;
  conflicting_meeting?: {
    id: number;
    title: string;
    status: string;
    scheduled_start?: string | null;
  } | null;
  message: string;
}

export interface SystemSettings {
  llm_base_url: string;
  llm_api_key?: string;
  llm_model: string;
  embedding_provider?: string;
  embedding_base_url?: string;
  embedding_api_key?: string;
  embedding_model?: string;
  has_embedding_api_key?: boolean;
  rerank_api_key?: string;
  rerank_base_url?: string;
  rerank_model?: string;
  has_rerank_api_key?: boolean;
  asr_mode: string;
  asr_app_id?: string;
  asr_base_url?: string;
  asr_api_key?: string;
  asr_model?: string;
  has_asr_api_key?: boolean;
  has_llm_api_key?: boolean;
  has_offline_model?: boolean;
  tts_voice?: string;
  smtp_host?: string;
  smtp_port?: string;
  smtp_username?: string;
  smtp_password?: string;
  smtp_from?: string;
  smtp_use_tls?: string;
  has_smtp_password?: boolean;
  has_smtp_configured?: boolean;
  default_language?: string;
  default_target_language?: string;
}

export interface TestConnectionResult {
  ok: boolean;
  mode: string;
  model: string;
  base_url?: string;
  latency_ms: number;
  message: string;
}

export interface SqlExample {
  question: string;
  category?: string;
  description?: string;
  title?: string;
}

export interface SqlResultData {
  sql: string;
  columns: string[];
  rows: (string | number | boolean | null)[][] | Record<string, unknown>[];
  row_count?: number;
  summary?: string;
}

export interface QACitation {
  source_type?: string;
  title?: string;
  snippet?: string;
  timestamp?: string;
  start_time?: number;
  score?: number;
  speaker?: string;
  metadata?: Record<string, unknown>;
}

export interface QAMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  traces?: ToolTrace[];
  citations?: QACitation[];
  sqlResult?: SqlResultData | null;
  streaming?: boolean;
  createdAt: string;
}

export interface AgentChatResponse {
  meeting_id?: number | null;
  resolved_meeting_id?: number | null;
  resolved_meeting_title?: string | null;
  message: string;
  mode: string;
  executed_tools: string[];
  answer: string;
  artifacts: Record<string, unknown>;
  tool_traces: ToolTrace[];
  mutated: boolean;
  run_log?: AgentRunLog | null;
}

export interface AgentChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  scopeLabel?: string;
  resolvedMeetingId?: number | null;
  resolvedMeetingTitle?: string | null;
  mode?: string;
  traces?: ToolTrace[];
  artifacts?: Record<string, unknown>;
  mutated?: boolean;
  streaming?: boolean;
  error?: boolean;
  createdAt: string;
}

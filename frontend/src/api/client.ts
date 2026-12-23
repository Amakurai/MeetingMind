import type {
  ActionItem,
  AdminAnalytics,
  AgentChatResponse,
  AgentRunLog,
  AudioSnippetResult,
  AudioUploadResult,
  DashboardStats,
  EmailDraft,
  GlossarySuggestResponse,
  GlossaryTerm,
  HealthInfo,
  KnowledgeDocument,
  KnowledgeDocumentChunksResponse,
  KnowledgeStats,
  LiveAudioChunkResult,
  Meeting,
  MeetingRoom,
  MeetingTemplate,
  MinutesDocument,
  MinutesVersion,
  MinutesVersionDiff,
  Organization,
  Participant,
  QACitation,
  RagSearchResponse,
  RoomConflictCheckResult,
  SqlExample,
  SqlResultData,
  SystemSettings,
  TerminologyDiff,
  TestConnectionResult,
  ToolTrace,
  TranscriptSegment,
  TranscriptStats,
} from '../types';

const API_BASE = '/api';

export class ApiError extends Error {
  status: number;
  detail?: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const isFormData = options.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(isFormData ? {} : { 'Content-Type': 'application/json' }),
    ...((options.headers as Record<string, string>) || {}),
  };

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    let detail: unknown = undefined;
    try {
      const data = await res.json();
      detail = data;
      if (typeof data?.detail === 'string') msg = data.detail;
      else if (Array.isArray(data?.detail)) {
        msg = data.detail
          .map((d: { msg?: string; loc?: string[] }) => `${d.loc?.slice(-1)[0] || ''}: ${d.msg || ''}`)
          .join('; ');
      } else if (data?.message) msg = data.message;
    } catch {
      const txt = await res.text().catch(() => '');
      if (txt) msg = txt.slice(0, 200);
    }
    throw new ApiError(res.status, msg, detail);
  }

  if (res.status === 204) return undefined as T;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) {
    return (await res.json()) as T;
  }
  return (await res.text()) as unknown as T;
}

function unwrapList<T>(res: unknown): T[] {
  if (Array.isArray(res)) return res as T[];
  if (res && typeof res === 'object') {
    const obj = res as Record<string, unknown>;
    for (const key of [
      'items',
      'data',
      'results',
      'segments',
      'versions',
      'meetings',
      'drafts',
      'runs',
      'documents',
      'terms',
      'templates',
      'examples',
      'suggestions',
    ]) {
      if (Array.isArray(obj[key])) return obj[key] as T[];
    }
  }
  return [];
}

function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') {
      sp.set(k, String(v));
    }
  });
  const s = sp.toString();
  return s ? `?${s}` : '';
}

function readSettings(raw: SystemSettings): SystemSettings {
  const mode = raw.asr_mode?.trim().toLowerCase() || 'local';
  const asr_mode = ['doubao_asr', 'doubao', 'volcengine', 'volc', 'doubao_flash', 'bytedance'].includes(mode)
    ? 'doubao_asr'
    : ['openai', 'whisper', 'whisper_api', 'api', 'external'].includes(mode)
      ? 'openai_whisper'
      : ['faster-whisper', 'local_whisper'].includes(mode) ? 'faster_whisper' : mode;
  // Missing keys mean "keep the stored value". Only an explicit empty string clears a key.
  return {
    llm_base_url: raw.llm_base_url,
    llm_model: raw.llm_model,
    has_llm_api_key: raw.has_llm_api_key,
    embedding_provider: raw.embedding_provider,
    embedding_base_url: raw.embedding_base_url,
    embedding_model: raw.embedding_model,
    has_embedding_api_key: raw.has_embedding_api_key,
    rerank_base_url: raw.rerank_base_url,
    rerank_model: raw.rerank_model,
    has_rerank_api_key: raw.has_rerank_api_key,
    asr_mode,
    asr_app_id: raw.asr_app_id,
    asr_base_url: raw.asr_base_url,
    asr_model: raw.asr_model,
    has_asr_api_key: raw.has_asr_api_key,
    has_offline_model: raw.has_offline_model,
    tts_voice: raw.tts_voice,
    smtp_host: raw.smtp_host,
    smtp_port: raw.smtp_port,
    smtp_username: raw.smtp_username,
    smtp_from: raw.smtp_from,
    smtp_use_tls: raw.smtp_use_tls,
    has_smtp_password: raw.has_smtp_password,
    has_smtp_configured: raw.has_smtp_configured,
    default_language: raw.default_language,
    default_target_language: raw.default_target_language,
  };
}

export const api = {
  // Health, Dashboard & Analytics
  async health(): Promise<HealthInfo> {
    return request('/health');
  },

  async getDashboard(): Promise<DashboardStats> {
    const raw = await request<Record<string, unknown>>('/admin/dashboard');
    const counts = (raw.counts as Record<string, unknown>) || raw;
    const actionByStatus = (raw.action_items_by_status as Record<string, number>) || {};
    const pendingRaw = counts.pending_action_items;
    const pendingCount =
      typeof actionByStatus.pending_confirm === 'number'
        ? actionByStatus.pending_confirm
        : Array.isArray(pendingRaw)
          ? pendingRaw.length
          : Number(pendingRaw ?? 0);
    return {
      organizations: Number(counts.organizations_count ?? counts.organizations ?? counts.organization_count ?? 0),
      rooms: Number(counts.rooms_count ?? counts.rooms ?? counts.meeting_rooms ?? counts.room_count ?? 0),
      participants: Number(counts.participants_count ?? counts.participants ?? counts.participant_count ?? 0),
      meetings: Number(counts.meetings_count ?? counts.meetings ?? counts.meeting_count ?? 0),
      minutes: Number(counts.minutes_count ?? counts.minutes ?? counts.minutes_documents ?? 0),
      action_items: Number(counts.action_items_count ?? counts.action_items ?? counts.action_item_count ?? 0),
      pending_action_items: pendingCount,
      knowledge_documents: Number(counts.knowledge_documents_count ?? counts.knowledge_documents ?? counts.documents ?? 0),
      glossary_terms: Number(counts.glossary_terms_count ?? counts.glossary_terms ?? 0),
      templates: Number(counts.templates_count ?? counts.templates ?? counts.meeting_templates ?? 0),
      meetings_by_scene: (raw.meetings_by_scene as Record<string, number>) || undefined,
      meetings_by_status: (raw.meetings_by_status as Record<string, number>) || undefined,
      action_items_by_status: actionByStatus,
    };
  },

  async getAdminAnalytics(): Promise<AdminAnalytics> {
    return request('/admin/analytics');
  },

  async resetDemoData(): Promise<Record<string, unknown>> {
    return request('/admin/demo/reset', { method: 'POST' });
  },

  // Organizations
  async listOrganizations(q?: string): Promise<Organization[]> {
    return unwrapList<Organization>(await request(`/admin/organizations${qs({ q })}`));
  },
  async createOrganization(data: Partial<Organization>): Promise<Organization> {
    return request('/admin/organizations', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateOrganization(id: number, data: Partial<Organization>): Promise<Organization> {
    return request(`/admin/organizations/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteOrganization(id: number): Promise<void> {
    await request(`/admin/organizations/${id}`, { method: 'DELETE' });
  },

  // Meeting Rooms
  async listRooms(params?: { organization_id?: number; status?: string; q?: string }): Promise<MeetingRoom[]> {
    return unwrapList<MeetingRoom>(await request(`/admin/rooms${qs(params || {})}`));
  },
  async createRoom(data: Partial<MeetingRoom>): Promise<MeetingRoom> {
    return request('/admin/rooms', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateRoom(id: number, data: Partial<MeetingRoom>): Promise<MeetingRoom> {
    return request(`/admin/rooms/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteRoom(id: number): Promise<void> {
    await request(`/admin/rooms/${id}`, { method: 'DELETE' });
  },
  async checkRoomConflict(params: {
    room_id: number;
    scheduled_start: string;
    duration_min?: number;
    exclude_meeting_id?: number;
  }): Promise<RoomConflictCheckResult> {
    return request(`/admin/rooms/check-conflict${qs(params)}`);
  },

  // Participants
  async listParticipants(params?: { organization_id?: number; q?: string }): Promise<Participant[]> {
    return unwrapList<Participant>(await request(`/admin/participants${qs(params || {})}`));
  },
  async createParticipant(data: Partial<Participant>): Promise<Participant> {
    return request('/admin/participants', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateParticipant(id: number, data: Partial<Participant>): Promise<Participant> {
    return request(`/admin/participants/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteParticipant(id: number): Promise<void> {
    await request(`/admin/participants/${id}`, { method: 'DELETE' });
  },
  async importParticipantsCsv(
    file: File,
    organizationId?: number
  ): Promise<{ created: number; updated: number; skipped: number; total_rows: number }> {
    const fd = new FormData();
    fd.append('file', file);
    if (organizationId) fd.append('organization_id', String(organizationId));
    return request('/admin/participants/import-csv', { method: 'POST', body: fd });
  },

  // Meetings
  async listMeetings(params?: {
    scene_type?: string;
    status?: string;
    organization_id?: number;
    q?: string;
  }): Promise<Meeting[]> {
    return unwrapList<Meeting>(await request(`/meetings${qs(params || {})}`));
  },
  async getMeeting(id: number): Promise<Meeting> {
    return request(`/meetings/${id}`);
  },
  async createMeeting(
    data: Partial<Meeting> & { participant_ids?: number[]; force_schedule?: boolean }
  ): Promise<Meeting> {
    return request('/meetings', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateMeeting(
    id: number,
    data: Partial<Meeting> & { participant_ids?: number[]; force_schedule?: boolean }
  ): Promise<Meeting> {
    return request(`/meetings/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteMeeting(id: number): Promise<void> {
    await request(`/meetings/${id}`, { method: 'DELETE' });
  },
  async addMeetingParticipant(
    meetingId: number,
    participant_id: number,
    attendance_role = 'attendee'
  ): Promise<Meeting> {
    return request(`/meetings/${meetingId}/participants`, {
      method: 'POST',
      body: JSON.stringify({ participant_id, attendance_role }),
    });
  },
  async removeMeetingParticipant(meetingId: number, participantId: number): Promise<void> {
    await request(`/meetings/${meetingId}/participants/${participantId}`, { method: 'DELETE' });
  },

  // Admin Minutes & Action Items & Settings
  async listAdminMinutes(params?: { status?: string; q?: string }): Promise<MinutesDocument[]> {
    return unwrapList<MinutesDocument>(await request(`/admin/minutes${qs(params || {})}`));
  },
  async createAdminMinutes(data: {
    meeting_id: number;
    title: string;
    summary?: string;
    markdown_content?: string;
    status?: string;
    change_note?: string;
    created_by?: string;
  }): Promise<MinutesDocument> {
    return request('/admin/minutes', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateAdminMinutes(id: number, data: Partial<MinutesDocument>): Promise<MinutesDocument> {
    return request(`/admin/minutes/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteAdminMinutes(id: number): Promise<void> {
    await request(`/admin/minutes/${id}`, { method: 'DELETE' });
  },
  async listAdminAgentRuns(params?: {
    task_type?: string;
    status?: string;
    meeting_id?: number;
    q?: string;
    limit?: number;
  }): Promise<AgentRunLog[]> {
    return unwrapList<AgentRunLog>(await request(`/admin/agent-runs${qs(params || {})}`));
  },

  async listActionItems(params?: {
    meeting_id?: number;
    status?: string;
    priority?: string;
    q?: string;
  }): Promise<ActionItem[]> {
    return unwrapList<ActionItem>(await request(`/action-items${qs(params || {})}`));
  },
  async createActionItem(data: Partial<ActionItem>): Promise<ActionItem> {
    return request('/action-items', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateActionItem(id: number, data: Partial<ActionItem>): Promise<ActionItem> {
    return request(`/action-items/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteActionItem(id: number): Promise<void> {
    await request(`/action-items/${id}`, { method: 'DELETE' });
  },
  async batchConfirmActionItems(ids: number[], status = 'confirmed'): Promise<{ updated_count: number }> {
    return request('/action-items/batch-confirm', {
      method: 'POST',
      body: JSON.stringify({ ids, status }),
    });
  },
  getActionItemsExportUrl(params?: { meeting_id?: number; status?: string; priority?: string }): string {
    return `${API_BASE}/action-items/export${qs(params || {})}`;
  },

  async getSettings(): Promise<SystemSettings> {
    return readSettings(await request<SystemSettings>('/admin/settings'));
  },
  async updateSettings(data: Partial<SystemSettings>): Promise<SystemSettings> {
    return readSettings(await request<SystemSettings>('/admin/settings', {
      method: 'PUT',
      body: JSON.stringify(data, (key, value) => key.startsWith('has_') ? undefined : value),
    }));
  },

  // Transcription, Stats, Import & Audio
  async listTranscripts(
    meetingId: number,
    params?: { speaker?: string; q?: string }
  ): Promise<TranscriptSegment[]> {
    return unwrapList<TranscriptSegment>(
      await request(`/meetings/${meetingId}/transcripts${qs(params || {})}`)
    );
  },
  async getTranscriptStats(meetingId: number): Promise<TranscriptStats> {
    return request(`/meetings/${meetingId}/transcripts/stats`);
  },
  async importTranscriptText(
    meetingId: number,
    payload: {
      raw_text: string;
      default_speaker?: string;
      language?: string;
      replace_existing?: boolean;
    }
  ): Promise<TranscriptSegment[]> {
    const raw = await request<unknown>(`/meetings/${meetingId}/transcripts/import-text`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    return unwrapList<TranscriptSegment>(raw);
  },
  getSampleAudioUrl(meetingId: number): string {
    return `${API_BASE}/meetings/${meetingId}/transcripts/sample-audio`;
  },
  async uploadAudio(
    meetingId: number,
    file: File,
    opts?: { language?: string; replace_existing?: boolean; expected_audio?: string | null; expected_asr_target?: string }
  ): Promise<AudioUploadResult> {
    const fd = new FormData();
    fd.append('file', file);
    if (opts?.language) fd.append('language', opts.language);
    if (opts?.replace_existing) fd.append('replace_existing', 'true');
    if (opts?.expected_asr_target) fd.append('expected_asr_target', opts.expected_asr_target);
    if (opts?.expected_audio) {
      fd.append('replace_audio', 'true');
      fd.append('expected_audio', opts.expected_audio);
    }
    return request(`/meetings/${meetingId}/transcripts/upload-audio`, { method: 'POST', body: fd });
  },
  async retranscribeAudio(
    meetingId: number, replace: boolean, expectedAudio?: string | null, expectedTarget?: string,
    expectedUpdatedAt?: string,
  ): Promise<AudioUploadResult> {
    const fd = new FormData();
    if (expectedAudio) fd.append('expected_audio', expectedAudio);
    if (expectedTarget) fd.append('expected_asr_target', expectedTarget);
    if (expectedUpdatedAt) fd.append('expected_updated_at', expectedUpdatedAt);
    return request(`/meetings/${meetingId}/transcripts/retranscribe?replace_existing=${replace}`, {
      method: 'POST', body: fd,
    });
  },
  async uploadLiveAudioChunk(
    meetingId: number,
    file: Blob,
    opts?: { speaker_name?: string; language?: string; auto_translate?: boolean; offset_sec?: number }
  ): Promise<LiveAudioChunkResult> {
    const fd = new FormData();
    const ext = file.type.includes('webm') ? 'webm' : 'wav';
    fd.append('file', file, `live_chunk_${Date.now()}.${ext}`);
    if (opts?.speaker_name) fd.append('speaker_name', opts.speaker_name);
    if (opts?.language) fd.append('language', opts.language);
    if (opts?.auto_translate !== undefined) fd.append('auto_translate', String(opts.auto_translate));
    if (opts?.offset_sec !== undefined) fd.append('offset_sec', String(opts.offset_sec));
    return request(`/meetings/${meetingId}/transcripts/live-chunk`, { method: 'POST', body: fd });
  },
  async transcribeAudioSnippet(file: Blob, language = 'zh'): Promise<AudioSnippetResult> {
    const fd = new FormData();
    const ext = file.type.includes('webm') ? 'webm' : 'wav';
    fd.append('file', file, `voice_question_${Date.now()}.${ext}`);
    fd.append('language', language);
    return request('/asr/transcribe-snippet', { method: 'POST', body: fd });
  },
  async synthesizeSpeechTts(text: string, language = 'zh', voice?: string): Promise<Blob> {
    const res = await fetch(`${API_BASE}/asr/tts`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, language, voice }),
    });
    if (!res.ok) {
      throw new ApiError(res.status, `语音合成失败 (${res.status})`);
    }
    return await res.blob();
  },
  async batchReplaceSpeaker(
    meetingId: number,
    payload: { from_speaker?: string; to_speaker: string; participant_id?: number | null; segment_ids?: number[] }
  ): Promise<{ updated_count: number; segments: TranscriptSegment[] }> {
    return request(`/meetings/${meetingId}/transcripts/batch-speaker`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },
  async mergeTranscriptNext(meetingId: number, segId: number): Promise<TranscriptSegment[]> {
    return unwrapList<TranscriptSegment>(
      await request(`/meetings/${meetingId}/transcripts/${segId}/merge-next`, { method: 'POST' })
    );
  },
  async pushRealtimeTranscript(
    meetingId: number,
    payload: {
      speaker_name: string;
      text: string;
      start_time?: number;
      end_time?: number;
      language?: string;
      source?: string;
      auto_translate?: boolean;
    }
  ): Promise<TranscriptSegment[]> {
    const raw = await request<unknown>(`/meetings/${meetingId}/transcripts/realtime`, {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    if (Array.isArray(raw)) return raw as TranscriptSegment[];
    const list = unwrapList<TranscriptSegment>(raw);
    if (list.length > 0) return list;
    return [raw as TranscriptSegment];
  },
  async simulateRealtimeStream(meetingId: number, autoTranslate = false): Promise<TranscriptSegment[]> {
    const raw = await request<unknown>(
      `/meetings/${meetingId}/transcripts/simulate-stream${qs({ auto_translate: autoTranslate || undefined })}`,
      {
        method: 'POST',
      }
    );
    return unwrapList<TranscriptSegment>(raw);
  },
  async updateTranscript(
    meetingId: number,
    segId: number,
    data: Partial<TranscriptSegment>
  ): Promise<TranscriptSegment> {
    return request(`/meetings/${meetingId}/transcripts/${segId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  },
  async deleteTranscript(meetingId: number, segId: number): Promise<void> {
    await request(`/meetings/${meetingId}/transcripts/${segId}`, { method: 'DELETE' });
  },
  getAudioUrl(meetingId: number): string {
    return `${API_BASE}/meetings/${meetingId}/audio`;
  },
  getTranscriptExportUrl(meetingId: number, format: 'srt' | 'txt' | 'json'): string {
    return `${API_BASE}/meetings/${meetingId}/transcripts/export?format=${format}`;
  },
  getTranscriptWsUrl(meetingId: number): string {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}/ws/meetings/${meetingId}/transcript`;
  },

  // Knowledge Base, Glossary Mining & RAG
  async listKnowledgeDocs(params?: { category?: string; organization_id?: number; q?: string }): Promise<KnowledgeDocument[]> {
    return unwrapList<KnowledgeDocument>(await request(`/knowledge/documents${qs(params || {})}`));
  },
  async createKnowledgeDoc(data: Partial<KnowledgeDocument>): Promise<KnowledgeDocument> {
    return request('/knowledge/documents', { method: 'POST', body: JSON.stringify(data) });
  },
  async uploadKnowledgeDoc(
    file: File,
    opts?: { title?: string; category?: string; organization_id?: number; tags?: string }
  ): Promise<KnowledgeDocument> {
    const fd = new FormData();
    fd.append('file', file);
    if (opts?.title) fd.append('title', opts.title);
    if (opts?.category) fd.append('category', opts.category);
    if (opts?.organization_id) fd.append('organization_id', String(opts.organization_id));
    if (opts?.tags) fd.append('tags', opts.tags);
    return request('/knowledge/documents/upload', { method: 'POST', body: fd });
  },
  async updateKnowledgeDoc(id: number, data: Partial<KnowledgeDocument>): Promise<KnowledgeDocument> {
    return request(`/knowledge/documents/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteKnowledgeDoc(id: number): Promise<void> {
    await request(`/knowledge/documents/${id}`, { method: 'DELETE' });
  },
  async getKnowledgeDocChunks(docId: number): Promise<KnowledgeDocumentChunksResponse> {
    return request(`/knowledge/documents/${docId}/chunks`);
  },
  getKnowledgeDocDownloadUrl(docId: number): string {
    return `${API_BASE}/knowledge/documents/${docId}/download`;
  },
  async importGlossaryCsv(
    file: File,
    organizationId?: number
  ): Promise<{ created: number; updated: number; skipped: number; total_rows: number }> {
    const fd = new FormData();
    fd.append('file', file);
    if (organizationId) fd.append('organization_id', String(organizationId));
    return request('/knowledge/glossary/import-csv', { method: 'POST', body: fd });
  },

  async listGlossary(params?: { category?: string; organization_id?: number; q?: string }): Promise<GlossaryTerm[]> {
    return unwrapList<GlossaryTerm>(await request(`/knowledge/glossary${qs(params || {})}`));
  },
  async createGlossary(data: Partial<GlossaryTerm>): Promise<GlossaryTerm> {
    return request('/knowledge/glossary', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateGlossary(id: number, data: Partial<GlossaryTerm>): Promise<GlossaryTerm> {
    return request(`/knowledge/glossary/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteGlossary(id: number): Promise<void> {
    await request(`/knowledge/glossary/${id}`, { method: 'DELETE' });
  },
  async suggestGlossary(payload: { meeting_id?: number; text?: string; limit?: number }): Promise<GlossarySuggestResponse> {
    return request('/knowledge/glossary/suggest', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async listTemplates(params?: { scene_type?: string; q?: string }): Promise<MeetingTemplate[]> {
    return unwrapList<MeetingTemplate>(await request(`/knowledge/templates${qs(params || {})}`));
  },
  async createTemplate(data: Partial<MeetingTemplate>): Promise<MeetingTemplate> {
    return request('/knowledge/templates', { method: 'POST', body: JSON.stringify(data) });
  },
  async updateTemplate(id: number, data: Partial<MeetingTemplate>): Promise<MeetingTemplate> {
    return request(`/knowledge/templates/${id}`, { method: 'PUT', body: JSON.stringify(data) });
  },
  async deleteTemplate(id: number): Promise<void> {
    await request(`/knowledge/templates/${id}`, { method: 'DELETE' });
  },

  async searchKnowledge(payload: {
    query: string;
    categories?: string[];
    organization_id?: number;
    top_k?: number;
  }): Promise<RagSearchResponse> {
    const raw = await request<Record<string, unknown>>('/knowledge/search', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    const hitsRaw = (raw.hits ?? raw.results ?? []) as RagSearchResponse['results'];
    return {
      query: String(raw.query ?? payload.query),
      results: Array.isArray(hitsRaw) ? hitsRaw : [],
      total: Number(raw.total ?? (Array.isArray(hitsRaw) ? hitsRaw.length : 0)),
      category_counts: (raw.category_counts as Record<string, number>) || undefined,
      scoring_mode: raw.scoring_mode ? String(raw.scoring_mode) : undefined,
    };
  },
  async reindexKnowledge(): Promise<KnowledgeStats> {
    return request('/knowledge/reindex', { method: 'POST' });
  },
  async getKnowledgeStats(): Promise<KnowledgeStats> {
    return request('/knowledge/stats');
  },

  // Agent Workflows, Export, Connectivity & SQL Examples
  async testConnection(payload?: {
    target?: 'llm' | 'embedding' | 'asr';
    llm_base_url?: string;
    llm_api_key?: string;
    llm_model?: string;
    embedding_provider?: string;
    embedding_base_url?: string;
    embedding_api_key?: string;
    embedding_model?: string;
    asr_mode?: string;
    asr_app_id?: string;
    asr_base_url?: string;
    asr_api_key?: string;
    asr_model?: string;
  }): Promise<TestConnectionResult> {
    return request('/agent/test-connection', {
      method: 'POST',
      body: JSON.stringify(payload || {}),
    });
  },

  async getSqlExamples(): Promise<SqlExample[]> {
    const raw = await request<unknown>('/agent/sql-examples');
    return unwrapList<SqlExample>(raw);
  },

  getMinutesExportUrl(meetingId: number, format: 'md' | 'html', inline = false): string {
    return `${API_BASE}/agent/meetings/${meetingId}/minutes/export${qs({
      format,
      inline: inline ? true : undefined,
    })}`;
  },

  async fetchMinutesHtmlReport(meetingId: number): Promise<string> {
    return request<string>(`/agent/meetings/${meetingId}/minutes/export?format=html&inline=true`);
  },

  async organizeTranscript(meetingId: number): Promise<{
    segments?: TranscriptSegment[];
    updated_count?: number;
    summary?: string;
    tool_traces?: ToolTrace[];
  }> {
    return request(`/agent/meetings/${meetingId}/organize-transcript`, { method: 'POST' });
  },

  async correctTerminology(meetingId: number): Promise<{
    corrections?: TerminologyDiff[];
    diffs?: TerminologyDiff[];
    corrected_count?: number;
    summary?: string;
    tool_traces?: ToolTrace[];
  }> {
    return request(`/agent/meetings/${meetingId}/correct-terminology`, { method: 'POST' });
  },

  async translateMeeting(
    meetingId: number,
    payload?: { source_language?: string; target_language?: string; include_minutes?: boolean; polish?: boolean }
  ): Promise<{
    segments?: TranscriptSegment[];
    translated_count?: number;
    translated_markdown?: string;
    summary?: string;
  }> {
    return request(`/agent/meetings/${meetingId}/translate`, {
      method: 'POST',
      body: JSON.stringify(payload || { include_minutes: true, polish: true }),
    });
  },

  async generateMinutes(
    meetingId: number,
    payload?: { template_id?: number | null; language?: string; custom_instructions?: string; expected_version?: number },
    onProgress?: (stepIndex: number, trace: ToolTrace) => void
  ): Promise<{
    minutes: MinutesDocument;
    action_items?: ActionItem[];
    tool_traces?: ToolTrace[];
    rag_citations?: QACitation[];
    terminology_diffs?: TerminologyDiff[];
    run_log?: AgentRunLog;
  }> {
    if (onProgress) {
      const res = await fetch(`${API_BASE}/agent/meetings/${meetingId}/generate-minutes/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(payload || {}),
      });
      if (!res.ok) {
        let msg = `纪要生成失败 (${res.status})`;
        try {
          const errData = await res.json();
          if (typeof errData?.detail === 'string') msg = errData.detail;
        } catch {
          // ignore
        }
        throw new ApiError(res.status, msg);
      }
      const ct = res.headers.get('content-type') || '';
      if (ct.includes('application/json')) {
        const raw = (await res.json()) as Record<string, unknown>;
        return (raw.minutes ? raw : { minutes: raw }) as {
          minutes: MinutesDocument;
          action_items?: ActionItem[];
          tool_traces?: ToolTrace[];
          rag_citations?: QACitation[];
          terminology_diffs?: TerminologyDiff[];
          run_log?: AgentRunLog;
        };
      }
      const reader = res.body?.getReader();
      if (!reader) {
        throw new Error('当前浏览器不支持 SSE 流读取');
      }
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let finalResult: Record<string, unknown> | null = null;
      let streamError: ApiError | null = null;

      const handleBlock = (block: string) => {
        if (!block.trim()) return;
        let evtName = 'message';
        const dataLines: string[] = [];
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) evtName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) return;
        let parsed: Record<string, unknown> = {};
        try {
          parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
        } catch {
          return;
        }
        if (evtName === 'step') {
          const stepIdx = Number(parsed.step_index ?? 0);
          const trace = (parsed.trace ?? {}) as ToolTrace;
          onProgress(stepIdx, trace);
        } else if (evtName === 'result') {
          finalResult = parsed;
        } else if (evtName === 'error') {
          const code = Number(parsed.status_code ?? 500);
          const detail = String(parsed.detail ?? parsed.message ?? '纪要生成失败');
          streamError = new ApiError(code, detail, parsed);
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || '';
        blocks.forEach(handleBlock);
      }
      if (buffer.trim()) handleBlock(buffer);
      if (streamError) throw streamError;
      if (!finalResult) {
        throw new Error('未收到纪要生成结果，请重试');
      }
      return finalResult as unknown as {
        minutes: MinutesDocument;
        action_items?: ActionItem[];
        tool_traces?: ToolTrace[];
        rag_citations?: QACitation[];
        terminology_diffs?: TerminologyDiff[];
        run_log?: AgentRunLog;
      };
    }

    const raw = await request<Record<string, unknown>>(
      `/agent/meetings/${meetingId}/generate-minutes`,
      {
        method: 'POST',
        body: JSON.stringify(payload || {}),
      }
    );
    if (raw.minutes) {
      return raw as unknown as {
        minutes: MinutesDocument;
        action_items?: ActionItem[];
        tool_traces?: ToolTrace[];
        rag_citations?: QACitation[];
        terminology_diffs?: TerminologyDiff[];
        run_log?: AgentRunLog;
      };
    }
    return {
      minutes: raw as unknown as MinutesDocument,
      tool_traces: raw.tool_traces as ToolTrace[] | undefined,
    };
  },
  async archiveMinutesToKnowledge(meetingId: number): Promise<KnowledgeDocument> {
    return request(`/agent/meetings/${meetingId}/minutes/archive-to-knowledge`, { method: 'POST' });
  },

  async getMeetingMinutes(meetingId: number): Promise<MinutesDocument | null> {
    try {
      return await request<MinutesDocument>(`/agent/meetings/${meetingId}/minutes`);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return null;
      throw err;
    }
  },

  async updateMeetingMinutes(
    meetingId: number,
    payload: {
      title?: string;
      summary?: string;
      expected_version?: number;
      draft_base_version?: number;
      sections_json?: unknown;
      decisions_json?: unknown;
      risks_json?: unknown;
      markdown_content?: string;
      translated_markdown?: string | null;
      status?: string;
      change_note?: string;
      created_by?: string;
    }
  ): Promise<MinutesDocument> {
    return request(`/agent/meetings/${meetingId}/minutes`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  async listMinutesVersions(meetingId: number): Promise<MinutesVersion[]> {
    try {
      return unwrapList<MinutesVersion>(
        await request(`/agent/meetings/${meetingId}/minutes/versions`)
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return [];
      throw err;
    }
  },

  async diffMinutesVersions(meetingId: number, v1: number, v2: number): Promise<MinutesVersionDiff> {
    return request(`/agent/meetings/${meetingId}/minutes/versions/diff${qs({ v1, v2 })}`);
  },

  async rollbackMinutesVersion(
    meetingId: number,
    versionNumber: number,
    changeNote?: string,
    expectedVersion?: number
  ): Promise<MinutesDocument> {
    return request(`/agent/meetings/${meetingId}/minutes/versions/${versionNumber}/rollback`, {
      method: 'POST',
      body: JSON.stringify({ change_note: changeNote || `回滚至版本 v${versionNumber}`, expected_version: expectedVersion }),
    });
  },

  async extractActionItems(meetingId: number): Promise<{ action_items: ActionItem[]; count?: number }> {
    const raw = await request<unknown>(`/agent/meetings/${meetingId}/extract-action-items`, {
      method: 'POST',
    });
    if (Array.isArray(raw)) return { action_items: raw as ActionItem[] };
    const obj = raw as Record<string, unknown>;
    return {
      action_items: unwrapList<ActionItem>(obj.action_items ?? obj),
      count: obj.count as number | undefined,
    };
  },

  async runSqlQuery(question: string, meetingId?: number): Promise<SqlResultData> {
    return request('/agent/sql-query', {
      method: 'POST',
      body: JSON.stringify({ question, meeting_id: meetingId }),
    });
  },

  async runAutonomousAgent(
    meetingId: number,
    instruction: string,
    maxSteps = 6,
    onProgress?: (stepIndex: number, trace: ToolTrace) => void
  ): Promise<{
    meeting_id: number;
    instruction: string;
    mode: string;
    executed_tools: string[];
    answer: string;
    artifacts: Record<string, unknown>;
    tool_traces: ToolTrace[];
    run_log?: AgentRunLog | null;
  }> {
    if (onProgress) {
      const res = await fetch(`${API_BASE}/agent/meetings/${meetingId}/autonomous-run/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify({ instruction, max_steps: maxSteps }),
      });
      if (!res.ok) {
        let msg = `自主编排失败 (${res.status})`;
        try {
          const errData = await res.json();
          if (typeof errData?.detail === 'string') msg = errData.detail;
        } catch {
          // ignore
        }
        throw new ApiError(res.status, msg);
      }
      const ct = res.headers.get('content-type') || '';
      if (ct.includes('application/json')) {
        return (await res.json()) as {
          meeting_id: number;
          instruction: string;
          mode: string;
          executed_tools: string[];
          answer: string;
          artifacts: Record<string, unknown>;
          tool_traces: ToolTrace[];
          run_log?: AgentRunLog | null;
        };
      }
      const reader = res.body?.getReader();
      if (!reader) {
        throw new Error('当前浏览器不支持 SSE 流读取');
      }
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let finalResult: Record<string, unknown> | null = null;
      let streamError: ApiError | null = null;

      const handleBlock = (block: string) => {
        if (!block.trim()) return;
        let evtName = 'message';
        const dataLines: string[] = [];
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) evtName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) return;
        let parsed: Record<string, unknown> = {};
        try {
          parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
        } catch {
          return;
        }
        if (evtName === 'step') {
          const stepIdx = Number(parsed.step_index ?? 0);
          const trace = (parsed.trace ?? {}) as ToolTrace;
          onProgress(stepIdx, trace);
        } else if (evtName === 'result') {
          finalResult = parsed;
        } else if (evtName === 'error') {
          const code = Number(parsed.status_code ?? 500);
          const detail = String(parsed.detail ?? parsed.message ?? '自主编排失败');
          streamError = new ApiError(code, detail, parsed);
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || '';
        blocks.forEach(handleBlock);
      }
      if (buffer.trim()) handleBlock(buffer);
      if (streamError) throw streamError;
      if (!finalResult) {
        throw new Error('未收到自主编排结果，请重试');
      }
      return finalResult as unknown as {
        meeting_id: number;
        instruction: string;
        mode: string;
        executed_tools: string[];
        answer: string;
        artifacts: Record<string, unknown>;
        tool_traces: ToolTrace[];
        run_log?: AgentRunLog | null;
      };
    }

    return request(`/agent/meetings/${meetingId}/autonomous-run`, {
      method: 'POST',
      body: JSON.stringify({ instruction, max_steps: maxSteps }),
    });
  },

  async chatWithAgent(
    payload: {
      message: string;
      meeting_id?: number | null;
      history?: Array<{ role: 'user' | 'assistant'; content: string }>;
      max_steps?: number;
      allow_actions?: boolean;
    },
    onProgress?: (stepIndex: number, trace: ToolTrace) => void,
    signal?: AbortSignal
  ): Promise<AgentChatResponse> {
    const body = {
      message: payload.message,
      meeting_id: payload.meeting_id ?? null,
      history: (payload.history || []).slice(-10),
      max_steps: payload.max_steps ?? 6,
      allow_actions: payload.allow_actions ?? true,
    };

    if (onProgress) {
      const res = await fetch(`${API_BASE}/agent/chat/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body),
        signal,
      });
      if (!res.ok) {
        let msg = `AI Agent 请求失败 (${res.status})`;
        try {
          const errData = await res.json();
          if (typeof errData?.detail === 'string') msg = errData.detail;
        } catch {
          // ignore
        }
        throw new ApiError(res.status, msg);
      }
      const ct = res.headers.get('content-type') || '';
      if (ct.includes('application/json')) {
        return (await res.json()) as AgentChatResponse;
      }
      const reader = res.body?.getReader();
      if (!reader) {
        throw new Error('当前浏览器不支持 SSE 流读取');
      }
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let finalResult: AgentChatResponse | null = null;
      let streamError: ApiError | null = null;

      const handleBlock = (block: string) => {
        if (!block.trim()) return;
        let evtName = 'message';
        const dataLines: string[] = [];
        for (const line of block.split(/\r?\n/)) {
          if (line.startsWith('event:')) evtName = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (!dataLines.length) return;
        let parsed: Record<string, unknown> = {};
        try {
          parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
        } catch {
          return;
        }
        if (evtName === 'step') {
          const stepIdx = Number(parsed.step_index ?? 0);
          const trace = (parsed.trace ?? {}) as ToolTrace;
          onProgress(stepIdx, trace);
        } else if (evtName === 'result') {
          finalResult = parsed as unknown as AgentChatResponse;
        } else if (evtName === 'error') {
          const code = Number(parsed.status_code ?? 500);
          const detail = String(parsed.detail ?? parsed.message ?? 'AI Agent 执行失败');
          streamError = new ApiError(code, detail, parsed);
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || '';
        blocks.forEach(handleBlock);
      }
      if (buffer.trim()) handleBlock(buffer);
      if (streamError) throw streamError;
      if (!finalResult) {
        throw new Error('未收到 AI Agent 回复，请重试');
      }
      return finalResult;
    }

    return request<AgentChatResponse>('/agent/chat', {
      method: 'POST',
      body: JSON.stringify(body),
      signal,
    });
  },

  async listAgentPrompts(): Promise<{
    total: number;
    prompts: Array<{
      key?: string;
      name: string;
      name_en?: string;
      category?: string;
      description?: string;
      system?: string;
      user?: string;
      label?: string;
      system_zh?: string;
      user_zh?: string;
      system_en?: string;
      user_en?: string;
      variables?: string[];
    }>;
  }> {
    return request('/agent/prompts');
  },

  async listAgentTools(): Promise<{
    total: number;
    tools: Array<{ type: string; function: { name: string; description: string; parameters?: Record<string, unknown> } }>;
  }> {
    return request('/agent/tools');
  },

  async generateEmailDraft(
    meetingId: number,
    payload?: { language?: string; recipients?: string; custom_note?: string; extra_note?: string }
  ): Promise<EmailDraft> {
    return request(`/agent/meetings/${meetingId}/email-draft`, {
      method: 'POST',
      body: JSON.stringify(payload || { language: 'zh' }),
    });
  },

  async listEmailDrafts(meetingId: number): Promise<EmailDraft[]> {
    return unwrapList<EmailDraft>(await request(`/agent/meetings/${meetingId}/email-drafts`));
  },

  async updateEmailDraft(
    meetingId: number,
    draftId: number,
    payload: { subject?: string; recipients?: string; body_markdown?: string; language?: string; status?: string }
  ): Promise<EmailDraft> {
    return request(`/agent/meetings/${meetingId}/email-drafts/${draftId}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  },

  async deleteEmailDraft(meetingId: number, draftId: number): Promise<void> {
    await request(`/agent/meetings/${meetingId}/email-drafts/${draftId}`, { method: 'DELETE' });
  },

  getEmailDraftEmlUrl(meetingId: number, draftId: number): string {
    return `${API_BASE}/agent/meetings/${meetingId}/email-drafts/${draftId}/export-eml`;
  },
  async sendEmailDraft(
    meetingId: number,
    draftId: number
  ): Promise<{ ok: boolean; status: string; recipients: string[]; message: string; draft: EmailDraft }> {
    return request(`/agent/meetings/${meetingId}/email-drafts/${draftId}/send`, { method: 'POST' });
  },

  async listAgentRuns(meetingId: number): Promise<AgentRunLog[]> {
    try {
      return unwrapList<AgentRunLog>(await request(`/agent/meetings/${meetingId}/runs`));
    } catch {
      return [];
    }
  },

  // SSE Streaming Voice QA
  async streamMeetingQA(
    meetingId: number,
    question: string,
    handlers: {
      onTrace?: (trace: ToolTrace) => void;
      onToken?: (token: string) => void;
      onCitations?: (citations: QACitation[]) => void;
      onSqlResult?: (sqlResult: SqlResultData) => void;
      onDone?: (payload?: unknown) => void;
      onError?: (err: Error) => void;
    },
    signal?: AbortSignal,
    history?: Array<{ role: 'user' | 'assistant'; content: string }>
  ): Promise<void> {
    const bodyPayload: Record<string, unknown> = { question };
    if (history && history.length > 0) {
      bodyPayload.history = history.slice(-6);
    }
    const res = await fetch(`${API_BASE}/agent/meetings/${meetingId}/qa/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(bodyPayload),
      signal,
    });

    if (!res.ok) {
      const msg = await res.text().catch(() => `HTTP ${res.status}`);
      throw new ApiError(res.status, msg || `流式问答请求失败 (${res.status})`);
    }

    const reader = res.body?.getReader();
    if (!reader) {
      throw new Error('当前浏览器不支持 ReadableStream');
    }

    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let currentEvent = 'message';
    let doneCalled = false;

    const triggerDone = (payload?: unknown) => {
      if (doneCalled) return;
      doneCalled = true;
      handlers.onDone?.(payload);
    };

    const dispatchEvent = (eventType: string, dataStr: string) => {
      if (!dataStr) return;
      let parsed: unknown = dataStr;
      try {
        parsed = JSON.parse(dataStr);
      } catch {
        // plain text token
      }

      const obj = (parsed && typeof parsed === 'object' ? parsed : null) as Record<string, unknown> | null;
      const effectiveType =
        eventType !== 'message'
          ? eventType
          : obj && typeof obj.type === 'string'
            ? obj.type
            : obj && typeof obj.event === 'string'
              ? obj.event
              : 'token';

      if (effectiveType === 'trace' || effectiveType === 'tool_trace') {
        const traceData = (obj?.data ?? obj) as ToolTrace;
        handlers.onTrace?.({
          tool: traceData?.tool || 'agent',
          label: traceData?.label,
          status: traceData?.status || 'completed',
          duration_ms: traceData?.duration_ms,
          summary: traceData?.summary || (typeof parsed === 'string' ? parsed : ''),
        });
      } else if (effectiveType === 'token' || effectiveType === 'delta' || effectiveType === 'chunk') {
        const text =
          typeof parsed === 'string'
            ? parsed
            : String(obj?.token ?? obj?.text ?? obj?.content ?? obj?.delta ?? '');
        if (text) handlers.onToken?.(text);
      } else if (effectiveType === 'citations' || effectiveType === 'citation') {
        const list = Array.isArray(parsed)
          ? (parsed as QACitation[])
          : Array.isArray(obj?.citations)
            ? (obj.citations as QACitation[])
            : Array.isArray(obj?.items)
              ? (obj.items as QACitation[])
              : obj
                ? [obj as unknown as QACitation]
                : [];
        handlers.onCitations?.(list);
      } else if (effectiveType === 'sql_result' || effectiveType === 'sql') {
        const sqlObj = (obj?.sql_result ?? obj?.data ?? obj) as SqlResultData;
        if (sqlObj && sqlObj.sql) handlers.onSqlResult?.(sqlObj);
      } else if (effectiveType === 'done' || effectiveType === 'end') {
        triggerDone(parsed);
      } else if (effectiveType === 'error') {
        handlers.onError?.(new Error(String(obj?.message ?? obj?.error ?? dataStr)));
      } else if (typeof parsed === 'string') {
        handlers.onToken?.(parsed);
      }
    };

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || '';

        for (const block of blocks) {
          if (!block.trim()) continue;
          const lines = block.split(/\r?\n/);
          currentEvent = 'message';
          const dataLines: string[] = [];
          for (const line of lines) {
            if (line.startsWith('event:')) {
              currentEvent = line.slice(6).trim();
            } else if (line.startsWith('data:')) {
              dataLines.push(line.slice(5).trimStart());
            }
          }
          if (dataLines.length > 0) {
            dispatchEvent(currentEvent, dataLines.join('\n'));
          }
        }
      }
      if (buffer.trim()) {
        const lines = buffer.split(/\r?\n/);
        let evt = 'message';
        const dataLines: string[] = [];
        for (const line of lines) {
          if (line.startsWith('event:')) evt = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
        }
        if (dataLines.length > 0) dispatchEvent(evt, dataLines.join('\n'));
      }
      triggerDone();
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        handlers.onError?.(err as Error);
      }
    }
  },
};

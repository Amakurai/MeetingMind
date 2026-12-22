import type { MinutesDecision, MinutesRisk, MinutesSection, ToolTrace } from '../types';

export function formatSeconds(sec?: number | null): string {
  if (sec == null || Number.isNaN(sec)) return '00:00';
  const total = Math.max(0, Math.floor(sec));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

// SQLite stores UTC timestamps without a suffix. A calendar date such as
// a task's due date has no offset and must never move across a day boundary.
function parseApiTime(raw: string): Date {
  const value = raw.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return new Date(value + 'T00:00:00');
  const naive = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(value);
  return new Date(naive ? value.replace(' ', 'T') + 'Z' : value);
}

export function formatDateTime(iso?: string | null): string {
  if (!iso) return '—';
  const d = parseApiTime(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatDate(iso?: string | null): string {
  if (!iso) return '—';
  const d = parseApiTime(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function formatLocalDateTimeInput(date: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(
    date.getHours()
  )}:${pad(date.getMinutes())}`;
}

export function formatApiDateTimeInput(iso?: string | null): string {
  if (!iso) return '';
  const d = parseApiTime(iso);
  if (Number.isNaN(d.getTime())) return '';
  return formatLocalDateTimeInput(d);
}

export function parseTimestampToSeconds(raw: string | number | null | undefined): number | null {
  if (raw == null) return null;
  if (typeof raw === 'number') return Number.isFinite(raw) && raw >= 0 ? raw : null;
  const trimmed = String(raw).trim().replace(/^\[|\]$/g, '');
  if (!trimmed) return null;
  if (/^\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed);
  const match = trimmed.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?/);
  if (!match) return null;
  if (match[3] !== undefined) {
    return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
  }
  return Number(match[1]) * 60 + Number(match[2]);
}

export const SCENE_META: Record<string, { label: string; color: string; bg: string; border: string }> = {
  meeting: { label: '项目会议', color: 'text-indigo-700', bg: 'bg-indigo-50', border: 'border-indigo-200' },
  classroom: { label: '课程培训', color: 'text-emerald-700', bg: 'bg-emerald-50', border: 'border-emerald-200' },
  interview: { label: '客户访谈', color: 'text-amber-700', bg: 'bg-amber-50', border: 'border-amber-200' },
};

export const MEETING_STATUS_META: Record<string, { label: string; dot: string; badge: string }> = {
  scheduled: { label: '待开始', dot: 'bg-slate-400', badge: 'bg-slate-100 text-slate-700 border-slate-200' },
  in_progress: { label: '进行中', dot: 'bg-blue-500', badge: 'bg-blue-50 text-blue-700 border-blue-200' },
  completed: { label: '已完成', dot: 'bg-emerald-500', badge: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  archived: { label: '已归档', dot: 'bg-purple-400', badge: 'bg-purple-50 text-purple-700 border-purple-200' },
};

export const PRIORITY_META: Record<string, { label: string; badge: string }> = {
  urgent: { label: '紧急', badge: 'bg-rose-50 text-rose-700 border-rose-200' },
  high: { label: '高', badge: 'bg-amber-50 text-amber-700 border-amber-200' },
  medium: { label: '中', badge: 'bg-indigo-50 text-indigo-700 border-indigo-200' },
  low: { label: '低', badge: 'bg-slate-100 text-slate-600 border-slate-200' },
};

export const ACTION_STATUS_META: Record<string, { label: string; badge: string }> = {
  pending_confirm: { label: '待确认', badge: 'bg-amber-50 text-amber-700 border-amber-200' },
  confirmed: { label: '已确认', badge: 'bg-indigo-50 text-indigo-700 border-indigo-200' },
  in_progress: { label: '进行中', badge: 'bg-blue-50 text-blue-700 border-blue-200' },
  completed: { label: '已完成', badge: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  cancelled: { label: '已取消', badge: 'bg-slate-100 text-slate-500 border-slate-200' },
};

export const MINUTES_STATUS_META: Record<string, { label: string; badge: string }> = {
  draft: { label: '草稿', badge: 'bg-amber-50 text-amber-700 border-amber-200' },
  reviewed: { label: '已审校', badge: 'bg-blue-50 text-blue-700 border-blue-200' },
  published: { label: '已发布', badge: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
};

export const RAG_SOURCE_META: Record<string, { label: string; badge: string }> = {
  transcript: { label: '会议转写', badge: 'bg-blue-50 text-blue-700 border-blue-200' },
  project_doc: { label: '项目资料', badge: 'bg-indigo-50 text-indigo-700 border-indigo-200' },
  historical_minutes: { label: '历史纪要', badge: 'bg-violet-50 text-violet-700 border-violet-200' },
  glossary: { label: '专业术语', badge: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  participant: { label: '参会人信息', badge: 'bg-sky-50 text-sky-700 border-sky-200' },
  template: { label: '会议模板', badge: 'bg-amber-50 text-amber-700 border-amber-200' },
  reference: { label: '参考资料', badge: 'bg-slate-100 text-slate-700 border-slate-200' },
};

export const LANG_LABELS: Record<string, string> = {
  zh: '中文 (ZH)',
  'zh-CN': '中文 (ZH)',
  en: 'English (EN)',
  'en-US': 'English (EN)',
  ja: '日本語 (JA)',
  bilingual: '中英双语',
};

const SPEAKER_PALETTE = [
  { bg: 'bg-indigo-100', text: 'text-indigo-700', border: 'border-indigo-200', dot: 'bg-indigo-500' },
  { bg: 'bg-emerald-100', text: 'text-emerald-700', border: 'border-emerald-200', dot: 'bg-emerald-500' },
  { bg: 'bg-violet-100', text: 'text-violet-700', border: 'border-violet-200', dot: 'bg-violet-500' },
  { bg: 'bg-amber-100', text: 'text-amber-700', border: 'border-amber-200', dot: 'bg-amber-500' },
  { bg: 'bg-rose-100', text: 'text-rose-700', border: 'border-rose-200', dot: 'bg-rose-500' },
  { bg: 'bg-sky-100', text: 'text-sky-700', border: 'border-sky-200', dot: 'bg-sky-500' },
  { bg: 'bg-teal-100', text: 'text-teal-700', border: 'border-teal-200', dot: 'bg-teal-500' },
];

export function getSpeakerColor(speaker: string) {
  let hash = 0;
  for (let i = 0; i < speaker.length; i++) {
    hash = (hash * 31 + speaker.charCodeAt(i)) >>> 0;
  }
  return SPEAKER_PALETTE[hash % SPEAKER_PALETTE.length];
}

export function safeJsonParse<T>(input: unknown, fallback: T): T {
  if (input == null) return fallback;
  if (typeof input !== 'string') return input as T;
  const trimmed = input.trim();
  if (!trimmed) return fallback;
  try {
    return JSON.parse(trimmed) as T;
  } catch {
    return fallback;
  }
}

export function parseMinutesSections(raw: unknown): MinutesSection[] {
  const parsed = safeJsonParse<unknown[]>(raw, []);
  if (!Array.isArray(parsed)) return [];
  return parsed.map((item, idx) => {
    if (typeof item === 'string') {
      return { title: `章节 ${idx + 1}`, points: [item] };
    }
    const obj = item as Record<string, unknown>;
    const pointsRaw = obj.points ?? obj.items ?? obj.bullets;
    const points = Array.isArray(pointsRaw)
      ? pointsRaw.map((p) => (typeof p === 'string' ? p : JSON.stringify(p)))
      : typeof obj.content === 'string'
        ? obj.content.split('\n').filter(Boolean)
        : [];
    return {
      title: String(obj.title ?? obj.heading ?? obj.name ?? `章节 ${idx + 1}`),
      summary: obj.summary ? String(obj.summary) : undefined,
      points,
      timestamp: obj.timestamp ? String(obj.timestamp) : undefined,
    };
  });
}

export function parseMinutesList(raw: unknown): (string | MinutesDecision | MinutesRisk)[] {
  const parsed = safeJsonParse<unknown[]>(raw, []);
  if (!Array.isArray(parsed)) return [];
  return parsed as (string | MinutesDecision | MinutesRisk)[];
}

export function parseToolTraces(raw: unknown): ToolTrace[] {
  const parsed = safeJsonParse<unknown[]>(raw, []);
  if (!Array.isArray(parsed)) return [];
  return parsed.map((t, idx) => {
    const obj = (t && typeof t === 'object' ? t : {}) as Record<string, unknown>;
    return {
      step: typeof obj.step === 'number' ? obj.step : idx + 1,
      tool: String(obj.tool ?? obj.name ?? 'agent_tool'),
      label: obj.label ? String(obj.label) : undefined,
      status: String(obj.status ?? 'completed'),
      duration_ms: typeof obj.duration_ms === 'number' ? obj.duration_ms : undefined,
      summary: obj.summary ? String(obj.summary) : obj.detail ? String(obj.detail) : undefined,
      detail: obj.detail,
    };
  });
}

export function downloadTextFile(filename: string, content: string, mime = 'text/plain;charset=utf-8') {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 5000);
}

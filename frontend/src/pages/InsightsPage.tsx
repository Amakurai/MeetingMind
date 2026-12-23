import React, { useEffect, useMemo, useState } from 'react';
import {
  Activity,
  Calendar,
  CheckSquare,
  ChevronLeft,
  ChevronRight,
  Cpu,
  FileText,
  Loader2,
  PieChart,
  RefreshCw,
  Search,
  Users,
  BookOpen,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AdminAnalytics,
  AgentRunLog,
  DashboardStats,
  Meeting,
  ToolTrace,
} from '../types';
import {
  ACTION_STATUS_META,
  formatDateTime,
  formatSeconds,
  parseToolTraces,
  PRIORITY_META,
  SCENE_META,
} from '../utils/format';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';

const PAGE_SIZE = 15;

const AGENT_TASK_LABELS: Record<string, string> = {
  minutes_pipeline: '纪要生成流水线',
  generate_minutes: '纪要生成流水线',
  voice_qa: '语音/文本会议问答',
  stream_voice_qa: '流式语音会议问答',
  sql_agent: '只读 SQL 数据分析',
  meeting_sql_agent: '只读 SQL 数据分析',
  translate: '双语同传与润色',
  translate_and_polish: '双语同传与润色',
  email_draft: '跟进邮件草稿',
  generate_email_draft: '跟进邮件草稿',
  organize_transcript: '转写口语整理',
  terminology_check: '专业术语纠偏',
  correct_terminology: '专业术语纠偏',
  autonomous_agent: '多工具自主编排 Agent',
  agent_chat: 'AI Agent 对话协同',
  list_workspace_meetings: '会议列表检索',
  send_email: 'SMTP 邮件发送',
  grounding_check: '纪要事实核验',
  admin_audit: '后台管理操作审计',
};

const RUN_STATUS_LABELS: Record<string, string> = {
  completed: '已完成',
  blocked: '已拦截',
  error: '失败',
  failed: '失败',
  running: '进行中',
};

function cleanSummaryText(raw?: string | null): string {
  if (!raw) return '—';
  return raw
    .replace(/[#*`>]+/g, '')
    .replace(/^\s*[-•]\s+/gm, '')
    .replace(/\s+/g, ' ')
    .trim() || '—';
}

const SCENE_HEX: Record<string, string> = {
  meeting: '#6366f1',
  classroom: '#10b981',
  interview: '#f59e0b',
};

const PRIORITY_BAR: Record<string, string> = {
  urgent: 'bg-rose-500',
  high: 'bg-amber-500',
  medium: 'bg-indigo-500',
  low: 'bg-slate-400',
};

const STATUS_BAR: Record<string, string> = {
  pending_confirm: 'bg-amber-400',
  confirmed: 'bg-indigo-500',
  in_progress: 'bg-sky-500',
  completed: 'bg-emerald-500',
  cancelled: 'bg-slate-300',
};

interface InsightsPageProps {
  embedded?: boolean;
}

export const InsightsPage: React.FC<InsightsPageProps> = ({ embedded = false }) => {
  const { notify } = useToast();
  const [loading, setLoading] = useState(true);
  const [dashboard, setDashboard] = useState<DashboardStats | null>(null);
  const [analytics, setAnalytics] = useState<AdminAnalytics | null>(null);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [agentRuns, setAgentRuns] = useState<AgentRunLog[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);

  const [keyword, setKeyword] = useState('');
  const [agentTaskFilter, setAgentTaskFilter] = useState('all');
  const [agentStatusFilter, setAgentStatusFilter] = useState('all');
  const [page, setPage] = useState(1);
  const [selectedRun, setSelectedRun] = useState<AgentRunLog | null>(null);

  const [promptsModalOpen, setPromptsModalOpen] = useState(false);
  const [promptsTab, setPromptsTab] = useState<'prompts' | 'tools'>('prompts');
  const [promptsData, setPromptsData] = useState<
    Array<{
      key?: string;
      name: string;
      description?: string;
      system?: string;
      user?: string;
      label?: string;
      system_zh?: string;
      user_zh?: string;
      variables?: string[];
    }>
  >([]);
  const [toolsData, setToolsData] = useState<
    Array<{
      type: string;
      function: { name: string; description: string; parameters?: Record<string, unknown> };
    }>
  >([]);

  const loadAll = async () => {
    setLoading(true);
    setRunsLoading(true);
    try {
      const [dash, ana, mList, runs] = await Promise.all([
        api.getDashboard().catch(() => null),
        api.getAdminAnalytics().catch(() => null),
        api.listMeetings().catch(() => []),
        api.listAdminAgentRuns({ limit: 120 }).catch(() => []),
      ]);
      setDashboard(dash);
      setAnalytics(ana);
      setMeetings(mList);
      setAgentRuns(runs);
    } catch (err) {
      notify(`加载数据洞察失败：${(err as Error).message}`, 'error');
    } finally {
      setLoading(false);
      setRunsLoading(false);
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  useEffect(() => {
    setPage(1);
  }, [keyword, agentTaskFilter, agentStatusFilter]);

  const meetingMap = useMemo(() => new Map(meetings.map((m) => [m.id, m.title])), [meetings]);

  const filteredRuns = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return agentRuns.filter((log) => {
      if (agentTaskFilter !== 'all' && log.task_type !== agentTaskFilter) return false;
      if (agentStatusFilter !== 'all' && log.status !== agentStatusFilter) return false;
      if (!kw) return true;
      const mTitle = log.meeting_title || (log.meeting_id ? meetingMap.get(log.meeting_id) || '' : '');
      return (
        log.task_type.toLowerCase().includes(kw) ||
        mTitle.toLowerCase().includes(kw) ||
        (log.output_summary || '').toLowerCase().includes(kw) ||
        (log.status || '').toLowerCase().includes(kw)
      );
    });
  }, [agentRuns, keyword, agentTaskFilter, agentStatusFilter, meetingMap]);

  const totalPages = Math.max(1, Math.ceil(filteredRuns.length / PAGE_SIZE));
  const pagedRuns = useMemo(
    () => filteredRuns.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
    [filteredRuns, page]
  );

  const donutSegments = useMemo(() => {
    const list = analytics?.meetings_by_scene || [];
    const total = list.reduce((acc, item) => acc + item.count, 0);
    if (total === 0) return { total: 0, arcs: [] };
    const radius = 42;
    const circumference = 2 * Math.PI * radius;
    let offset = 0;
    const arcs = list.map((item) => {
      const ratio = item.count / total;
      const dash = ratio * circumference;
      const arc = {
        ...item,
        label: item.label || SCENE_META[item.scene_type]?.label || item.scene_type,
        color: SCENE_HEX[item.scene_type] || '#8b5cf6',
        dash,
        gap: circumference - dash,
        offset: -offset,
        pct: Math.round(ratio * 100),
      };
      offset += dash;
      return arc;
    });
    return { total, arcs, circumference };
  }, [analytics]);

  const maxRoomMeetings = Math.max(1, ...(analytics?.room_utilization || []).map((r) => r.meeting_count));
  const maxOrgActivity = Math.max(
    1,
    ...(analytics?.org_activity || []).map((o) => o.meeting_count + o.participant_count)
  );
  const totalActionStatus = Math.max(
    1,
    (analytics?.action_items_by_status || []).reduce((acc, a) => acc + a.count, 0)
  );
  const totalActionPriority = Math.max(
    1,
    (analytics?.action_items_by_priority || []).reduce((acc, a) => acc + a.count, 0)
  );

  const openPromptsModal = () => {
    setPromptsModalOpen(true);
    void Promise.all([api.listAgentPrompts(), api.listAgentTools()])
      .then(([pRes, tRes]) => {
        setPromptsData(pRes.prompts || []);
        setToolsData(tRes.tools || []);
      })
      .catch(() => {});
  };

  const kpis = [
    { label: '会议总数', value: dashboard?.meetings ?? meetings.length, icon: Calendar, color: 'text-indigo-600 bg-indigo-50' },
    { label: '会议纪要', value: dashboard?.minutes ?? 0, icon: FileText, color: 'text-emerald-600 bg-emerald-50' },
    { label: '待办事项', value: dashboard?.action_items ?? 0, icon: CheckSquare, color: 'text-amber-600 bg-amber-50' },
    { label: '知识文档', value: dashboard?.knowledge_documents ?? analytics?.knowledge_doc_count ?? 0, icon: BookOpen, color: 'text-sky-600 bg-sky-50' },
    { label: 'Agent 调度', value: agentRuns.length, icon: Cpu, color: 'text-violet-600 bg-violet-50' },
    { label: '参会人员', value: dashboard?.participants ?? 0, icon: Users, color: 'text-blue-600 bg-blue-50' },
  ];

  const content = (
    <div className="space-y-5">
      {/* KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
        {kpis.map((c) => {
          const Icon = c.icon;
          return (
            <div key={c.label} className="bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft flex items-center gap-3">
              <div className={`w-9 h-9 rounded-xl flex items-center justify-center shrink-0 ${c.color}`}>
                <Icon className="w-4 h-4" />
              </div>
              <div className="min-w-0">
                <div className="text-[11px] text-slate-500 truncate">{c.label}</div>
                <div className="text-lg font-bold font-mono text-slate-900">{c.value}</div>
              </div>
            </div>
          );
        })}
      </div>

      {/* 3 Visualization Cards */}
      {analytics && (
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-col justify-between gap-3">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <PieChart className="w-4 h-4 text-indigo-600" />
                会议场景分布
              </h2>
              <span className="text-[11px] font-mono text-slate-400">
                转写 {analytics.total_transcript_segments} 句 · 音频 {formatSeconds(analytics.total_audio_duration_sec)}
              </span>
            </div>

            <div className="flex items-center gap-5 py-1">
              <div className="relative w-28 h-28 shrink-0">
                <svg viewBox="0 0 100 100" className="w-full h-full -rotate-90">
                  <circle cx="50" cy="50" r="42" fill="none" stroke="#f1f5f9" strokeWidth="13" />
                  {donutSegments.arcs.map((arc) => (
                    <circle
                      key={arc.scene_type}
                      cx="50"
                      cy="50"
                      r="42"
                      fill="none"
                      stroke={arc.color}
                      strokeWidth="13"
                      strokeDasharray={`${arc.dash} ${arc.gap}`}
                      strokeDashoffset={arc.offset}
                    />
                  ))}
                </svg>
                <div className="absolute inset-0 flex flex-col items-center justify-center">
                  <span className="text-lg font-bold font-mono text-slate-900">{donutSegments.total}</span>
                  <span className="text-[10px] text-slate-400">场会议</span>
                </div>
              </div>
              <div className="flex-1 space-y-2 text-xs">
                {donutSegments.arcs.map((arc) => (
                  <div key={arc.scene_type} className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-2 text-slate-700 truncate">
                      <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: arc.color }} />
                      <span className="truncate">{arc.label}</span>
                    </span>
                    <span className="font-mono text-slate-600 shrink-0">
                      {arc.count} <span className="text-slate-400">({arc.pct}%)</span>
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <CheckSquare className="w-4 h-4 text-emerald-600" />
                待办状态与优先级分布
              </h2>
              <span className="text-[11px] font-mono text-slate-400">
                知识 {analytics.knowledge_doc_count} · 术语 {analytics.glossary_count}
              </span>
            </div>

            <div className="space-y-2">
              <div className="text-[10px] font-semibold text-slate-400 uppercase tracking-wider">按流转状态</div>
              {(analytics.action_items_by_status || []).map((row) => {
                const pct = Math.round((row.count / totalActionStatus) * 100);
                const label = ACTION_STATUS_META[row.status]?.label || row.status;
                return (
                  <div key={row.status} className="space-y-1 text-[11px]">
                    <div className="flex items-center justify-between">
                      <span className="text-slate-700 font-medium">{label}</span>
                      <span className="font-mono text-slate-500">
                        {row.count} ({pct}%)
                      </span>
                    </div>
                    <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                      <div
                        className={`h-full rounded-full ${STATUS_BAR[row.status] || 'bg-indigo-500'}`}
                        style={{ width: `${Math.max(4, pct)}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>

            <div className="pt-1 border-t border-slate-100">
              <div className="text-[10px] font-semibold text-slate-400 uppercase tracking-wider mb-1.5">按优先级占比</div>
              <div className="h-2.5 w-full rounded-full overflow-hidden bg-slate-100 flex">
                {(analytics.action_items_by_priority || []).map((row) => {
                  const pct = Math.max(4, Math.round((row.count / totalActionPriority) * 100));
                  return (
                    <div
                      key={row.priority}
                      style={{ width: `${pct}%` }}
                      title={`${PRIORITY_META[row.priority]?.label || row.priority}: ${row.count}`}
                      className={`${PRIORITY_BAR[row.priority] || 'bg-indigo-400'} h-full`}
                    />
                  );
                })}
              </div>
              <div className="flex flex-wrap gap-2 mt-1.5 text-[10px] text-slate-500">
                {(analytics.action_items_by_priority || []).map((row) => (
                  <span key={row.priority} className="inline-flex items-center gap-1 font-mono">
                    <span className={`w-2 h-2 rounded-full ${PRIORITY_BAR[row.priority] || 'bg-indigo-400'}`} />
                    {PRIORITY_META[row.priority]?.label || row.priority}:{row.count}
                  </span>
                ))}
              </div>
            </div>
          </div>

          <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft space-y-3">
            <h2 className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
              <Activity className="w-4 h-4 text-violet-600" />
              会议室使用与组织活跃度排行
            </h2>
            <div className="grid grid-cols-2 gap-3 text-[11px]">
              <div className="space-y-2">
                <div className="text-[10px] font-semibold text-slate-400 uppercase">会议室排期频次</div>
                {(analytics.room_utilization || []).slice(0, 4).map((rm) => {
                  const pct = Math.round((rm.meeting_count / maxRoomMeetings) * 100);
                  return (
                    <div key={rm.room_id} className="space-y-1">
                      <div className="flex items-center justify-between gap-1">
                        <span className="truncate text-slate-700 font-medium">{rm.room_name}</span>
                        <span className="font-mono text-indigo-600 shrink-0">{rm.meeting_count}</span>
                      </div>
                      <div className="h-1.5 rounded-full bg-slate-100 overflow-hidden">
                        <div className="h-full bg-sky-500 rounded-full" style={{ width: `${Math.max(8, pct)}%` }} />
                      </div>
                    </div>
                  );
                })}
              </div>
              <div className="space-y-2">
                <div className="text-[10px] font-semibold text-slate-400 uppercase">组织协作活跃度</div>
                {(analytics.org_activity || []).slice(0, 4).map((org) => {
                  const score = org.meeting_count + org.participant_count;
                  const pct = Math.round((score / maxOrgActivity) * 100);
                  return (
                    <div key={org.organization_id} className="space-y-1">
                      <div className="flex items-center justify-between gap-1">
                        <span className="truncate text-slate-700 font-medium">{org.organization_name}</span>
                        <span className="font-mono text-violet-600 shrink-0">
                          {org.meeting_count}会/{org.participant_count}人
                        </span>
                      </div>
                      <div className="h-1.5 rounded-full bg-slate-100 overflow-hidden">
                        <div className="h-full bg-violet-500 rounded-full" style={{ width: `${Math.max(8, pct)}%` }} />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </section>
      )}

      {/* Agent Run Audit Table */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        <div className="p-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-bold text-slate-800 mr-1 flex items-center gap-1.5">
              <Cpu className="w-4 h-4 text-indigo-600" />
              Agent 运行审计记录
            </span>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索会议或输出摘要..."
                className="h-8 pl-8 pr-3 w-56 rounded-lg border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
              />
            </div>
            <select
              value={agentTaskFilter}
              onChange={(e) => setAgentTaskFilter(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
            >
              <option value="all">全部任务类型</option>
              <option value="generate_minutes">纪要生成流水线</option>
              <option value="autonomous_agent">多工具自主编排 Agent</option>
              <option value="stream_voice_qa">流式语音会议问答</option>
              <option value="meeting_sql_agent">只读 SQL 数据分析</option>
              <option value="translate_and_polish">双语同传与润色</option>
              <option value="generate_email_draft">跟进邮件草稿</option>
              <option value="organize_transcript">转写口语整理</option>
              <option value="correct_terminology">专业术语纠偏</option>
              <option value="admin_audit">后台管理操作审计</option>
            </select>
            <select
              value={agentStatusFilter}
              onChange={(e) => setAgentStatusFilter(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
            >
              <option value="all">全部执行状态</option>
              <option value="completed">执行完成 (completed)</option>
              <option value="blocked">安全拦截 (blocked)</option>
            </select>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={openPromptsModal}
              className="h-8 px-3 rounded-lg border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1"
            >
              <Cpu className="w-3.5 h-3.5" /> 提示词与工具库
            </button>
            <button
              type="button"
              onClick={() => void loadAll()}
              disabled={runsLoading}
              className="h-8 px-3 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${runsLoading ? 'animate-spin text-indigo-600' : ''}`} />
              刷新审计日志
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          {loading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-slate-500 text-xs">
              <Loader2 className="w-4 h-4 animate-spin" /> 加载运行审计日志...
            </div>
          ) : (
            <table className="w-full text-xs text-left">
              <thead className="bg-slate-50 text-slate-500 border-b border-slate-100">
                <tr>
                  <th className="px-4 py-2.5 font-semibold">任务类型</th>
                  <th className="px-4 py-2.5 font-semibold">关联会议</th>
                  <th className="px-4 py-2.5 font-semibold">状态</th>
                  <th className="px-4 py-2.5 font-semibold">输出摘要</th>
                  <th className="px-4 py-2.5 font-semibold">步骤数</th>
                  <th className="px-4 py-2.5 font-semibold">时间</th>
                  <th className="px-4 py-2.5 font-semibold text-right">详情</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedRuns.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="px-4 py-10 text-center text-slate-400">
                      暂无符合条件的 Agent 运行审计记录
                    </td>
                  </tr>
                ) : (
                  pagedRuns.map((log) => {
                    const traces = parseToolTraces(log.tool_traces ?? log.tool_traces_json);
                    const mTitle =
                      log.meeting_title || (log.meeting_id ? meetingMap.get(log.meeting_id) || `会议 #${log.meeting_id}` : '全局');
                    return (
                      <tr key={log.id} className="hover:bg-slate-50/70">
                        <td className="px-4 py-2.5 font-medium text-slate-800 whitespace-nowrap">
                          {AGENT_TASK_LABELS[log.task_type] || log.task_type}
                        </td>
                        <td className="px-4 py-2.5 text-slate-600 max-w-[200px] truncate">{mTitle}</td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <span
                            className={`px-2 py-0.5 rounded-full text-[10px] font-medium border ${
                              log.status === 'blocked' || log.status === 'error' || log.status === 'failed'
                                ? 'bg-rose-50 text-rose-700 border-rose-200'
                                : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                            }`}
                          >
                            {RUN_STATUS_LABELS[log.status] || log.status}
                          </span>
                        </td>
                        <td
                          className="px-4 py-2.5 text-slate-600 max-w-md truncate"
                          title={cleanSummaryText(log.output_summary)}
                        >
                          {cleanSummaryText(log.output_summary)}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-slate-500">{traces.length} 步</td>
                        <td className="px-4 py-2.5 font-mono text-slate-400 whitespace-nowrap">
                          {formatDateTime(log.created_at)}
                        </td>
                        <td className="px-4 py-2.5 text-right whitespace-nowrap">
                          <button
                            type="button"
                            onClick={() => setSelectedRun(log)}
                            className="text-[11px] text-indigo-600 hover:underline font-medium"
                          >
                            查看完整调用详情 →
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          )}
        </div>

        {filteredRuns.length > PAGE_SIZE && (
          <div className="px-4 py-3 border-t border-slate-100 bg-slate-50/50 flex items-center justify-between text-xs text-slate-600">
            <span>
              共 <span className="font-mono font-semibold text-slate-800">{filteredRuns.length}</span> 条记录 · 第{' '}
              <span className="font-mono font-semibold text-slate-800">{page}</span> / {totalPages} 页
            </span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setPage((p) => Math.max(1, p - 1))}
                disabled={page <= 1}
                className="h-7 px-2.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 disabled:opacity-40 inline-flex items-center gap-1"
              >
                <ChevronLeft className="w-3.5 h-3.5" /> 上一页
              </button>
              <button
                type="button"
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                disabled={page >= totalPages}
                className="h-7 px-2.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 disabled:opacity-40 inline-flex items-center gap-1"
              >
                下一页 <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Prompts & Tools Viewer Modal */}
      <Modal
        open={promptsModalOpen}
        onClose={() => setPromptsModalOpen(false)}
        size="xl"
        title="提示词工程模板库 & 注册 Agent 工具 Schema"
      >
        <div className="space-y-4 text-xs">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setPromptsTab('prompts')}
              className={`px-3 py-1.5 rounded-lg font-medium ${
                promptsTab === 'prompts' ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-600'
              }`}
            >
              大模型提示词模板 ({promptsData.length})
            </button>
            <button
              type="button"
              onClick={() => setPromptsTab('tools')}
              className={`px-3 py-1.5 rounded-lg font-medium ${
                promptsTab === 'tools' ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-600'
              }`}
            >
              Agent Function-Calling 工具 ({toolsData.length})
            </button>
          </div>
          {promptsTab === 'prompts' ? (
            <div className="space-y-3 max-h-[60vh] overflow-y-auto pr-1">
              {promptsData.map((p) => {
                const sysPrompt = p.system || p.system_zh || '';
                const userPrompt = p.user || p.user_zh || '';
                const badgeKey = p.key || p.name;
                return (
                  <div key={badgeKey} className="rounded-xl border border-slate-200 p-3.5 space-y-2 bg-white">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-slate-900">{p.label || p.name}</span>
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-indigo-50 text-indigo-700">
                        {badgeKey}
                      </span>
                    </div>
                    {p.description && <p className="text-slate-600 leading-relaxed">{p.description}</p>}
                    {p.variables && p.variables.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="text-[10px] text-slate-400">模板变量：</span>
                        {p.variables.map((v) => (
                          <span
                            key={v}
                            className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-mono text-[10px]"
                          >
                            {`{${v}}`}
                          </span>
                        ))}
                      </div>
                    )}
                    {sysPrompt && (
                      <div className="space-y-1">
                        <div className="text-[10px] font-semibold text-slate-500 uppercase tracking-wide">
                          System Prompt
                        </div>
                        <pre className="p-2.5 rounded-lg bg-slate-50 border border-slate-100 text-[11px] text-slate-700 whitespace-pre-wrap font-mono">
                          {sysPrompt}
                        </pre>
                      </div>
                    )}
                    {userPrompt && (
                      <div className="space-y-1">
                        <div className="text-[10px] font-semibold text-slate-500 uppercase tracking-wide">
                          User Template
                        </div>
                        <pre className="p-2.5 rounded-lg bg-indigo-50/40 border border-indigo-100 text-[11px] text-slate-700 whitespace-pre-wrap font-mono">
                          {userPrompt}
                        </pre>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="space-y-2.5 max-h-[60vh] overflow-y-auto pr-1">
              {toolsData.map((t) => (
                <div key={t.function.name} className="rounded-xl border border-slate-200 p-3.5 space-y-1.5 bg-white">
                  <div className="font-mono font-semibold text-indigo-700">{t.function.name}</div>
                  <div className="text-slate-700">{t.function.description}</div>
                  {t.function.parameters && (
                    <pre className="p-2 rounded-lg bg-slate-950 text-slate-200 font-mono text-[10px] overflow-x-auto">
                      {JSON.stringify(t.function.parameters, null, 2)}
                    </pre>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      </Modal>

      {/* Agent Run Detail Modal */}
      <Modal
        open={Boolean(selectedRun)}
        onClose={() => setSelectedRun(null)}
        size="lg"
        title={
          selectedRun
            ? `Agent 运行审计详情 · #${selectedRun.id} (${AGENT_TASK_LABELS[selectedRun.task_type] || selectedRun.task_type})`
            : 'Agent 运行详情'
        }
      >
        {selectedRun && (
          <div className="space-y-4 text-xs">
            <div className="grid grid-cols-2 gap-3 rounded-xl bg-slate-50 border border-slate-200/80 p-3">
              <div>
                <span className="text-slate-400">执行时间：</span>
                <span className="font-mono text-slate-800">{formatDateTime(selectedRun.created_at)}</span>
              </div>
              <div>
                <span className="text-slate-400">执行状态：</span>
                <span className="font-semibold text-slate-800">{selectedRun.status}</span>
              </div>
              <div className="col-span-2">
                <span className="text-slate-400">输入摘要：</span>
                <span className="text-slate-800">{selectedRun.input_summary || '—'}</span>
              </div>
              <div className="col-span-2">
                <span className="text-slate-400">输出摘要：</span>
                <span className="text-slate-800 whitespace-pre-wrap">{selectedRun.output_summary || '—'}</span>
              </div>
            </div>

            <div className="space-y-2">
              <div className="font-semibold text-slate-800">工具调用轨迹（Tool Traces）</div>
              {(() => {
                const traces: ToolTrace[] = parseToolTraces(selectedRun.tool_traces ?? selectedRun.tool_traces_json);
                if (traces.length === 0) {
                  return <div className="text-slate-400">无详细轨迹记录</div>;
                }
                return (
                  <div className="space-y-2 max-h-[45vh] overflow-y-auto">
                    {traces.map((tr, i) => (
                      <div key={i} className="rounded-xl border border-slate-200 p-3 space-y-1 bg-white">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-indigo-700">
                            #{tr.step ?? i + 1} {tr.tool}
                          </span>
                          <span className="font-mono text-[11px] text-slate-500">
                            {tr.status || 'completed'}
                            {tr.duration_ms !== undefined ? ` · ${tr.duration_ms}ms` : ''}
                          </span>
                        </div>
                        {tr.summary && <div className="text-slate-700">{tr.summary}</div>}
                        {tr.detail !== undefined && (
                          <pre className="mt-1 p-2 rounded-lg bg-slate-950 text-slate-200 font-mono text-[11px] overflow-x-auto">
                            {JSON.stringify(tr.detail, null, 2)}
                          </pre>
                        )}
                      </div>
                    ))}
                  </div>
                );
              })()}
            </div>
          </div>
        )}
      </Modal>
    </div>
  );

  if (embedded) return content;

  return (
    <div className="p-6 max-w-[1440px] w-full mx-auto space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-900">数据洞察与审计</h1>
          <p className="text-xs text-slate-500 mt-1">
            全局会议场景、待办流转与资源使用可视化看板，以及 AI Agent 调用轨迹审计与提示词/工具定义库
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadAll()}
          disabled={loading}
          className="h-9 px-3.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 inline-flex items-center gap-1.5"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-indigo-600' : ''}`} />
          刷新数据
        </button>
      </div>
      {content}
    </div>
  );
};

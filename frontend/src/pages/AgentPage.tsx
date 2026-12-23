import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Bot,
  CheckCircle2,
  Copy,
  Cpu,
  Database,
  Download,
  ExternalLink,
  Link2,
  Loader2,
  Mic,
  MicOff,
  RefreshCw,
  Send,
  Settings,
  Sparkles,
  Trash2,
  Wrench,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AgentChatMessage,
  AgentRunLog,
  HealthInfo,
  Meeting,
  QACitation,
  SqlResultData,
  ToolTrace,
} from '../types';
import { formatDateTime, MEETING_STATUS_META } from '../utils/format';
import { copyToClipboard, saveTextFile } from '../utils/desktop';
import { createSingleShotVoiceRecorder, type SingleShotRecorderHandle } from '../utils/wavRecorder';
import { MarkdownRenderer } from '../components/MarkdownRenderer';
import { useToast } from '../components/Toast';
import type { WorkbenchTab } from './WorkbenchPage';

interface AgentPageProps {
  initialMeetingId?: number | null;
  activeWorkbenchMeeting?: Pick<Meeting, 'id' | 'title'> | null;
  health?: HealthInfo | null;
  onOpenMeeting: (meetingId: number, tab?: WorkbenchTab) => void;
  onOpenSettings: () => void;
}

const GLOBAL_PRESETS: Array<{ label: string; prompt: string }> = [
  {
    label: '汇总最近会议进展',
    prompt: '列出最近的会议清单，并汇总每场会议的纪要和待办进展',
  },
  {
    label: '统计待确认待办',
    prompt: '统计全部会议中尚未确认和高优先级的待办事项清单',
  },
  {
    label: '检索知识库资料',
    prompt: '检索知识库中与当前核心项目相关的方案资料和专业术语',
  },
  {
    label: '会议室使用分析',
    prompt: '统计各会议室的使用次数和会议场景分布',
  },
];

const MEETING_PRESETS: Array<{ label: string; prompt: string }> = [
  {
    label: '一键全流程闭环',
    prompt: '全链路处理本次会议：整理转写、术语纠偏、生成纪要并抽取待办、双语翻译润色，最后起草跟进邮件',
  },
  {
    label: '生成纪要与待办',
    prompt: '整理当前会议转写并修正专业术语，然后生成结构化会议纪要并提取待办事项',
  },
  {
    label: '总结核心决议与风险',
    prompt: '结合本次会议转写与纪要，帮我总结核心决议、关键风险点以及需要重点跟进的负责人',
  },
  {
    label: '起草中英跟进邮件',
    prompt: '将会议转写和纪要翻译润色为双语，并基于决议和待办起草一封跟进邮件草稿',
  },
];

const CAPABILITY_ITEMS: Array<{ name: string; desc: string; needsMeeting: boolean }> = [
  { name: '会议列表检索', desc: '全局查看各会议状态与进度', needsMeeting: false },
  { name: '混合 RAG 检索', desc: '跨 5 类知识源检索方案与术语', needsMeeting: false },
  { name: '只读 SQL 分析', desc: '跨会议统计待办、参会人与会议室', needsMeeting: false },
  { name: '转写原话溯源', desc: '按时间戳检索单场会议发言原句', needsMeeting: true },
  { name: '转写口语整理', desc: '去除口水词并顺滑标点断句', needsMeeting: true },
  { name: '专业术语纠偏', desc: '基于术语表自动修正同音错字', needsMeeting: true },
  { name: '结构化纪要生成', desc: '自动生成带版本号的会议纪要', needsMeeting: true },
  { name: '行动待办抽取', desc: '提取责任人、截止日期与优先级', needsMeeting: true },
  { name: '双语翻译润色', desc: '术语感知翻译转写与纪要全文', needsMeeting: true },
  { name: '跟进邮件草稿', desc: '生成可发送/导出 .eml 的邮件', needsMeeting: true },
];

export const AgentPage: React.FC<AgentPageProps> = ({
  initialMeetingId = null,
  activeWorkbenchMeeting = null,
  health,
  onOpenMeeting,
  onOpenSettings,
}) => {
  const { notify } = useToast();
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [recentRuns, setRecentRuns] = useState<AgentRunLog[]>([]);
  const [selectedMeetingId, setSelectedMeetingId] = useState<number | null>(initialMeetingId ?? null);
  const [allowActions, setAllowActions] = useState(true);
  const [messages, setMessages] = useState<AgentChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [loadingMeta, setLoadingMeta] = useState(false);
  const [listening, setListening] = useState(false);
  const [voiceTranscribing, setVoiceTranscribing] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const feedRef = useRef<HTMLDivElement | null>(null);
  const voiceRecorderRef = useRef<SingleShotRecorderHandle | null>(null);

  useEffect(() => {
    if (initialMeetingId !== undefined && initialMeetingId !== null) {
      setSelectedMeetingId(initialMeetingId);
    }
  }, [initialMeetingId]);

  const loadWorkspaceMeta = useCallback(async () => {
    setLoadingMeta(true);
    try {
      const [mList, runsList] = await Promise.all([
        api.listMeetings().catch(() => [] as Meeting[]),
        api.listAdminAgentRuns({ limit: 15 }).catch(() => [] as AgentRunLog[]),
      ]);
      setMeetings(mList);
      setRecentRuns(runsList);
    } finally {
      setLoadingMeta(false);
    }
  }, []);

  useEffect(() => {
    void loadWorkspaceMeta();
  }, [loadWorkspaceMeta]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      voiceRecorderRef.current?.cancel();
      voiceRecorderRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (feedRef.current) {
      feedRef.current.scrollTop = feedRef.current.scrollHeight;
    }
  }, [messages]);

  const selectedMeeting = useMemo(
    () => meetings.find((m) => m.id === selectedMeetingId) || null,
    [meetings, selectedMeetingId]
  );

  const presets = selectedMeetingId !== null ? MEETING_PRESETS : GLOBAL_PRESETS;
  const isExternalLlm = health?.llm_mode === 'configured' || health?.llm_mode === 'external_llm';
  const modelLabel = isExternalLlm ? health?.llm_model || '外部大模型' : '离线规则引擎';

  const handleCopy = async (text: string) => {
    const ok = await copyToClipboard(text);
    notify(ok ? '已复制 Agent 回复内容' : '复制失败，请手动复制', ok ? 'success' : 'error');
  };

  const handleExportChat = async () => {
    if (messages.length === 0) return;
    const lines = ['# MeetingMind AI Agent 对话与执行记录', ''];
    messages.forEach((m) => {
      lines.push(`## ${m.role === 'user' ? '用户' : 'AI Agent'} · ${m.scopeLabel || '全局工作区'} (${m.createdAt})`);
      if (m.traces && m.traces.length > 0) {
        lines.push('', '**工具调用轨迹：**');
        m.traces.forEach((tr) => {
          lines.push(`- \`${tr.label || tr.tool}\`${tr.duration_ms != null ? ` (${tr.duration_ms}ms)` : ''}：${tr.summary || ''}`);
        });
      }
      lines.push('', m.content || '（空）', '');
    });
    const res = await saveTextFile(`MeetingMind_Agent_${Date.now()}.md`, lines.join('\n'), 'text/markdown;charset=utf-8');
    if (res.cancelled) return;
    notify(res.ok ? '对话记录已导出 (Markdown)' : res.error || '导出失败', res.ok ? 'success' : 'error');
  };

  const toggleVoiceInput = async () => {
    if (sending || voiceTranscribing) return;
    if (listening && voiceRecorderRef.current) {
      const handle = voiceRecorderRef.current;
      voiceRecorderRef.current = null;
      setListening(false);
      setVoiceTranscribing(true);
      try {
        const wav = await handle.stop();
        if (!wav) {
          notify('录音时间过短，未捕获到有效语音', 'info');
          return;
        }
        const res = await api.transcribeAudioSnippet(wav, 'zh');
        if (res.status === 'transcribed' && res.text.trim()) {
          const text = res.text.trim();
          setInput((prev) => (prev.trim() ? `${prev.trim()} ${text}` : text));
          notify('语音已识别，按 Enter 即可发送给 AI Agent', 'success');
        } else {
          notify(res.message || '未识别到清晰语音，请检查 ASR 设置或改用文字输入', 'info');
        }
      } catch (err) {
        notify(`语音识别失败：${(err as Error).message}`, 'error');
      } finally {
        setVoiceTranscribing(false);
      }
      return;
    }

    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      notify('当前环境不支持麦克风录音，请直接输入文字交流', 'info');
      return;
    }
    try {
      const handle = await createSingleShotVoiceRecorder();
      voiceRecorderRef.current = handle;
      setListening(true);
      notify('正在录音，讲完后再次点击麦克风按钮自动识别', 'info');
    } catch {
      notify('无法打开麦克风，请检查浏览器权限后重试', 'error');
    }
  };

  const handleSend = async (overrideText?: string) => {
    const text = (overrideText ?? input).trim();
    if (!text || sending) return;

    const now = new Date().toLocaleTimeString('zh-CN', { hour12: false });
    const scopeLabel = selectedMeeting
      ? `#${selectedMeeting.id} ${selectedMeeting.title}`
      : '全局工作区';

    const userMsg: AgentChatMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: text,
      scopeLabel,
      createdAt: now,
    };
    const assistantId = `a-${Date.now() + 1}`;
    const assistantMsg: AgentChatMessage = {
      id: assistantId,
      role: 'assistant',
      content: '',
      scopeLabel,
      traces: [],
      streaming: true,
      createdAt: now,
    };

    const historyPayload = messages
      .filter((m) => !m.streaming && !m.error && m.content.trim())
      .slice(-10)
      .map((m) => ({ role: m.role, content: m.content.slice(0, 1200) }));

    setMessages((prev) => [...prev, userMsg, assistantMsg]);
    if (!overrideText) setInput('');
    setSending(true);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    try {
      const res = await api.chatWithAgent(
        {
          message: text,
          meeting_id: selectedMeetingId,
          history: historyPayload,
          max_steps: 6,
          allow_actions: allowActions,
        },
        (stepIndex, trace) => {
          setMessages((prev) =>
            prev.map((m) => {
              if (m.id !== assistantId) return m;
              const nextTraces = [...(m.traces || [])];
              nextTraces[stepIndex] = trace;
              return { ...m, traces: nextTraces.filter(Boolean) };
            })
          );
        },
        ctrl.signal
      );

      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? {
                ...m,
                content: res.answer || '已完成处理。',
                mode: res.mode,
                traces: res.tool_traces?.length ? res.tool_traces : m.traces,
                artifacts: res.artifacts,
                mutated: res.mutated,
                resolvedMeetingId: res.resolved_meeting_id ?? selectedMeetingId,
                resolvedMeetingTitle: res.resolved_meeting_title ?? selectedMeeting?.title ?? null,
                streaming: false,
              }
            : m
        )
      );

      if (res.mutated) {
        notify('Agent 任务执行完成，会议内容已同步更新', 'success');
      }
      void api
        .listAdminAgentRuns({ limit: 15 })
        .then((runsList) => setRecentRuns(runsList))
        .catch(() => {});
    } catch (err) {
      if ((err as Error).name === 'AbortError') return;
      const errMsg = (err as Error).message || 'AI Agent 执行失败';
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? {
                ...m,
                content: `请求未能完成：${errMsg}`,
                error: true,
                streaming: false,
              }
            : m
        )
      );
      notify(errMsg, 'error');
    } finally {
      abortRef.current = null;
      setSending(false);
    }
  };

  const renderArtifactsSummary = (msg: AgentChatMessage) => {
    const artifacts = msg.artifacts || {};
    const badges: Array<{ label: string; tone: string }> = [];
    const minutesArt = artifacts.minutes as { version?: number } | undefined;
    if (minutesArt && typeof minutesArt === 'object') {
      badges.push({ label: `纪要 v${minutesArt.version ?? 1} 已更新`, tone: 'bg-emerald-50 text-emerald-700 border-emerald-200' });
    }
    if (typeof artifacts.action_items_count === 'number') {
      badges.push({ label: `待办 ${artifacts.action_items_count} 条`, tone: 'bg-indigo-50 text-indigo-700 border-indigo-200' });
    }
    const transArt = artifacts.translation as { translated_segments?: number } | undefined;
    if (transArt && typeof transArt === 'object') {
      badges.push({ label: `已翻译 ${transArt.translated_segments ?? 0} 句`, tone: 'bg-violet-50 text-violet-700 border-violet-200' });
    }
    if (artifacts.email_draft && typeof artifacts.email_draft === 'object') {
      badges.push({ label: '跟进邮件草稿已生成', tone: 'bg-emerald-50 text-emerald-700 border-emerald-200' });
    }
    const sqlArt = artifacts.sql_result as SqlResultData | undefined;
    const ragArt = artifacts.rag_citations as QACitation[] | undefined;

    return (
      <div className="space-y-2.5">
        {badges.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {badges.map((b, i) => (
              <span key={i} className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${b.tone}`}>
                {b.label}
              </span>
            ))}
          </div>
        )}

        {sqlArt && sqlArt.sql && (
          <div className="rounded-xl border border-indigo-200/90 bg-white overflow-hidden">
            <div className="px-3 py-1.5 bg-indigo-50/70 border-b border-indigo-100 flex items-center justify-between text-[11px]">
              <span className="font-semibold text-indigo-800 inline-flex items-center gap-1">
                <Database className="w-3.5 h-3.5 text-indigo-600" />
                SQL 只读查询结果
              </span>
              <span className="font-mono text-[10px] text-indigo-600">
                {sqlArt.row_count ?? sqlArt.rows?.length ?? 0} 行
              </span>
            </div>
            <pre className="px-3 py-2 bg-slate-900 text-emerald-300 font-mono text-[11px] overflow-x-auto">
              {sqlArt.sql}
            </pre>
            {sqlArt.columns && sqlArt.columns.length > 0 && Array.isArray(sqlArt.rows) && sqlArt.rows.length > 0 && (
              <div className="overflow-x-auto max-h-48">
                <table className="w-full text-left border-collapse text-[11px]">
                  <thead>
                    <tr className="bg-slate-50 border-b border-slate-200 text-slate-600">
                      {sqlArt.columns.map((col) => (
                        <th key={col} className="px-2.5 py-1.5 font-semibold whitespace-nowrap">
                          {col}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {sqlArt.rows.slice(0, 12).map((row, rIdx) => {
                      const cells = Array.isArray(row)
                        ? row
                        : sqlArt.columns.map((c) => (row as Record<string, unknown>)[c]);
                      return (
                        <tr key={rIdx} className="hover:bg-slate-50">
                          {cells.map((val, cIdx) => (
                            <td key={cIdx} className="px-2.5 py-1.5 text-slate-700 whitespace-nowrap">
                              {val == null ? '—' : String(val)}
                            </td>
                          ))}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        {Array.isArray(ragArt) && ragArt.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {ragArt.slice(0, 4).map((cit, i) => (
              <span
                key={i}
                title={cit.snippet || cit.title}
                className="px-2 py-0.5 rounded-md bg-slate-50 border border-slate-200 text-[11px] text-slate-600 truncate max-w-[260px]"
              >
                参考：{cit.title || '知识库片段'}
              </span>
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="flex-1 flex flex-col min-h-screen bg-slate-50">
      {/* Header */}
      <header className="bg-white border-b border-slate-200/80 px-6 py-4 sticky top-0 z-10">
        <div className="max-w-[1440px] mx-auto flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-indigo-600 to-violet-600 text-white flex items-center justify-center shadow-sm shrink-0">
                <Bot className="w-4 h-4" />
              </div>
              <h1 className="text-lg font-bold text-slate-900">AI Agent 助手</h1>
              <span
                className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                  isExternalLlm
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : 'bg-amber-50 text-amber-700 border-amber-200'
                }`}
              >
                {modelLabel}
              </span>
            </div>
            <p className="text-xs text-slate-500 mt-1">
              独立对话与任务调度模块：可跨会议交流沟通、执行只读 SQL/RAG 分析，或绑定单场会议一键调度 9 大执行工具。
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={onOpenSettings}
              className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5"
            >
              <Settings className="w-3.5 h-3.5 text-slate-500" />
              模型设置
            </button>
            <button
              type="button"
              disabled={sending || messages.length === 0}
              onClick={() => void handleExportChat()}
              className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-indigo-50 hover:border-indigo-200 hover:text-indigo-700 text-slate-600 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <Download className="w-3.5 h-3.5" />
              导出对话
            </button>
            <button
              type="button"
              disabled={sending || messages.length === 0}
              onClick={() => {
                setMessages([]);
                notify('对话历史已清空', 'info');
              }}
              className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-rose-50 hover:border-rose-200 hover:text-rose-700 text-slate-600 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              清空对话
            </button>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <div className="flex-1 max-w-[1440px] w-full mx-auto px-6 py-4 flex flex-col gap-4 min-h-0">
        {/* Scope & Permission Control Strip */}
        <div className="bg-white rounded-2xl border border-slate-200/80 px-4 py-3 flex flex-wrap items-center gap-3 shadow-xs">
          <label htmlFor="agent-scope-select" className="text-xs font-semibold text-slate-700 shrink-0">
            对话范围
          </label>
          <select
            id="agent-scope-select"
            aria-label="对话范围"
            value={selectedMeetingId ?? ''}
            disabled={sending}
            onChange={(e) => setSelectedMeetingId(e.target.value ? Number(e.target.value) : null)}
            className="flex-1 min-w-[240px] h-9 px-3 rounded-xl border border-slate-200 bg-slate-50/70 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
          >
            <option value="">全局工作区（跨会议问答 · SQL 分析 · 知识库检索）</option>
            {meetings.map((m) => {
              const st = MEETING_STATUS_META[m.status]?.label || m.status;
              return (
                <option key={m.id} value={m.id}>
                  #{m.id} {m.title} ({st})
                </option>
              );
            })}
          </select>

          <button
            type="button"
            onClick={() => void loadWorkspaceMeta()}
            disabled={loadingMeta}
            title="刷新会议列表与运行记录"
            className="h-9 w-9 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-500 flex items-center justify-center shrink-0"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingMeta ? 'animate-spin' : ''}`} />
          </button>

          {activeWorkbenchMeeting && activeWorkbenchMeeting.id !== selectedMeetingId && (
            <button
              type="button"
              disabled={sending}
              onClick={() => {
                setSelectedMeetingId(activeWorkbenchMeeting.id);
                notify(`已绑定当前工作台会议：${activeWorkbenchMeeting.title || `#${activeWorkbenchMeeting.id}`}`, 'info');
              }}
              title={`一键切换对话范围至当前工作台打开的会议：${activeWorkbenchMeeting.title || `#${activeWorkbenchMeeting.id}`}`}
              className="h-9 px-3 rounded-xl border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 text-xs font-medium inline-flex items-center gap-1.5 shrink-0 disabled:opacity-50"
            >
              <Link2 className="w-3.5 h-3.5" />
              绑定工作台会议
            </button>
          )}

          {selectedMeetingId !== null && (
            <button
              type="button"
              onClick={() => onOpenMeeting(selectedMeetingId, 'transcript')}
              className="h-9 px-3 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 shrink-0"
            >
              <ExternalLink className="w-3.5 h-3.5" />
              进入工作台
            </button>
          )}

          <label className="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer select-none pl-1">
            <input
              type="checkbox"
              checked={allowActions}
              disabled={sending}
              onChange={(e) => setAllowActions(e.target.checked)}
              className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
            />
            允许执行写入工具
          </label>
        </div>

        {/* Split Chat + Right Capabilities Rail */}
        <div className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 min-h-[540px]">
          {/* Left Chat Stream & Composer */}
          <section className="lg:col-span-8 xl:col-span-9 bg-white rounded-2xl border border-slate-200/80 shadow-xs flex flex-col overflow-hidden min-h-[540px]">
            <div ref={feedRef} className="flex-1 overflow-y-auto p-5 space-y-4 bg-slate-50/40">
              {messages.length === 0 ? (
                <div className="max-w-2xl mx-auto py-8 text-center space-y-4">
                  <div className="w-12 h-12 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center mx-auto">
                    <Sparkles className="w-6 h-6" />
                  </div>
                  <div className="space-y-1.5">
                    <h2 className="text-base font-bold text-slate-900">你好，我是 MeetingMind AI Agent</h2>
                    <p className="text-xs text-slate-500 leading-relaxed">
                      你可以像日常沟通一样直接发消息给我：在 <span className="font-medium text-slate-700">全局工作区</span> 跨会议查进度、统计待办和检索知识库；
                      或在上方绑定一场具体会议，直接让我整理转写、纠偏术语、生成纪要、双语翻译并起草跟进邮件。
                    </p>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-2 text-left">
                    {presets.map((p) => (
                      <button
                        key={p.label}
                        type="button"
                        onClick={() => void handleSend(p.prompt)}
                        className="p-3 rounded-xl bg-white border border-slate-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-all shadow-2xs"
                      >
                        <div className="text-xs font-semibold text-slate-800">{p.label}</div>
                        <div className="text-[11px] text-slate-500 mt-1 line-clamp-2">{p.prompt}</div>
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                messages.map((msg) => (
                  <div
                    key={msg.id}
                    className={`flex flex-col ${msg.role === 'user' ? 'items-end' : 'items-start'}`}
                  >
                    {msg.role === 'user' ? (
                      <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-indigo-600 text-white px-4 py-2.5 shadow-xs space-y-1">
                        <div className="text-[10px] text-indigo-200 flex items-center justify-between gap-4">
                          <span>我 · {msg.scopeLabel}</span>
                          <span>{msg.createdAt}</span>
                        </div>
                        <div className="text-xs leading-relaxed whitespace-pre-wrap">{msg.content}</div>
                      </div>
                    ) : (
                      <div className="w-full rounded-2xl rounded-tl-sm bg-white border border-slate-200/90 p-4 shadow-2xs space-y-3">
                        {/* Agent Card Header */}
                        <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="px-2 py-0.5 rounded-full bg-indigo-50 border border-indigo-200 text-indigo-700 text-[11px] font-semibold">
                              AI Agent
                            </span>
                            <span className="text-[11px] text-slate-500">
                              {msg.resolvedMeetingId
                                ? `会议 #${msg.resolvedMeetingId}${msg.resolvedMeetingTitle ? ` · ${msg.resolvedMeetingTitle}` : ''}`
                                : msg.scopeLabel || '全局工作区'}
                            </span>
                            {msg.mode && (
                              <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[10px] font-medium">
                                {msg.mode === 'llm_function_calling' ? '大模型自主规划' : '本地规则引擎'}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            <span className="text-[10px] text-slate-400">{msg.createdAt}</span>
                            {msg.resolvedMeetingId && !msg.streaming && (
                              <button
                                type="button"
                                onClick={() =>
                                  onOpenMeeting(
                                    msg.resolvedMeetingId!,
                                    msg.artifacts?.minutes ? 'minutes' : 'transcript'
                                  )
                                }
                                className="px-2.5 py-1 rounded-lg bg-indigo-50 hover:bg-indigo-100 border border-indigo-200 text-indigo-700 text-[11px] font-medium inline-flex items-center gap-1"
                              >
                                <ExternalLink className="w-3 h-3" />
                                {msg.mutated ? '查看更新后的工作台' : '前往工作台'}
                              </button>
                            )}
                            {!msg.streaming && msg.content && (
                              <button
                                type="button"
                                onClick={() => void handleCopy(msg.content)}
                                title="复制回复内容"
                                className="p-1 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-slate-100"
                              >
                                <Copy className="w-3.5 h-3.5" />
                              </button>
                            )}
                          </div>
                        </div>

                        {/* Tool Traces */}
                        {msg.traces && msg.traces.length > 0 && (
                          <div className="rounded-xl bg-slate-50 border border-slate-200/80 p-2.5 space-y-1.5">
                            <div className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
                              <Cpu className="w-3.5 h-3.5 text-indigo-500" />
                              工具调度轨迹（{msg.traces.length} 步）
                            </div>
                            <div className="space-y-1">
                              {msg.traces.map((tr, idx) => (
                                <div
                                  key={`${tr.step ?? idx}-${tr.tool}`}
                                  className="flex items-center justify-between gap-2 px-2.5 py-1 rounded-lg bg-white border border-slate-200/70 text-[11px]"
                                >
                                  <span className="inline-flex items-center gap-1.5 min-w-0">
                                    {tr.status === 'running' ? (
                                      <Loader2 className="w-3 h-3 animate-spin text-indigo-600 shrink-0" />
                                    ) : tr.status === 'error' ? (
                                      <AlertCircle className="w-3 h-3 text-rose-500 shrink-0" />
                                    ) : (
                                      <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
                                    )}
                                    <span className="font-semibold text-slate-700 shrink-0">
                                      {tr.label || tr.tool}
                                    </span>
                                    <span className="text-slate-500 truncate">{tr.summary}</span>
                                  </span>
                                  {tr.status !== 'running' && tr.duration_ms !== undefined && (
                                    <span className="font-mono text-[10px] text-slate-400 shrink-0">
                                      {tr.duration_ms}ms
                                    </span>
                                  )}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                        {/* Markdown Body */}
                        {msg.content ? (
                          <MarkdownRenderer content={msg.content} compact />
                        ) : (
                          <div className="inline-flex items-center gap-2 text-xs text-slate-400">
                            <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-500" />
                            正在理解你的需求并规划执行步骤...
                          </div>
                        )}

                        {/* Artifacts, SQL Table & Citations */}
                        {!msg.streaming && msg.artifacts && renderArtifactsSummary(msg)}
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>

            {/* Context-aware Quick Prompt Chips */}
            <div className="px-4 pt-2.5 pb-1 border-t border-slate-100 bg-white flex flex-wrap gap-1.5">
              {presets.map((p) => (
                <button
                  key={p.label}
                  type="button"
                  disabled={sending}
                  onClick={() => void handleSend(p.prompt)}
                  title={p.prompt}
                  className="px-2.5 py-1 rounded-lg bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-200 text-[11px] text-slate-700 hover:text-indigo-700 transition-colors disabled:opacity-50"
                >
                  {p.label}
                </button>
              ))}
            </div>

            {/* Bottom Composer */}
            <div className="p-3.5 bg-white flex items-end gap-2">
              <button
                type="button"
                disabled={sending || voiceTranscribing}
                onClick={() => void toggleVoiceInput()}
                title={listening ? '点击结束录音并转写' : '点击麦克风语音输入'}
                className={`h-10 px-3 rounded-xl border text-xs font-medium inline-flex items-center gap-1.5 shrink-0 transition-colors disabled:opacity-50 ${
                  listening
                    ? 'bg-rose-600 border-rose-600 text-white'
                    : 'bg-slate-50 hover:bg-indigo-50 border-slate-200 text-slate-700 hover:text-indigo-700'
                }`}
              >
                {voiceTranscribing ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : listening ? (
                  <MicOff className="w-3.5 h-3.5" />
                ) : (
                  <Mic className="w-3.5 h-3.5" />
                )}
                {voiceTranscribing ? '识别中' : listening ? '停止' : '语音'}
              </button>
              <textarea
                rows={2}
                value={input}
                disabled={sending}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void handleSend();
                  }
                }}
                placeholder="输入你想交流的问题或需要执行的任务，例如「帮我整理转写并生成纪要，再起草跟进邮件」...（Enter 发送，Shift+Enter 换行）"
                className="flex-1 px-3.5 py-2.5 rounded-xl border border-slate-200 bg-slate-50/70 focus:bg-white text-xs text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400 resize-none"
              />
              <button
                type="button"
                disabled={sending || !input.trim()}
                onClick={() => void handleSend()}
                className="h-10 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-xs disabled:opacity-50 shrink-0"
              >
                {sending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                {sending ? '执行中' : '发送'}
              </button>
            </div>
          </section>

          {/* Right Capabilities & Recent Runs Rail */}
          <aside className="lg:col-span-4 xl:col-span-3 space-y-4">
            <div className="bg-white rounded-2xl border border-slate-200/80 p-4 space-y-3 shadow-xs">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold text-slate-800 inline-flex items-center gap-1.5">
                  <Wrench className="w-3.5 h-3.5 text-indigo-600" />
                  可调度能力
                </h3>
                <span className="text-[10px] text-slate-400">
                  {selectedMeetingId !== null ? '10/10 已解锁' : '3 项全局就绪'}
                </span>
              </div>
              <div className="space-y-1.5 max-h-[260px] overflow-y-auto pr-1">
                {CAPABILITY_ITEMS.map((cap) => {
                  const ready = !cap.needsMeeting || selectedMeetingId !== null;
                  return (
                    <div
                      key={cap.name}
                      className="px-2.5 py-2 rounded-xl bg-slate-50/80 border border-slate-200/70 flex items-start justify-between gap-2"
                    >
                      <div className="min-w-0">
                        <div className="text-[11px] font-semibold text-slate-800">{cap.name}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">{cap.desc}</div>
                      </div>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[9px] font-medium shrink-0 ${
                          ready
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                            : 'bg-slate-100 text-slate-500 border border-slate-200'
                        }`}
                      >
                        {ready ? '就绪' : '需选会'}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200/80 p-4 space-y-3 shadow-xs">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold text-slate-800">最近 Agent 记录</h3>
                <span className="text-[10px] text-slate-400">{recentRuns.length} 条</span>
              </div>
              {recentRuns.length === 0 ? (
                <p className="text-[11px] text-slate-400 py-4 text-center">暂无最近对话或执行记录</p>
              ) : (
                <div className="space-y-1.5 max-h-[240px] overflow-y-auto pr-1">
                  {recentRuns.slice(0, 8).map((run) => (
                    <button
                      key={run.id}
                      type="button"
                      onClick={() => {
                        if (run.input_summary) setInput(run.input_summary);
                      }}
                      className="w-full text-left px-2.5 py-2 rounded-xl bg-slate-50/70 hover:bg-indigo-50/60 border border-slate-200/70 hover:border-indigo-200 transition-colors"
                    >
                      <div className="text-[11px] font-medium text-slate-800 line-clamp-1">
                        {run.input_summary || run.task_type}
                      </div>
                      <div className="text-[10px] text-slate-400 mt-0.5 flex items-center justify-between gap-2">
                        <span>{run.task_type}</span>
                        <span>{formatDateTime(run.created_at)}</span>
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
};

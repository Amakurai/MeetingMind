import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Sparkles,
  Mail,
  MessageSquareText,
  Mic,
  Languages,
  FileText,
  CheckSquare,
  MapPin,
  Clock,
  Users,
  Loader2,
  Building2,
  Maximize2,
  CheckCircle2,
  AlertCircle,
  RotateCcw,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import type {
  ActionItem,
  AgentRunLog,
  Meeting,
  MeetingTemplate,
  MinutesDocument,
  MinutesVersion,
  Participant,
  QACitation,
  ToolTrace,
  TranscriptSegment,
} from '../types';
import { formatDateTime, MEETING_STATUS_META, SCENE_META } from '../utils/format';
import { AudioRecorderUploader, type AudioSeekRequest } from '../components/AudioRecorderUploader';
import { TranscriptPanel } from '../components/TranscriptPanel';
import { BilingualView } from '../components/BilingualView';
import { MinutesEditor } from '../components/MinutesEditor';
import { ActionItemsPanel } from '../components/ActionItemsPanel';
import { EmailDraftModal } from '../components/EmailDraftModal';
import { VoiceQADrawer } from '../components/VoiceQADrawer';
import { LiveCaptionModal } from '../components/LiveCaptionModal';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';

export type WorkbenchTab = 'transcript' | 'bilingual' | 'minutes' | 'actions';
export const AUDIO_BUSY_MESSAGE = '请先结束录音，等待音频处理完成后再切换。';

interface WorkbenchPageProps {
  meetingId: number;
  initialTab?: WorkbenchTab;
  onTabChange?: (tab: WorkbenchTab) => void;
  onBusyChange?: (busy: boolean) => void;
  onBack: () => void;
  onMeetingLoaded?: (meeting: Meeting) => void;
  onUnsavedMinutesChange?: (dirty: boolean) => void;
}

const PIPELINE_STEPS = [
  '转写整理',
  '术语纠偏',
  'RAG 知识检索',
  '纪要生成',
  '待办抽取',
];

export const WorkbenchPage: React.FC<WorkbenchPageProps> = (props) => (
  <MeetingWorkbench key={props.meetingId} {...props} />
);

const MeetingWorkbench: React.FC<WorkbenchPageProps> = ({
  meetingId,
  initialTab = 'transcript',
  onTabChange,
  onBusyChange,
  onBack,
  onMeetingLoaded,
  onUnsavedMinutesChange,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const loadReqIdRef = useRef(0);
  const minutesReqIdRef = useRef(0);
  const mounted = useRef(false);
  const audioBusy = useRef(false);
  const discardDraft = useRef<(() => void) | undefined>();

  const [localTab, setLocalTab] = useState<WorkbenchTab>(initialTab);
  const activeTab = onTabChange ? initialTab : localTab;
  const setActiveTab = onTabChange ?? setLocalTab;
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [minutesDirty, setMinutesDirty] = useState(false);
  const [minutesWriting, setMinutesWriting] = useState(false);
  const [minutesRefreshError, setMinutesRefreshError] = useState('');

  const [meeting, setMeeting] = useState<Meeting | null>(null);
  const [segments, setSegments] = useState<TranscriptSegment[]>([]);
  const [minutes, setMinutes] = useState<MinutesDocument | null>(null);
  const [versions, setVersions] = useState<MinutesVersion[]>([]);
  const [actionItems, setActionItems] = useState<ActionItem[]>([]);
  const [runs, setRuns] = useState<AgentRunLog[]>([]);
  const [templates, setTemplates] = useState<MeetingTemplate[]>([]);
  const [allParticipants, setAllParticipants] = useState<Participant[]>([]);

  const [liveTraces, setLiveTraces] = useState<ToolTrace[]>([]);
  const [ragCitations, setRagCitations] = useState<QACitation[]>([]);
  const [runningPipeline, setRunningPipeline] = useState(false);
  const minutesWriteBlocked = runningPipeline || minutesWriting || Boolean(minutesRefreshError);
  const [pipelineStepIdx, setPipelineStepIdx] = useState(0);
  const [seekRequest, setSeekRequest] = useState<AudioSeekRequest | null>(null);

  const [emailModalOpen, setEmailModalOpen] = useState(false);
  const [qaDrawerOpen, setQaDrawerOpen] = useState(false);
  const [liveCaptionOpen, setLiveCaptionOpen] = useState(false);

  const handleBusyChange = useCallback(
    (busy: boolean) => {
      audioBusy.current = busy;
      onBusyChange?.(busy);
    },
    [onBusyChange]
  );

  const handleDirtyChange = useCallback(
    (dirty: boolean, discard?: () => void) => {
      discardDraft.current = discard;
      setMinutesDirty(dirty);
      onUnsavedMinutesChange?.(dirty);
    },
    [onUnsavedMinutesChange]
  );

  useEffect(() => {
    return () => {
      onUnsavedMinutesChange?.(false);
      onBusyChange?.(false);
    };
  }, [onUnsavedMinutesChange, onBusyChange]);

  const loadMeetingDetail = useCallback(async () => {
    const m = await api.getMeeting(meetingId);
    if (!mounted.current) return;
    setMeeting(m);
    onMeetingLoaded?.(m);
  }, [meetingId, onMeetingLoaded]);

  const loadTranscripts = useCallback(async () => {
    const list = await api.listTranscripts(meetingId);
    setSegments(list);
  }, [meetingId]);

  const loadMinutesAndVersions = useCallback(async (updated?: MinutesDocument) => {
    const reqId = ++minutesReqIdRef.current;
    if (updated) setMinutes(updated);
    const [doc, vers, runLogs] = await Promise.all([
      updated ?? api.getMeetingMinutes(meetingId),
      api.listMinutesVersions(meetingId).catch(() => null),
      api.listAgentRuns(meetingId).catch(() => null),
    ]);
    if (reqId !== minutesReqIdRef.current || !mounted.current) return;
    if (!updated) setMinutes(doc);
    if (vers || !doc) setVersions(vers ?? []);
    if (runLogs) setRuns(runLogs);
    if (!vers || !runLogs) notify('已读取当前纪要，部分历史版本或运行记录暂时无法读取。', 'error');
  }, [meetingId, notify]);

  // A conflict must refresh the saved copy without unmounting the editor or retrying the write.
  const refreshAfterConflict = async () => {
    setMinutesWriting(true);
    try {
      await loadMinutesAndVersions();
      if (!mounted.current) return;
      setMinutesRefreshError('');
      notify('会议内容已变化，本次操作未写入。已重新读取纪要，请核对后再试。', 'info');
    } catch (err) {
      if (mounted.current) setMinutesRefreshError((err as Error).message || '请检查连接');
    } finally {
      if (mounted.current) setMinutesWriting(false);
    }
  };

  const handleMinutesWriteError = async (message: string, error: unknown) => {
    if (!mounted.current) return;
    if (error instanceof ApiError && error.status === 409) {
      await refreshAfterConflict();
      return;
    }
    notify(`${message}：${(error as Error).message}`, 'error');
  };

  const loadActions = useCallback(async () => {
    const list = await api.listActionItems({ meeting_id: meetingId });
    setActionItems(list);
  }, [meetingId]);

  const refreshAfterWrite = useCallback(async (updated: MinutesDocument, full = false) => {
    if (!mounted.current) return;
    try {
      await Promise.all([
        loadMinutesAndVersions(updated),
        loadActions(),
        ...(full ? [loadTranscripts(), loadMeetingDetail()] : []),
      ]);
    } catch (err) {
      if (mounted.current) notify(`纪要已更新，部分关联数据刷新失败：${(err as Error).message}`, 'error');
    }
  }, [loadActions, loadMeetingDetail, loadMinutesAndVersions, loadTranscripts, notify]);

  const loadAll = useCallback(async () => {
    const reqId = ++loadReqIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const [m, segs, doc, vers, acts, runLogs, tpls, parts] = await Promise.all([
        api.getMeeting(meetingId),
        api.listTranscripts(meetingId).catch(() => []),
        api.getMeetingMinutes(meetingId).catch(() => null),
        api.listMinutesVersions(meetingId).catch(() => []),
        api.listActionItems({ meeting_id: meetingId }).catch(() => []),
        api.listAgentRuns(meetingId).catch(() => []),
        api.listTemplates().catch(() => []),
        api.listParticipants().catch(() => []),
      ]);
      if (reqId !== loadReqIdRef.current) return;
      setMeeting(m);
      onMeetingLoaded?.(m);
      setSegments(segs);
      setMinutes(doc);
      setVersions(vers);
      setActionItems(acts);
      setRuns(runLogs);
      setTemplates(tpls);
      setAllParticipants(parts);
    } catch (err) {
      if (reqId !== loadReqIdRef.current) return;
      const msg = (err as Error).message || '加载会议详情失败';
      setMeeting(null);
      setLoadError(msg);
      notify(`加载会议工作台失败：${msg}`, 'error');
    } finally {
      if (reqId === loadReqIdRef.current) {
        setLoading(false);
      }
    }
  }, [meetingId, onMeetingLoaded, notify]);

  useEffect(() => {
    mounted.current = true;
    void loadAll();
    return () => {
      mounted.current = false;
      ++loadReqIdRef.current;
    };
  }, [loadAll]);

  const meetingSpeakers = useMemo(() => {
    const names = new Set<string>();
    meeting?.participants?.forEach((p) => {
      const n = p.name || p.participant?.name;
      if (n) names.add(n);
    });
    segments.forEach((s) => {
      if (s.speaker_name) names.add(s.speaker_name);
    });
    if (names.size === 0) {
      allParticipants.slice(0, 4).forEach((p) => names.add(p.name));
    }
    return Array.from(names);
  }, [meeting, segments, allParticipants]);

  const handleSegmentsAdded = useCallback(
    (added?: TranscriptSegment[], replace?: boolean) => {
      if (!added) {
        void loadTranscripts();
        return;
      }
      if (replace) {
        setSegments(added);
      } else {
        setSegments((prev) => {
          const map = new Map(prev.map((s) => [s.id, s]));
          added.forEach((s) => {
            if (s && s.id != null) map.set(s.id, s);
          });
          return Array.from(map.values()).sort(
            (a, b) => a.seq_no - b.seq_no || a.start_time - b.start_time
          );
        });
      }
    },
    [loadTranscripts]
  );

  const handleTabChange = async (nextTab: WorkbenchTab) => {
    if (nextTab === activeTab) return;
    if (audioBusy.current) {
      notify(AUDIO_BUSY_MESSAGE, 'info');
      return;
    }
    if (activeTab === 'minutes' && minutesDirty) {
      const ok = await confirm({
        title: '放弃未保存的纪要修改？',
        message: '您正在编辑会议纪要且尚未保存新版本，切换标签页将丢失当前未保存修改。确定切换吗？',
        confirmText: '放弃并切换',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
      handleDirtyChange(false);
    }
    setActiveTab(nextTab);
  };

  const handleSeekAudio = useCallback(
    (seconds: number) => {
      if (activeTab !== 'transcript') {
        setActiveTab('transcript');
      }
      setSeekRequest((prev) => ({ time: seconds, seq: (prev?.seq ?? 0) + 1 }));
    },
    [activeTab, setActiveTab]
  );

  useEffect(() => {
    if (!runningPipeline) return;
    const timer = window.setInterval(() => {
      setPipelineStepIdx((prev) => (prev < PIPELINE_STEPS.length - 1 ? prev + 1 : prev));
    }, 320);
    return () => window.clearInterval(timer);
  }, [runningPipeline]);

  const handleRunFullAgent = async () => {
    if (audioBusy.current) {
      notify(AUDIO_BUSY_MESSAGE, 'info');
      return;
    }
    const discardOnSuccess = discardDraft.current;
    if (minutesDirty) {
      const ok = await confirm({
        title: '重新生成纪要将覆盖当前草稿',
        message: '全流程运行成功后将替换未保存的纪要修改，确定继续吗？',
        confirmText: '确认重新生成',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
    }
    setRunningPipeline(true);
    setPipelineStepIdx(0);
    try {
      const res = await api.generateMinutes(meetingId, {
        template_id: meeting?.template_id ?? undefined,
        expected_version: minutes?.current_version ?? 0,
      });
      if (!mounted.current) return;
      discardOnSuccess?.();
      setPipelineStepIdx(PIPELINE_STEPS.length);
      setLiveTraces(res.tool_traces ?? []);
      setRagCitations(res.rag_citations ?? []);
      await refreshAfterWrite(res.minutes, true);
      if (!mounted.current) return;
      if (!audioBusy.current) setActiveTab('minutes');
      notify(
        `全流程纪要 Agent 完成！已生成纪要 v${res.minutes?.current_version ?? 1} 并抽取待办事项`,
        'success'
      );
    } catch (err) {
      await handleMinutesWriteError('运行纪要 Agent 失败', err);
    } finally {
      setRunningPipeline(false);
    }
  };

  const handleStatusChange = async (newStatus: string) => {
    if (!meeting) return;
    try {
      const updated = await api.updateMeeting(meeting.id, { status: newStatus });
      if (!mounted.current) return;
      setMeeting({ ...meeting, ...updated });
      notify('会议状态已更新', 'success');
    } catch (err) {
      if (mounted.current) notify(`状态更新失败：${(err as Error).message}`, 'error');
    }
  };

  if (loading) {
    return (
      <div className="flex-1 flex items-center justify-center py-24 text-slate-500 text-sm gap-2">
        <Loader2 className="w-5 h-5 animate-spin text-indigo-600" />
        正在加载会议工作台...
      </div>
    );
  }

  if (loadError || !meeting) {
    return (
      <div className="flex-1 flex items-center justify-center p-6">
        <div className="w-full max-w-md bg-white rounded-2xl border border-slate-200 shadow-soft p-6 text-center space-y-4">
          <div className="w-12 h-12 rounded-2xl bg-rose-50 text-rose-600 flex items-center justify-center mx-auto">
            <AlertCircle className="w-6 h-6" />
          </div>
          <div>
            <h2 className="text-base font-bold text-slate-900">无法加载该会议</h2>
            <p className="text-xs text-slate-500 mt-1 leading-relaxed">
              {loadError || '会议可能已被删除或本地引擎暂未就绪。'}
            </p>
          </div>
          <div className="flex items-center justify-center gap-2.5 pt-1">
            <button
              type="button"
              onClick={onBack}
              className="h-9 px-4 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 inline-flex items-center gap-1.5"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              返回会议列表
            </button>
            <button
              type="button"
              onClick={() => void loadAll()}
              className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              重试加载
            </button>
          </div>
        </div>
      </div>
    );
  }

  const scene = SCENE_META[meeting.scene_type] || SCENE_META.meeting;
  const statusMeta = MEETING_STATUS_META[meeting.status] || MEETING_STATUS_META.in_progress;
  const pendingActions = actionItems.filter((a) => a.status === 'pending_confirm').length;
  const hasAudio = Boolean(meeting.audio_file_path);

  const tabs: {
    id: WorkbenchTab;
    label: string;
    icon: React.FC<{ className?: string }>;
    badge?: string | number;
  }[] = [
    { id: 'transcript', label: '转写与实时输入', icon: Mic, badge: segments.length },
    {
      id: 'bilingual',
      label: '双语翻译与同传',
      icon: Languages,
      badge: segments.filter((s) => s.translated_text).length || undefined,
    },
    {
      id: 'minutes',
      label: '纪要编辑与版本',
      icon: FileText,
      badge: minutes ? `v${minutes.current_version}` : undefined,
    },
    {
      id: 'actions',
      label: '待办确认',
      icon: CheckSquare,
      badge: pendingActions > 0 ? `${pendingActions}待确认` : actionItems.length,
    },
  ];

  return (
    <div className="flex flex-col flex-1 min-w-0">
      {/* Top Action Bar */}
      <header className="bg-white border-b border-slate-200/80 px-6 py-4 sticky top-0 z-20">
        <div className="max-w-[1440px] mx-auto flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-start gap-3 min-w-0 flex-1">
            <button
              onClick={onBack}
              className="mt-0.5 p-2 rounded-xl border border-slate-200 text-slate-500 hover:text-indigo-600 hover:bg-indigo-50 hover:border-indigo-200 transition-colors shrink-0"
              title="返回会议列表"
            >
              <ArrowLeft className="w-4 h-4" />
            </button>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-base font-bold text-slate-900 truncate max-w-lg">
                  {meeting.title}
                </h1>
                <span
                  className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${scene.bg} ${scene.color} ${scene.border}`}
                >
                  {scene.label}
                </span>
                <select
                  value={meeting.status}
                  onChange={(e) => void handleStatusChange(e.target.value)}
                  className={`px-2 py-0.5 rounded-full text-[11px] font-medium border cursor-pointer focus:outline-none ${statusMeta.badge}`}
                >
                  <option value="scheduled">待开始</option>
                  <option value="in_progress">进行中</option>
                  <option value="completed">已完成</option>
                  <option value="archived">已归档</option>
                </select>
              </div>
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500 mt-1">
                {meeting.organization_name && (
                  <span className="inline-flex items-center gap-1">
                    <Building2 className="w-3 h-3 text-slate-400" />
                    {meeting.organization_name}
                  </span>
                )}
                {meeting.room_name && (
                  <span className="inline-flex items-center gap-1">
                    <MapPin className="w-3 h-3 text-slate-400" />
                    {meeting.room_name}
                  </span>
                )}
                <span className="inline-flex items-center gap-1">
                  <Clock className="w-3 h-3 text-slate-400" />
                  {formatDateTime(meeting.scheduled_start || meeting.created_at)}
                </span>
                {meetingSpeakers.length > 0 && (
                  <span className="inline-flex items-center gap-1">
                    <Users className="w-3 h-3 text-slate-400" />
                    {meetingSpeakers.slice(0, 4).join('、')}
                    {meetingSpeakers.length > 4 ? ` 等 ${meetingSpeakers.length} 人` : ''}
                  </span>
                )}
              </div>
            </div>
          </div>

          {/* Primary Actions */}
          <div className="flex flex-wrap items-center gap-2 shrink-0">
            <button
              onClick={() => void handleRunFullAgent()}
              disabled={minutesWriteBlocked}
              className="h-9 px-3.5 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-all disabled:opacity-60"
            >
              {runningPipeline ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              一键运行全流程纪要 Agent
            </button>

            <button
              onClick={() => setLiveCaptionOpen(true)}
              className="h-9 px-3 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-colors"
            >
              <Maximize2 className="w-3.5 h-3.5 text-indigo-300" />
              同传大屏
            </button>

            <button
              onClick={() => setEmailModalOpen(true)}
              className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
            >
              <Mail className="w-3.5 h-3.5 text-slate-500" />
              邮件草稿
            </button>

            <button
              onClick={() => setQaDrawerOpen(true)}
              className="h-9 px-3 rounded-xl bg-indigo-50 hover:bg-indigo-100 border border-indigo-200 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
            >
              <MessageSquareText className="w-3.5 h-3.5" />
              流式语音问答
            </button>
          </div>
        </div>

        {/* Visual Step-by-Step Pipeline Progress Bar */}
        {runningPipeline && (
          <div className="max-w-[1440px] mx-auto mt-3 px-4 py-2.5 rounded-xl bg-indigo-50/80 border border-indigo-200/80 flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-semibold text-indigo-800 flex items-center gap-1.5 shrink-0">
              <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-600" />
              纪要 Agent 编排执行中
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              {PIPELINE_STEPS.map((step, i) => {
                const done = i < pipelineStepIdx;
                const current = i === pipelineStepIdx;
                return (
                  <React.Fragment key={step}>
                    <span
                      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-medium transition-all ${
                        done
                          ? 'bg-emerald-100 text-emerald-700'
                          : current
                            ? 'bg-indigo-600 text-white shadow-sm'
                            : 'bg-white text-slate-400 border border-slate-200'
                      }`}
                    >
                      {done ? (
                        <CheckCircle2 className="w-3 h-3" />
                      ) : current ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <span className="w-1.5 h-1.5 rounded-full bg-slate-300" />
                      )}
                      {step}
                    </span>
                    {i < PIPELINE_STEPS.length - 1 && <span className="text-indigo-300">→</span>}
                  </React.Fragment>
                );
              })}
            </div>
          </div>
        )}

        {minutesRefreshError && (
          <div role="alert" className="max-w-[1440px] mx-auto mt-3 flex flex-wrap items-center gap-3 rounded-xl bg-amber-50 px-4 py-2 text-xs text-amber-900">
            会议内容已变化，本次操作未写入。读取最新纪要失败：{minutesRefreshError}
            <button
              type="button"
              onClick={() => void refreshAfterConflict()}
              disabled={runningPipeline || minutesWriting}
              className="font-medium underline disabled:opacity-50"
            >
              重新读取纪要
            </button>
          </div>
        )}

        {/* Sub-navigation Tabs */}
        <div className="max-w-[1440px] mx-auto mt-4 -mb-4 flex items-center gap-1 overflow-x-auto select-none">
          {tabs.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                onClick={() => void handleTabChange(tab.id)}
                className={`px-4 py-2.5 text-xs font-medium inline-flex items-center gap-2 border-b-2 transition-all whitespace-nowrap ${
                  active
                    ? 'border-indigo-600 text-indigo-700'
                    : 'border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {tab.label}
                {tab.badge !== undefined && (
                  <span
                    className={`px-1.5 py-0.5 rounded-full text-[10px] font-mono ${
                      active ? 'bg-indigo-100 text-indigo-700' : 'bg-slate-100 text-slate-600'
                    }`}
                  >
                    {tab.badge}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </header>

      {/* Active Tab Content */}
      <div className="p-6 max-w-[1440px] w-full mx-auto space-y-4">
        {activeTab === 'transcript' && (
          <>
            <AudioRecorderUploader
              meeting={meeting}
              speakers={meetingSpeakers}
              seekRequest={seekRequest}
              onSegmentsAdded={handleSegmentsAdded}
              onMeetingUpdated={loadMeetingDetail}
              onBusyChange={handleBusyChange}
            />
            <TranscriptPanel
              meetingId={meeting.id}
              segments={segments}
              hasAudio={hasAudio}
              onSeekAudio={handleSeekAudio}
              onRefresh={loadTranscripts}
            />
          </>
        )}

        {activeTab === 'bilingual' && (
          <BilingualView
            meeting={meeting}
            segments={segments}
            minutes={minutes}
            onRefresh={async () => {
              await Promise.all([loadTranscripts(), loadMinutesAndVersions(), loadMeetingDetail()]);
            }}
            onOpenLiveCaption={() => setLiveCaptionOpen(true)}
          />
        )}

        {activeTab === 'minutes' && (
          <MinutesEditor
            meetingId={meeting.id}
            meetingTitle={meeting.title}
            defaultTemplateId={meeting.template_id}
            templates={templates}
            minutes={minutes}
            versions={versions}
            runs={runs}
            liveTraces={liveTraces}
            ragCitations={ragCitations}
            onRefresh={refreshAfterWrite}
            onWriteError={handleMinutesWriteError}
            writingDisabled={minutesWriteBlocked}
            onWritingChange={setMinutesWriting}
            onOpenEmailModal={() => setEmailModalOpen(true)}
            onGenerateComplete={(tr, cits) => {
              setLiveTraces(tr);
              if (cits) setRagCitations(cits);
            }}
            onDirtyChange={handleDirtyChange}
          />
        )}

        {activeTab === 'actions' && (
          <ActionItemsPanel
            meetingId={meeting.id}
            items={actionItems}
            participants={allParticipants}
            hasAudio={hasAudio}
            onSeekAudio={handleSeekAudio}
            onRefresh={loadActions}
          />
        )}
      </div>

      {/* Email Draft Modal */}
      <EmailDraftModal
        open={emailModalOpen}
        onClose={() => setEmailModalOpen(false)}
        meetingId={meeting.id}
        meetingTitle={meeting.title}
      />

      {/* Voice QA Slide-over Drawer */}
      <VoiceQADrawer
        open={qaDrawerOpen}
        onClose={() => setQaDrawerOpen(false)}
        meetingId={meeting.id}
        meetingTitle={meeting.title}
      />

      {/* Immersive Live Caption Theater Modal */}
      <LiveCaptionModal
        open={liveCaptionOpen}
        onClose={() => setLiveCaptionOpen(false)}
        meeting={meeting}
        segments={segments}
        speakers={meetingSpeakers}
        onRefresh={loadTranscripts}
      />
    </div>
  );
};

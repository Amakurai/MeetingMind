import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  Sparkles,
  Mail,
  MessageSquareText,
  Mic,
  Languages,
  FileText,
  History,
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
  Settings2,
  UserPlus,
  X,
  CheckCheck,
  Archive,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import type {
  ActionItem,
  AgentRunLog,
  Meeting,
  MeetingRoom,
  MeetingTemplate,
  MinutesDocument,
  MinutesVersion,
  Organization,
  Participant,
  QACitation,
  ToolTrace,
  TranscriptSegment,
} from '../types';
import {
  formatApiDateTimeInput,
  formatDateTime,
  MEETING_STATUS_META,
  SCENE_META,
} from '../utils/format';
import { AudioRecorderUploader, type AudioSeekRequest } from '../components/AudioRecorderUploader';
import { TranscriptPanel } from '../components/TranscriptPanel';
import { BilingualView } from '../components/BilingualView';
import { MinutesEditor } from '../components/MinutesEditor';
import { VersionHistoryPanel } from '../components/VersionHistoryPanel';
import { ActionItemsPanel } from '../components/ActionItemsPanel';
import { EmailDraftModal } from '../components/EmailDraftModal';
import { VoiceQADrawer } from '../components/VoiceQADrawer';
import { LiveCaptionModal } from '../components/LiveCaptionModal';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';

export type WorkbenchTab = 'transcript' | 'bilingual' | 'minutes' | 'versions' | 'actions';
export const AUDIO_BUSY_MESSAGE = '请先结束录音，等待音频处理完成后再切换。';

interface WorkbenchPageProps {
  meetingId: number;
  initialTab?: WorkbenchTab;
  autoRunPipeline?: boolean;
  onAutoRunConsumed?: () => void;
  onTabChange?: (tab: WorkbenchTab) => void;
  onBusyChange?: (busy: boolean) => void;
  onBack: () => void;
  onMeetingLoaded?: (meeting: Meeting) => void;
  onUnsavedMinutesChange?: (dirty: boolean) => void;
  onOpenAgent?: (meetingId: number) => void;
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
  autoRunPipeline = false,
  onAutoRunConsumed,
  onTabChange,
  onBusyChange,
  onBack,
  onMeetingLoaded,
  onUnsavedMinutesChange,
  onOpenAgent,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const loadReqIdRef = useRef(0);
  const minutesReqIdRef = useRef(0);
  const transcriptReqIdRef = useRef(0);
  const transcriptMutationRef = useRef(0);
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
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [rooms, setRooms] = useState<MeetingRoom[]>([]);
  const [allParticipants, setAllParticipants] = useState<Participant[]>([]);

  const [liveTraces, setLiveTraces] = useState<ToolTrace[]>([]);
  const [ragCitations, setRagCitations] = useState<QACitation[]>([]);
  const [runningPipeline, setRunningPipeline] = useState(false);
  const minutesWriteBlocked = runningPipeline || minutesWriting || Boolean(minutesRefreshError);
  const [pipelineStepIdx, setPipelineStepIdx] = useState(0);
  const [pipelineStepSummary, setPipelineStepSummary] = useState('');
  const [seekRequest, setSeekRequest] = useState<AudioSeekRequest | null>(null);

  const [emailModalOpen, setEmailModalOpen] = useState(false);
  const [qaDrawerOpen, setQaDrawerOpen] = useState(false);
  const [liveCaptionOpen, setLiveCaptionOpen] = useState(false);
  const [autoAgentOpen, setAutoAgentOpen] = useState(false);
  const [autoAgentPrompt, setAutoAgentPrompt] = useState(
    '一键全链路闭环：整理转写口语、修正专业术语、生成会议纪要、翻译双语内容并起草跟进邮件草稿'
  );
  const [autoAgentRunning, setAutoAgentRunning] = useState(false);
  const [autoAgentLiveTraces, setAutoAgentLiveTraces] = useState<ToolTrace[]>([]);
  const [autoAgentResult, setAutoAgentResult] = useState<{
    mode: string;
    executed_tools: string[];
    answer: string;
    tool_traces: ToolTrace[];
  } | null>(null);
  const [quickBusy, setQuickBusy] = useState<'' | 'confirm' | 'translate' | 'archive'>('');
  const autoRunTriggeredRef = useRef(false);

  // In-workbench meeting metadata & participant management modal
  const [editMetaOpen, setEditMetaOpen] = useState(false);
  const [savingMeta, setSavingMeta] = useState(false);
  const [addParticipantId, setAddParticipantId] = useState('');
  const [addParticipantRole, setAddParticipantRole] = useState('attendee');
  const [metaForm, setMetaForm] = useState({
    title: '',
    scene_type: 'meeting',
    language: 'zh',
    target_language: 'en',
    organization_id: '',
    room_id: '',
    template_id: '',
    host_id: '',
    scheduled_start: '',
  });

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
    const reqId = ++transcriptReqIdRef.current;
    const mutationAtStart = transcriptMutationRef.current;
    const list = await api.listTranscripts(meetingId);
    // A realtime/WebSocket push arrived after this snapshot was requested;
    // applying it now would erase the newer segments from the timeline.
    if (
      !mounted.current ||
      reqId !== transcriptReqIdRef.current ||
      mutationAtStart !== transcriptMutationRef.current
    ) {
      return;
    }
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
      const [m, segs, doc, vers, acts, runLogs, tpls, parts, oList, rList] = await Promise.all([
        api.getMeeting(meetingId),
        api.listTranscripts(meetingId).catch(() => []),
        api.getMeetingMinutes(meetingId).catch(() => null),
        api.listMinutesVersions(meetingId).catch(() => []),
        api.listActionItems({ meeting_id: meetingId }).catch(() => []),
        api.listAgentRuns(meetingId).catch(() => []),
        api.listTemplates().catch(() => []),
        api.listParticipants().catch(() => []),
        api.listOrganizations().catch(() => []),
        api.listRooms().catch(() => []),
      ]);
      if (reqId !== loadReqIdRef.current) return;
      setMeeting(m);
      onMeetingLoaded?.(m);
      transcriptMutationRef.current += 1;
      transcriptReqIdRef.current += 1;
      setSegments(segs);
      setMinutes(doc);
      setVersions(vers);
      setActionItems(acts);
      setRuns(runLogs);
      setTemplates(tpls);
      setAllParticipants(parts);
      setOrgs(oList);
      setRooms(rList);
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
      ++transcriptReqIdRef.current;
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
      transcriptMutationRef.current += 1;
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

  const openEditMetaModal = () => {
    if (!meeting) return;
    setMetaForm({
      title: meeting.title || '',
      scene_type: meeting.scene_type || 'meeting',
      language: meeting.language || 'zh',
      target_language: meeting.target_language || 'en',
      organization_id: meeting.organization_id ? String(meeting.organization_id) : '',
      room_id: meeting.room_id ? String(meeting.room_id) : '',
      template_id: meeting.template_id ? String(meeting.template_id) : '',
      host_id: meeting.host_id ? String(meeting.host_id) : '',
      scheduled_start: formatApiDateTimeInput(meeting.scheduled_start),
    });
    setAddParticipantId('');
    setAddParticipantRole('attendee');
    setEditMetaOpen(true);
  };

  const handleSaveMeta = async () => {
    if (!meeting) return;
    if (!metaForm.title.trim()) {
      notify('会议标题不能为空', 'error');
      return;
    }
    setSavingMeta(true);
    try {
      const updated = await api.updateMeeting(meeting.id, {
        title: metaForm.title.trim(),
        scene_type: metaForm.scene_type,
        language: metaForm.language,
        target_language: metaForm.target_language,
        organization_id: metaForm.organization_id ? Number(metaForm.organization_id) : null,
        room_id: metaForm.room_id ? Number(metaForm.room_id) : null,
        template_id: metaForm.template_id ? Number(metaForm.template_id) : null,
        host_id: metaForm.host_id ? Number(metaForm.host_id) : null,
        scheduled_start: metaForm.scheduled_start
          ? new Date(metaForm.scheduled_start).toISOString()
          : null,
      });
      if (!mounted.current) return;
      const refreshed = await api.getMeeting(meeting.id);
      if (!mounted.current) return;
      setMeeting(refreshed);
      onMeetingLoaded?.(refreshed);
      setEditMetaOpen(false);
      notify(`会议「${updated.title}」信息已更新`, 'success');
    } catch (err) {
      notify(`更新会议信息失败：${(err as Error).message}`, 'error');
    } finally {
      setSavingMeta(false);
    }
  };

  const handleAddParticipant = async () => {
    if (!meeting || !addParticipantId) return;
    try {
      await api.addMeetingParticipant(meeting.id, Number(addParticipantId), addParticipantRole);
      const refreshed = await api.getMeeting(meeting.id);
      if (!mounted.current) return;
      setMeeting(refreshed);
      onMeetingLoaded?.(refreshed);
      setAddParticipantId('');
      notify('已添加参会人员', 'success');
    } catch (err) {
      notify(`添加参会人失败：${(err as Error).message}`, 'error');
    }
  };

  const handleRemoveParticipant = async (participantId: number) => {
    if (!meeting) return;
    try {
      await api.removeMeetingParticipant(meeting.id, participantId);
      const refreshed = await api.getMeeting(meeting.id);
      if (!mounted.current) return;
      setMeeting(refreshed);
      onMeetingLoaded?.(refreshed);
      notify('已移除参会人员', 'info');
    } catch (err) {
      notify(`移除参会人失败：${(err as Error).message}`, 'error');
    }
  };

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
    setPipelineStepSummary('正在连接纪要 Agent 编排引擎...');
    try {
      const res = await api.generateMinutes(
        meetingId,
        {
          template_id: meeting?.template_id ?? undefined,
          expected_version: minutes?.current_version ?? 0,
        },
        (stepIdx, trace) => {
          if (!mounted.current) return;
          setPipelineStepIdx(trace.status === 'completed' ? stepIdx + 1 : stepIdx);
          if (trace.summary) setPipelineStepSummary(trace.summary);
          if (trace.status === 'completed') {
            setLiveTraces((prev) => {
              const filtered = prev.filter((item) => item.tool !== trace.tool);
              return [...filtered, trace];
            });
          }
        }
      );
      if (!mounted.current) return;
      discardOnSuccess?.();
      setPipelineStepIdx(PIPELINE_STEPS.length);
      setPipelineStepSummary('');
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

  const executeAutonomousInstruction = async (instructionText: string) => {
    if (!meeting || autoAgentRunning || !instructionText.trim()) return;
    setAutoAgentPrompt(instructionText);
    setAutoAgentOpen(true);
    setAutoAgentRunning(true);
    setAutoAgentResult(null);
    setAutoAgentLiveTraces([]);
    try {
      const res = await api.runAutonomousAgent(
        meeting.id,
        instructionText.trim(),
        6,
        (_stepIdx, trace) => {
          if (!mounted.current) return;
          setAutoAgentLiveTraces((prev) => {
            const idx = prev.findIndex((t) => t.step === trace.step && t.tool === trace.tool);
            if (idx >= 0) {
              const copy = [...prev];
              copy[idx] = trace;
              return copy;
            }
            return [...prev, trace];
          });
        }
      );
      if (!mounted.current) return;
      setAutoAgentResult({
        mode: res.mode,
        executed_tools: res.executed_tools,
        answer: res.answer,
        tool_traces: res.tool_traces || [],
      });
      notify(`自主 Agent 已完成 ${res.executed_tools.length} 个工具调用`, 'success');
      await Promise.all([
        loadMeetingDetail(),
        loadTranscripts(),
        loadMinutesAndVersions(),
        loadActions(),
      ]);
    } catch (err) {
      if (mounted.current) notify(`自主调度失败：${(err as Error).message}`, 'error');
    } finally {
      if (mounted.current) setAutoAgentRunning(false);
    }
  };

  const handleQuickConfirmAllActions = async () => {
    const pendingIds = actionItems.filter((a) => a.status === 'pending_confirm').map((a) => a.id);
    if (pendingIds.length === 0 || quickBusy) return;
    setQuickBusy('confirm');
    try {
      await api.batchConfirmActionItems(pendingIds, 'confirmed');
      await loadActions();
      notify(`已一键确认全部 ${pendingIds.length} 项待办事项`, 'success');
    } catch (err) {
      notify(`批量确认待办失败：${(err as Error).message}`, 'error');
    } finally {
      if (mounted.current) setQuickBusy('');
    }
  };

  const handleQuickTranslate = async () => {
    if (!meeting || quickBusy) return;
    setQuickBusy('translate');
    try {
      const res = await api.translateMeeting(meeting.id, {
        source_language: meeting.language || 'zh',
        target_language: meeting.target_language || (meeting.language?.startsWith('en') ? 'zh' : 'en'),
        include_minutes: Boolean(minutes),
        polish: true,
      });
      await Promise.all([loadTranscripts(), loadMinutesAndVersions(), loadMeetingDetail()]);
      notify(res.summary || '双语翻译与润色已完成', 'success');
    } catch (err) {
      notify(`快速翻译失败：${(err as Error).message}`, 'error');
    } finally {
      if (mounted.current) setQuickBusy('');
    }
  };

  const handleQuickArchiveMinutes = async () => {
    if (!meeting || !minutes || quickBusy) return;
    setQuickBusy('archive');
    try {
      const kbDoc = await api.archiveMinutesToKnowledge(meeting.id);
      await loadMinutesAndVersions();
      notify(`已发布并归档至知识库「历史纪要」（${kbDoc.title}）`, 'success');
    } catch (err) {
      notify(`归档入库失败：${(err as Error).message}`, 'error');
    } finally {
      if (mounted.current) setQuickBusy('');
    }
  };

  useEffect(() => {
    if (!autoRunPipeline || autoRunTriggeredRef.current || loading || !meeting) return;
    autoRunTriggeredRef.current = true;
    onAutoRunConsumed?.();
    if (segments.length > 0 && !runningPipeline) {
      void handleRunFullAgent();
    }
  }, [autoRunPipeline, loading, meeting, segments.length, runningPipeline, onAutoRunConsumed]);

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
  const translatedSegCount = segments.filter((s) => Boolean(s.translated_text)).length;
  const needsTranslation =
    segments.length > 0 &&
    (meeting.language || 'zh') !== (meeting.target_language || 'en') &&
    (translatedSegCount < segments.length || (Boolean(minutes) && !minutes?.translated_markdown));
  const hasAudio = Boolean(meeting.audio_file_path);

  const tabs: {
    id: WorkbenchTab;
    label: string;
    stepNum: number;
    icon: React.FC<{ className?: string }>;
    badge?: string | number;
  }[] = [
    { id: 'transcript', label: '转写与实时输入', stepNum: 1, icon: Mic, badge: segments.length },
    {
      id: 'minutes',
      label: '纪要编辑与版本',
      stepNum: 2,
      icon: FileText,
      badge: minutes ? `v${minutes.current_version}` : undefined,
    },
    {
      id: 'versions',
      label: '历史版本',
      stepNum: 2,
      icon: History,
      badge: versions.length > 0 ? versions.length : undefined,
    },
    {
      id: 'bilingual',
      label: '双语翻译与同传',
      stepNum: 3,
      icon: Languages,
      badge: segments.filter((s) => s.translated_text).length || undefined,
    },
    {
      id: 'actions',
      label: '待办确认',
      stepNum: 4,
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

          {/* Primary Pipeline vs Auxiliary AI Tools */}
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

            <span className="hidden sm:inline-block w-px h-5 bg-slate-200 mx-0.5" aria-hidden="true" />

            <div className="flex flex-wrap items-center gap-1.5">
              <button
                onClick={() => setLiveCaptionOpen(true)}
                className="h-9 px-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-colors"
              >
                <Maximize2 className="w-3.5 h-3.5 text-indigo-300" />
                同传大屏
              </button>

              <button
                onClick={() => setQaDrawerOpen(true)}
                className="h-9 px-2.5 rounded-xl bg-indigo-50 hover:bg-indigo-100 border border-indigo-200 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
              >
                <MessageSquareText className="w-3.5 h-3.5" />
                流式语音问答
              </button>

              <button
                onClick={() => setAutoAgentOpen(true)}
                disabled={minutesWriteBlocked}
                className="h-9 px-2.5 rounded-xl border border-violet-200 bg-violet-50 hover:bg-violet-100 text-violet-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
                title="下达自然语言复合指令，自主编排 9 个会议工具"
              >
                <Sparkles className="w-3.5 h-3.5" />
                自主调度 Agent
              </button>

              <button
                onClick={() => setEmailModalOpen(true)}
                className="h-9 px-2.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
              >
                <Mail className="w-3.5 h-3.5 text-slate-500" />
                邮件草稿
              </button>

              <button
                type="button"
                onClick={openEditMetaModal}
                className="h-9 px-2.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
                title="编辑会议元信息与管理参会人员"
              >
                <Settings2 className="w-3.5 h-3.5 text-slate-500" />
                会议信息与参会人
              </button>
            </div>
          </div>
        </div>

        {/* Real SSE Step-by-Step Pipeline Progress Bar */}
        {runningPipeline && (
          <div className="max-w-[1440px] mx-auto mt-3 px-4 py-2.5 rounded-xl bg-indigo-50/80 border border-indigo-200/80 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="text-xs font-semibold text-indigo-800 flex items-center gap-1.5 shrink-0">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-600" />
                纪要 Agent 编排执行中（实时 SSE 进度）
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
            {pipelineStepSummary && (
              <div className="text-[11px] text-indigo-700/90 truncate">{pipelineStepSummary}</div>
            )}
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

        {/* Smart Context-Aware Next-Step Workflow Bar */}
        {!runningPipeline && !minutesRefreshError && (
          <div className="max-w-[1440px] mx-auto mt-3 px-3.5 py-2 rounded-xl bg-slate-50/90 border border-slate-200/80 flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <div className="flex flex-wrap items-center gap-1.5 text-slate-600">
              <span className="font-semibold text-slate-700 mr-1">闭环进度</span>
              <button
                type="button"
                onClick={() => void handleTabChange('transcript')}
                className={`px-2 py-0.5 rounded-full border transition-colors ${
                  segments.length > 0
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : 'bg-white text-slate-500 border-slate-200'
                }`}
              >
                1. 转写 ({segments.length})
              </button>
              <span className="text-slate-300">→</span>
              <button
                type="button"
                onClick={() => void handleTabChange('minutes')}
                className={`px-2 py-0.5 rounded-full border transition-colors ${
                  minutes
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : 'bg-white text-slate-500 border-slate-200'
                }`}
              >
                2. 纪要 ({minutes ? `v${minutes.current_version}` : '待生成'})
              </button>
              <span className="text-slate-300">→</span>
              <button
                type="button"
                onClick={() => void handleTabChange('bilingual')}
                className={`px-2 py-0.5 rounded-full border transition-colors ${
                  segments.length > 0 && translatedSegCount >= segments.length
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : 'bg-white text-slate-500 border-slate-200'
                }`}
              >
                3. 双语 ({translatedSegCount}/{segments.length})
              </button>
              <span className="text-slate-300">→</span>
              <button
                type="button"
                onClick={() => void handleTabChange('actions')}
                className={`px-2 py-0.5 rounded-full border transition-colors ${
                  actionItems.length > 0 && pendingActions === 0
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : pendingActions > 0
                      ? 'bg-amber-50 text-amber-700 border-amber-200'
                      : 'bg-white text-slate-500 border-slate-200'
                }`}
              >
                4. 待办 ({pendingActions > 0 ? `${pendingActions}待确认` : actionItems.length})
              </button>
              <span className="text-slate-300">→</span>
              <button
                type="button"
                onClick={() => setEmailModalOpen(true)}
                className={`px-2 py-0.5 rounded-full border transition-colors ${
                  minutes?.status === 'published'
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : minutes
                      ? 'bg-indigo-50 text-indigo-700 border-indigo-200'
                      : 'bg-white text-slate-500 border-slate-200'
                }`}
              >
                5. 交付归档 ({minutes?.status === 'published' ? '已入库' : '邮件/归档'})
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {segments.length === 0 ? (
                <span className="text-slate-500">请先上传录音、开启实时同传或粘贴文字稿</span>
              ) : !minutes ? (
                <>
                  <button
                    type="button"
                    disabled={minutesWriteBlocked}
                    onClick={() => void handleRunFullAgent()}
                    className="h-7 px-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1 disabled:opacity-50"
                  >
                    <Sparkles className="w-3 h-3" />
                    一键生成纪要与待办
                  </button>
                  <button
                    type="button"
                    disabled={minutesWriteBlocked || autoAgentRunning}
                    onClick={() =>
                      void executeAutonomousInstruction(
                        '一键全链路闭环：整理转写口语、修正专业术语、生成会议纪要、翻译双语内容并起草跟进邮件草稿'
                      )
                    }
                    className="h-7 px-2.5 rounded-lg bg-violet-600 hover:bg-violet-700 text-white font-medium inline-flex items-center gap-1 disabled:opacity-50"
                  >
                    <Sparkles className="w-3 h-3" />
                    一键全链路闭环（含双语+邮件）
                  </button>
                </>
              ) : (
                <>
                  {pendingActions > 0 && (
                    <button
                      type="button"
                      disabled={Boolean(quickBusy)}
                      onClick={() => void handleQuickConfirmAllActions()}
                      className="h-7 px-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-medium inline-flex items-center gap-1 disabled:opacity-50"
                    >
                      {quickBusy === 'confirm' ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <CheckCheck className="w-3 h-3" />
                      )}
                      一键确认 {pendingActions} 项待办
                    </button>
                  )}
                  {needsTranslation && (
                    <button
                      type="button"
                      disabled={Boolean(quickBusy) || minutesWriteBlocked}
                      onClick={() => void handleQuickTranslate()}
                      className="h-7 px-2.5 rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 font-medium inline-flex items-center gap-1 disabled:opacity-50"
                    >
                      {quickBusy === 'translate' ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Languages className="w-3 h-3" />
                      )}
                      一键生成双语译文
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => setEmailModalOpen(true)}
                    className="h-7 px-2.5 rounded-lg bg-white hover:bg-slate-100 text-slate-700 border border-slate-200 font-medium inline-flex items-center gap-1"
                  >
                    <Mail className="w-3 h-3 text-slate-500" />
                    起草/发送跟进邮件
                  </button>
                  {minutes.status !== 'published' && (
                    <button
                      type="button"
                      disabled={Boolean(quickBusy) || minutesWriteBlocked}
                      onClick={() => void handleQuickArchiveMinutes()}
                      className="h-7 px-2.5 rounded-lg bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-200 font-medium inline-flex items-center gap-1 disabled:opacity-50"
                    >
                      {quickBusy === 'archive' ? (
                        <Loader2 className="w-3 h-3 animate-spin" />
                      ) : (
                        <Archive className="w-3 h-3" />
                      )}
                      发布归档入库
                    </button>
                  )}
                </>
              )}
            </div>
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
              participants={allParticipants}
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
            onDirtyChange={(dirty) => handleDirtyChange(dirty)}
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

        {activeTab === 'versions' && (
          <VersionHistoryPanel
            meetingId={meeting.id}
            minutes={minutes}
            versions={versions}
            writingDisabled={minutesWriteBlocked}
            onRefresh={refreshAfterWrite}
            onWriteError={handleMinutesWriteError}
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

      {/* Autonomous Multi-Tool Agent Modal */}
      <Modal
        open={autoAgentOpen}
        onClose={() => setAutoAgentOpen(false)}
        size="lg"
        title="多工具自主编排 Agent（9 大工具自主调度）"
      >
        <div className="space-y-4 text-xs">
          <p className="text-slate-600 leading-relaxed">
            输入自然语言复合指令，Agent 将自动规划并调用转写整理、术语纠偏、RAG 知识检索、纪要生成、待办抽取、双语翻译、只读 SQL 分析与邮件草稿工具。
          </p>
          <div className="flex flex-wrap gap-1.5">
            {[
              '一键全链路闭环：整理转写口语、修正专业术语、生成会议纪要、翻译双语内容并起草跟进邮件草稿',
              '整理转写口语、修正专业术语、生成会议纪要并起草跟进邮件草稿',
              '检索知识库参考资料、提取本场行动待办并翻译为英文',
              '用 SQL 统计本场与全库待办分布，并起草中英双语跟进邮件',
            ].map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => setAutoAgentPrompt(preset)}
                className="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-indigo-50 hover:text-indigo-700 text-slate-600 text-[11px] transition-colors text-left"
              >
                {preset}
              </button>
            ))}
          </div>
          <div className="space-y-2">
            <textarea
              rows={3}
              value={autoAgentPrompt}
              onChange={(e) => setAutoAgentPrompt(e.target.value)}
              placeholder="例如：先修正转写术语，再生成纪要并起草一封英文邮件..."
              className="w-full p-3 rounded-xl border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 text-xs"
            />
            <div className="flex justify-end">
              {onOpenAgent && (
                <button
                  type="button"
                  disabled={autoAgentRunning}
                  onClick={() => {
                    setAutoAgentOpen(false);
                    onOpenAgent(meeting.id);
                  }}
                  className="h-9 px-3 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                >
                  <MessageSquareText className="w-3.5 h-3.5" />
                  在独立 AI Agent 中继续对话
                </button>
              )}
              <button
                type="button"
                disabled={autoAgentRunning || !autoAgentPrompt.trim()}
                onClick={() => void executeAutonomousInstruction(autoAgentPrompt)}
                className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
              >
                {autoAgentRunning ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                {autoAgentRunning ? '自主编排流式执行中...' : '开始自主执行'}
              </button>
            </div>
          </div>

          {autoAgentRunning && autoAgentLiveTraces.length > 0 && (
            <div className="rounded-xl border border-indigo-200/80 bg-indigo-50/60 p-3.5 space-y-2">
              <div className="font-semibold text-indigo-900 flex items-center gap-1.5">
                <Loader2 className="w-3.5 h-3.5 animate-spin text-indigo-600" />
                实时工具调度进度（SSE）
              </div>
              <div className="space-y-1.5">
                {autoAgentLiveTraces.map((tr, i) => (
                  <div
                    key={`${tr.step ?? i}-${tr.tool}`}
                    className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg bg-white border border-indigo-100 text-[11px]"
                  >
                    <span className="inline-flex items-center gap-1.5 text-slate-800 min-w-0">
                      {tr.status === 'running' ? (
                        <Loader2 className="w-3 h-3 animate-spin text-indigo-600 shrink-0" />
                      ) : tr.status === 'error' ? (
                        <AlertCircle className="w-3 h-3 text-rose-500 shrink-0" />
                      ) : (
                        <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
                      )}
                      <span className="font-mono font-semibold text-indigo-700 shrink-0">{tr.label || tr.tool}</span>
                      <span className="text-slate-600 truncate">{tr.summary}</span>
                    </span>
                    {tr.status !== 'running' && tr.duration_ms !== undefined && (
                      <span className="font-mono text-[10px] text-slate-400 shrink-0">{tr.duration_ms}ms</span>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {autoAgentResult && (
            <div className="rounded-xl border border-indigo-200/80 bg-indigo-50/40 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-indigo-900">执行结果</span>
                <span className="px-2 py-0.5 rounded-full bg-white border border-indigo-200 text-[10px] font-mono text-indigo-700">
                  {autoAgentResult.mode === 'llm_function_calling' ? 'LLM Function-Calling' : '离线意图规划器'} · {autoAgentResult.executed_tools.length} 步
                </span>
              </div>
              {autoAgentResult.tool_traces.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {autoAgentResult.tool_traces.map((tr, i) => (
                    <span
                      key={i}
                      className={`px-2 py-0.5 rounded-md font-mono text-[10px] border ${
                        tr.status === 'error'
                          ? 'bg-rose-50 text-rose-700 border-rose-200'
                          : 'bg-white text-slate-700 border-slate-200'
                      }`}
                    >
                      #{tr.step ?? i + 1} {tr.tool} ({tr.duration_ms ?? 0}ms)
                    </span>
                  ))}
                </div>
              )}
              <div className="text-slate-800 whitespace-pre-wrap leading-relaxed bg-white rounded-lg p-3 border border-slate-200/80">
                {autoAgentResult.answer}
              </div>
            </div>
          )}
        </div>
      </Modal>

      {/* Email Draft Modal */}
      <EmailDraftModal
        open={emailModalOpen}
        onClose={() => setEmailModalOpen(false)}
        meetingId={meeting.id}
        meetingTitle={meeting.title}
        participants={allParticipants}
      />

      {/* In-Workbench Meeting Info & Participants Modal */}
      <Modal
        open={editMetaOpen}
        onClose={() => setEditMetaOpen(false)}
        size="lg"
        title="编辑会议信息与参会人员"
        subtitle="在工作台内实时维护会议基础属性、语言方向、纪要模板及本场参会名单"
        footer={
          <>
            <button
              type="button"
              onClick={() => setEditMetaOpen(false)}
              className="h-9 px-4 rounded-xl border border-slate-200 bg-white text-xs font-medium text-slate-600 hover:bg-slate-50"
            >
              关闭
            </button>
            <button
              type="button"
              onClick={() => void handleSaveMeta()}
              disabled={savingMeta}
              className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {savingMeta && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              保存会议设置
            </button>
          </>
        }
      >
        <div className="space-y-4 text-xs">
          <div>
            <label className="block font-medium text-slate-700 mb-1">会议标题 *</label>
            <input
              type="text"
              value={metaForm.title}
              onChange={(e) => setMetaForm({ ...metaForm, title: e.target.value })}
              className="w-full h-9 px-3 rounded-lg border border-slate-200"
            />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">场景类型</label>
              <select
                value={metaForm.scene_type}
                onChange={(e) => setMetaForm({ ...metaForm, scene_type: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="meeting">项目会议</option>
                <option value="classroom">课程培训</option>
                <option value="interview">客户访谈</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">源语言</label>
              <select
                value={metaForm.language}
                onChange={(e) => setMetaForm({ ...metaForm, language: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="zh">中文 (ZH)</option>
                <option value="en">English (EN)</option>
                <option value="ja">日本語 (JA)</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">目标翻译语言</label>
              <select
                value={metaForm.target_language}
                onChange={(e) => setMetaForm({ ...metaForm, target_language: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="en">English (EN)</option>
                <option value="zh">中文 (ZH)</option>
                <option value="ja">日本語 (JA)</option>
              </select>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">所属组织</label>
              <select
                value={metaForm.organization_id}
                onChange={(e) => setMetaForm({ ...metaForm, organization_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">不限组织</option>
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name} ({o.code})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">会议室</label>
              <select
                value={metaForm.room_id}
                onChange={(e) => setMetaForm({ ...metaForm, room_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">线上会议 / 未分配</option>
                {rooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} · {r.location || `${r.capacity}人`}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">主持人</label>
              <select
                value={metaForm.host_id}
                onChange={(e) => setMetaForm({ ...metaForm, host_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">未指定</option>
                {allParticipants.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">纪要模板</label>
              <select
                value={metaForm.template_id}
                onChange={(e) => setMetaForm({ ...metaForm, template_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">自动匹配默认模板</option>
                {templates.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">开始时间</label>
              <input
                type="datetime-local"
                value={metaForm.scheduled_start}
                onChange={(e) => setMetaForm({ ...metaForm, scheduled_start: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              />
            </div>
          </div>

          {/* Live Participant Link Management */}
          <div className="pt-3 border-t border-slate-100 space-y-2.5">
            <div className="font-semibold text-slate-800 flex items-center gap-1.5">
              <Users className="w-3.5 h-3.5 text-indigo-600" />
              本场参会人员（{(meeting.participants || []).length} 人）
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(meeting.participants || []).length === 0 ? (
                <span className="text-slate-400">尚未关联参会人员</span>
              ) : (
                (meeting.participants || []).map((link) => {
                  const pid = link.participant_id ?? link.participant?.id ?? link.id;
                  const pname = link.participant?.name || link.name || `参会人 #${pid}`;
                  return (
                    <span
                      key={pid}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-indigo-50 border border-indigo-200 text-indigo-800 text-[11px] font-medium"
                    >
                      <span>{pname}</span>
                      <span className="text-[10px] text-indigo-500">
                        ({link.attendance_role === 'host' ? '主持人' : link.attendance_role === 'presenter' ? '主讲人' : '参会人'})
                      </span>
                      {pid != null && (
                        <button
                          type="button"
                          onClick={() => void handleRemoveParticipant(pid)}
                          className="text-indigo-400 hover:text-rose-600"
                          title="移除参会人"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      )}
                    </span>
                  );
                })
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={addParticipantId}
                onChange={(e) => setAddParticipantId(e.target.value)}
                className="flex-1 min-w-[180px] h-8 px-2.5 rounded-lg border border-slate-200 bg-white text-xs"
              >
                <option value="">选择要加入的参会人...</option>
                {allParticipants.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} {p.role_title ? `· ${p.role_title}` : ''}
                  </option>
                ))}
              </select>
              <select
                value={addParticipantRole}
                onChange={(e) => setAddParticipantRole(e.target.value)}
                className="h-8 px-2.5 rounded-lg border border-slate-200 bg-white text-xs"
              >
                <option value="attendee">参会人</option>
                <option value="presenter">主讲人</option>
                <option value="host">主持人</option>
              </select>
              <button
                type="button"
                disabled={!addParticipantId}
                onClick={() => void handleAddParticipant()}
                className="h-8 px-3 rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200 font-medium inline-flex items-center gap-1 disabled:opacity-50"
              >
                <UserPlus className="w-3.5 h-3.5" /> 加入本会
              </button>
            </div>
          </div>
        </div>
      </Modal>

      {/* Voice QA Slide-over Drawer */}
      <VoiceQADrawer
        open={qaDrawerOpen}
        onClose={() => setQaDrawerOpen(false)}
        meetingId={meeting.id}
        meetingTitle={meeting.title}
        meetingLanguage={meeting.language}
        hasAudio={hasAudio}
        onSeekAudio={handleSeekAudio}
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

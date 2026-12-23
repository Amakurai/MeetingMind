import React, { useEffect, useMemo, useState } from 'react';
import {
  Plus,
  Search,
  Calendar,
  MapPin,
  Users,
  FileText,
  CheckSquare,
  ArrowRight,
  Trash2,
  Loader2,
  Building2,
  Clock,
  Sparkles,
  Languages,
  Volume2,
  Settings,
  CheckCircle2,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  DashboardStats,
  Meeting,
  MeetingRoom,
  MeetingTemplate,
  Organization,
  Participant,
  SystemSettings,
} from '../types';
import {
  formatDateTime,
  formatLocalDateTimeInput,
  LANG_LABELS,
  MEETING_STATUS_META,
  SCENE_META,
} from '../utils/format';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';

interface MeetingsPageProps {
  onSelectMeeting: (meetingId: number) => void;
  onAutoRunMeeting?: (meetingId: number) => void;
  onOpenSettings?: () => void;
  onMeetingDeleted?: (meetingId: number) => void;
  createSignal?: number;
}

export const MeetingsPage: React.FC<MeetingsPageProps> = ({
  onSelectMeeting,
  onAutoRunMeeting,
  onOpenSettings,
  onMeetingDeleted,
  createSignal = 0,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [loading, setLoading] = useState(true);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [dashboard, setDashboard] = useState<DashboardStats | null>(null);
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [rooms, setRooms] = useState<MeetingRoom[]>([]);
  const [templates, setTemplates] = useState<MeetingTemplate[]>([]);
  const [participants, setParticipants] = useState<Participant[]>([]);
  const [defaultLangs, setDefaultLangs] = useState({ language: 'zh', target_language: 'en' });
  const [engineSettings, setEngineSettings] = useState<SystemSettings | null>(null);

  const [sceneFilter, setSceneFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [keyword, setKeyword] = useState('');

  // Create Meeting Modal
  const [createOpen, setCreateOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [createStepNote, setCreateStepNote] = useState('');
  const [quickInputMode, setQuickInputMode] = useState<'none' | 'audio' | 'text'>('none');
  const [quickAudioFile, setQuickAudioFile] = useState<File | null>(null);
  const [quickRawText, setQuickRawText] = useState('');
  const [autoRunAfterCreate, setAutoRunAfterCreate] = useState(true);
  const [onlyOrgScope, setOnlyOrgScope] = useState(false);
  const [roomConflictMsg, setRoomConflictMsg] = useState('');
  const [forceSchedule, setForceSchedule] = useState(false);
  const [form, setForm] = useState({
    title: '',
    scene_type: 'meeting',
    language: 'zh',
    target_language: 'en',
    organization_id: '',
    room_id: '',
    template_id: '',
    host_id: '',
    scheduled_start: '',
    participant_ids: [] as number[],
  });

  const loadData = async () => {
    setLoading(true);
    try {
      const [mList, dash, oList, rList, tList, pList, st] = await Promise.all([
        api.listMeetings(),
        api.getDashboard().catch(() => null),
        api.listOrganizations().catch(() => []),
        api.listRooms().catch(() => []),
        api.listTemplates().catch(() => []),
        api.listParticipants().catch(() => []),
        api.getSettings().catch(() => null),
      ]);
      setMeetings(mList);
      setDashboard(dash);
      setOrgs(oList);
      setRooms(rList);
      setTemplates(tList);
      setParticipants(pList);
      if (st) {
        setEngineSettings(st);
        setDefaultLangs({
          language: st.default_language || 'zh',
          target_language: st.default_target_language || 'en',
        });
      }
    } catch (err) {
      notify(`加载会议列表失败：${(err as Error).message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, []);

  const orgMap = useMemo(() => new Map(orgs.map((o) => [o.id, o.name])), [orgs]);
  const roomMap = useMemo(() => new Map(rooms.map((r) => [r.id, r.name])), [rooms]);
  const tplMap = useMemo(() => new Map(templates.map((t) => [t.id, t.name])), [templates]);

  const filteredMeetings = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return meetings.filter((m) => {
      if (sceneFilter !== 'all' && m.scene_type !== sceneFilter) return false;
      if (statusFilter !== 'all' && m.status !== statusFilter) return false;
      if (!kw) return true;
      const rName = m.room_name || (m.room_id ? roomMap.get(m.room_id) : '') || '';
      const oName = m.organization_name || (m.organization_id ? orgMap.get(m.organization_id) : '') || '';
      return (
        m.title.toLowerCase().includes(kw) ||
        rName.toLowerCase().includes(kw) ||
        oName.toLowerCase().includes(kw)
      );
    });
  }, [meetings, sceneFilter, statusFilter, keyword, roomMap, orgMap]);

  const openCreateModal = () => {
    const firstOrgId = orgs[0]?.id;
    const orgRooms = firstOrgId ? rooms.filter((r) => r.organization_id === firstOrgId) : rooms;
    const orgParticipants = firstOrgId
      ? participants.filter((p) => p.organization_id === firstOrgId)
      : participants;
    const defaultRoom = orgRooms[0] || rooms[0];
    const defaultHost = orgParticipants[0] || participants[0];
    const defaultAttendees = (orgParticipants.length > 0 ? orgParticipants : participants).slice(0, 3);
    setRoomConflictMsg('');
    setForceSchedule(false);
    setCreateStepNote('');
    setQuickInputMode('none');
    setQuickAudioFile(null);
    setQuickRawText('');
    setAutoRunAfterCreate(true);
    setForm({
      title: '',
      scene_type: 'meeting',
      language: defaultLangs.language,
      target_language: defaultLangs.target_language,
      organization_id: firstOrgId ? String(firstOrgId) : '',
      room_id: defaultRoom ? String(defaultRoom.id) : '',
      template_id: templates[0] ? String(templates[0].id) : '',
      host_id: defaultHost ? String(defaultHost.id) : '',
      scheduled_start: formatLocalDateTimeInput(new Date()),
      participant_ids: defaultAttendees.map((p) => p.id),
    });
    setCreateOpen(true);
  };

  const selectedOrgIdNum = form.organization_id ? Number(form.organization_id) : null;
  const visibleRooms = useMemo(() => {
    if (!selectedOrgIdNum) return rooms;
    const sameOrg = rooms.filter((r) => r.organization_id === selectedOrgIdNum);
    const others = rooms.filter((r) => r.organization_id !== selectedOrgIdNum);
    return onlyOrgScope && sameOrg.length > 0 ? sameOrg : [...sameOrg, ...others];
  }, [rooms, selectedOrgIdNum, onlyOrgScope]);

  const visibleParticipants = useMemo(() => {
    if (!selectedOrgIdNum) return participants;
    const sameOrg = participants.filter((p) => p.organization_id === selectedOrgIdNum);
    const others = participants.filter((p) => p.organization_id !== selectedOrgIdNum);
    return onlyOrgScope && sameOrg.length > 0 ? sameOrg : [...sameOrg, ...others];
  }, [participants, selectedOrgIdNum, onlyOrgScope]);

  useEffect(() => {
    if (!createOpen || !form.room_id || !form.scheduled_start) {
      setRoomConflictMsg('');
      return;
    }
    let cancelled = false;
    api
      .checkRoomConflict({
        room_id: Number(form.room_id),
        scheduled_start: new Date(form.scheduled_start).toISOString(),
      })
      .then((res) => {
        if (!cancelled) setRoomConflictMsg(res.conflict ? res.message : '');
      })
      .catch(() => {
        if (!cancelled) setRoomConflictMsg('');
      });
    return () => {
      cancelled = true;
    };
  }, [createOpen, form.room_id, form.scheduled_start]);

  const handleOrgChange = (nextOrgId: string) => {
    const orgNum = nextOrgId ? Number(nextOrgId) : null;
    const orgRooms = orgNum ? rooms.filter((r) => r.organization_id === orgNum) : rooms;
    const orgParts = orgNum ? participants.filter((p) => p.organization_id === orgNum) : participants;
    setForm((prev) => ({
      ...prev,
      organization_id: nextOrgId,
      room_id: orgRooms[0] ? String(orgRooms[0].id) : prev.room_id,
      host_id: orgParts[0] ? String(orgParts[0].id) : prev.host_id,
      participant_ids: orgParts.length > 0 ? orgParts.slice(0, 3).map((p) => p.id) : prev.participant_ids,
    }));
  };

  useEffect(() => {
    if (createSignal > 0) {
      openCreateModal();
    }
  }, [createSignal]);

  const toggleParticipant = (pid: number) => {
    setForm((prev) => ({
      ...prev,
      participant_ids: prev.participant_ids.includes(pid)
        ? prev.participant_ids.filter((id) => id !== pid)
        : [...prev.participant_ids, pid],
    }));
  };

  const handleCreate = async () => {
    const inferredTitle =
      form.title.trim() ||
      (quickInputMode === 'audio' && quickAudioFile
        ? quickAudioFile.name.replace(/\.[^/.]+$/, '').trim()
        : '');
    if (!inferredTitle) {
      notify('请输入会议标题', 'error');
      return;
    }
    setCreating(true);
    setCreateStepNote('正在创建会议...');
    try {
      const created = await api.createMeeting({
        title: inferredTitle,
        scene_type: form.scene_type,
        status: 'in_progress',
        language: form.language,
        target_language: form.target_language,
        organization_id: form.organization_id ? Number(form.organization_id) : null,
        room_id: form.room_id ? Number(form.room_id) : null,
        template_id: form.template_id ? Number(form.template_id) : null,
        host_id: form.host_id ? Number(form.host_id) : null,
        scheduled_start: form.scheduled_start ? new Date(form.scheduled_start).toISOString() : undefined,
        participant_ids: form.participant_ids,
        force_schedule: forceSchedule,
      });

      let hasTranscriptReady = false;
      if (quickInputMode === 'audio' && quickAudioFile) {
        setCreateStepNote('会议已创建，正在上传并转写录音...');
        try {
          const uploadRes = await api.uploadAudio(created.id, quickAudioFile, {
            language: form.language,
          });
          hasTranscriptReady = Boolean(uploadRes.segments && uploadRes.segments.length > 0);
          notify(
            hasTranscriptReady
              ? `已创建「${created.title}」并识别 ${uploadRes.segments.length} 条转写`
              : uploadRes.message || `已创建「${created.title}」并保存录音`,
            'success'
          );
        } catch (uploadErr) {
          notify(`会议已创建，但录音转写未完成：${(uploadErr as Error).message}`, 'info');
        }
      } else if (quickInputMode === 'text' && quickRawText.trim()) {
        setCreateStepNote('会议已创建，正在导入会议文字稿...');
        try {
          const imported = await api.importTranscriptText(created.id, {
            raw_text: quickRawText.trim(),
            language: form.language,
          });
          hasTranscriptReady = imported.length > 0;
          notify(`已创建「${created.title}」并导入 ${imported.length} 条对话转写`, 'success');
        } catch (importErr) {
          notify(`会议已创建，但文字稿导入失败：${(importErr as Error).message}`, 'info');
        }
      } else {
        notify(`已创建会议「${created.title}」`, 'success');
      }

      setCreateOpen(false);
      if (hasTranscriptReady && autoRunAfterCreate && onAutoRunMeeting) {
        onAutoRunMeeting(created.id);
      } else {
        onSelectMeeting(created.id);
      }
    } catch (err) {
      notify(`创建会议失败：${(err as Error).message}`, 'error');
    } finally {
      setCreating(false);
      setCreateStepNote('');
    }
  };

  const handleDelete = async (e: React.MouseEvent, m: Meeting) => {
    e.stopPropagation();
    const ok = await confirm({
      title: '删除会议确认',
      message: `确定要永久删除会议「${m.title}」及其关联的转写片段、纪要版本与待办事项吗？此操作无法撤销。`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteMeeting(m.id);
      setMeetings((prev) => prev.filter((item) => item.id !== m.id));
      onMeetingDeleted?.(m.id);
      api
        .getDashboard()
        .then((dash) => setDashboard(dash))
        .catch(() => {});
      notify('会议已删除', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  const kpis = [
    {
      label: '会议总数',
      value: dashboard?.meetings ?? meetings.length,
      sub: `进行中 ${meetings.filter((m) => m.status === 'in_progress').length} 场 · 已完成 ${meetings.filter((m) => m.status === 'completed').length} 场`,
      icon: Calendar,
      accent: 'bg-indigo-50 text-indigo-600',
    },
    {
      label: '结构化纪要',
      value: dashboard?.minutes ?? meetings.filter((m) => m.has_minutes).length,
      sub: '支持多版本 Diff、回滚与打印报告',
      icon: FileText,
      accent: 'bg-violet-50 text-violet-600',
    },
    {
      label: '行动待办项',
      value: dashboard?.action_items ?? 0,
      sub: `待确认 ${dashboard?.pending_action_items ?? 0} 项`,
      icon: CheckSquare,
      accent: 'bg-emerald-50 text-emerald-600',
    },
    {
      label: '参会人员库',
      value: dashboard?.participants ?? participants.length,
      sub: `${dashboard?.organizations ?? orgs.length} 个组织 · ${dashboard?.rooms ?? rooms.length} 间会议室`,
      icon: Users,
      accent: 'bg-sky-50 text-sky-600',
    },
  ];

  return (
    <div className="p-6 max-w-[1440px] w-full mx-auto space-y-6">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-900 tracking-tight flex items-center gap-2">
            会议中心
            <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200/80 text-[11px] font-medium">
              MeetingMind AI
            </span>
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            管理全部会议，点击任意会议进入工作台完成转写、纪要、双语对照、待办确认与邮件交付
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {onOpenSettings && (
            <button
              type="button"
              onClick={onOpenSettings}
              className="h-10 px-3.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
            >
              <Settings className="w-3.5 h-3.5 text-slate-500" />
              模型与设置
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              void (async () => {
                try {
                  const created = await api.createMeeting({
                    title: '快速体验：智能仓储接口联调评审会',
                    scene_type: 'meeting',
                    status: 'in_progress',
                    language: 'zh',
                    target_language: 'en',
                  });
                  await api.importTranscriptText(created.id, {
                    raw_text: [
                      '[00:05] 张经理：大家好，今天确认仓储系统新版扫码入库和 WMS 接口联调安排。',
                      '[00:20] 李工：我们决定本周五前在华东仓正式上线新版波次拣货接口，没有异议。',
                      '[00:38] 王主管：当前的风险是旧款 PDA 扫码枪在弱网下偶尔断连，需要补充离线队列机制。',
                      '[00:55] 张经理：请李工在周四前提交接口压测报告，请王主管在下周一前准备离线扫码方案。',
                    ].join('\n'),
                    language: 'zh',
                  });
                  notify('已创建快速体验会议并导入示例转写，正在进入工作台...', 'success');
                  onSelectMeeting(created.id);
                } catch (err) {
                  notify(`创建示例会议失败：${(err as Error).message}`, 'error');
                }
              })();
            }}
            className="h-10 px-3.5 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 transition-colors"
          >
            <Sparkles className="w-3.5 h-3.5" />
            一键快速体验
          </button>
          <button
            onClick={openCreateModal}
            className="h-10 px-4 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white text-xs font-medium inline-flex items-center gap-2 shadow-sm transition-all"
          >
            <Plus className="w-4 h-4" />
            新建会议
          </button>
        </div>
      </div>

      {/* KPI Metrics Grid */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        {kpis.map((card) => {
          const Icon = card.icon;
          return (
            <div
              key={card.label}
              className="bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex items-start justify-between gap-3"
            >
              <div>
                <div className="text-xs text-slate-500 font-medium">{card.label}</div>
                <div className="text-2xl font-bold text-slate-900 mt-1 font-mono">{card.value}</div>
                <div className="text-[11px] text-slate-400 mt-1">{card.sub}</div>
              </div>
              <div className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${card.accent}`}>
                <Icon className="w-5 h-5" />
              </div>
            </div>
          );
        })}
      </div>

      {/* Filters & Search Bar */}
      <div className="bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {[
            { id: 'all', label: `全部场景 (${meetings.length})` },
            { id: 'meeting', label: '项目会议' },
            { id: 'classroom', label: '课程培训' },
            { id: 'interview', label: '客户访谈' },
          ].map((s) => (
            <button
              key={s.id}
              onClick={() => setSceneFilter(s.id)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                sceneFilter === s.id
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-slate-600 hover:bg-slate-100'
              }`}
            >
              {s.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="h-9 px-3 rounded-xl border border-slate-200 bg-slate-50 text-xs text-slate-700"
          >
            <option value="all">全部状态</option>
            <option value="scheduled">待开始</option>
            <option value="in_progress">进行中</option>
            <option value="completed">已完成</option>
            <option value="archived">已归档</option>
          </select>

          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索会议标题、会议室或组织..."
              className="h-9 pl-8 pr-3 w-64 rounded-xl border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
            />
          </div>
        </div>
      </div>

      {/* Meetings Grid */}
      {loading ? (
        <div className="py-20 flex items-center justify-center gap-2 text-slate-500 text-sm">
          <Loader2 className="w-5 h-5 animate-spin text-indigo-600" />
          正在加载会议工作空间...
        </div>
      ) : filteredMeetings.length === 0 ? (
        <div className="bg-white rounded-2xl border border-slate-200/80 py-16 text-center">
          <Sparkles className="w-10 h-10 text-slate-300 mx-auto mb-3" />
          <p className="text-sm font-semibold text-slate-700">暂无符合条件的会议</p>
          <p className="text-xs text-slate-400 mt-1 mb-4">您可以切换筛选条件，或立即新建一场会议开始体验</p>
          <button
            onClick={openCreateModal}
            className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5"
          >
            <Plus className="w-3.5 h-3.5" /> 新建会议
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filteredMeetings.map((m) => {
            const scene = SCENE_META[m.scene_type] || SCENE_META.meeting;
            const st = MEETING_STATUS_META[m.status] || MEETING_STATUS_META.scheduled;
            const orgName = m.organization_name || (m.organization_id ? orgMap.get(m.organization_id) : null);
            const roomName = m.room_name || (m.room_id ? roomMap.get(m.room_id) : null);
            const tplName = m.template_name || (m.template_id ? tplMap.get(m.template_id) : null);

            return (
              <div
                key={m.id}
                role="button"
                tabIndex={0}
                aria-label={`进入会议：${m.title}`}
                onClick={() => onSelectMeeting(m.id)}
                onKeyDown={(e) => {
                  if (e.target !== e.currentTarget) return;
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    onSelectMeeting(m.id);
                  }
                }}
                className="group bg-white rounded-2xl border border-slate-200/80 hover:border-indigo-300 p-5 shadow-soft hover:shadow-card transition-all cursor-pointer flex flex-col justify-between gap-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500/60 focus-visible:ring-offset-2"
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${scene.bg} ${scene.color} ${scene.border}`}
                      >
                        {scene.label}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border ${st.badge}`}
                      >
                        <span className={`w-1.5 h-1.5 rounded-full ${st.dot}`} />
                        {st.label}
                      </span>
                      {m.audio_file_path && (
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-sky-50 text-sky-700 border border-sky-200">
                          <Volume2 className="w-2.5 h-2.5" /> 含录音
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={(e) => handleDelete(e, m)}
                      className="p-1.5 rounded-lg text-slate-300 hover:text-rose-600 hover:bg-rose-50 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus:opacity-100 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-rose-500/40 transition-all"
                      title="删除会议"
                      aria-label={`删除会议：${m.title}`}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>

                  <div>
                    <h3 className="text-base font-bold text-slate-900 group-hover:text-indigo-700 transition-colors line-clamp-2 leading-snug">
                      {m.title}
                    </h3>
                    {tplName && (
                      <div className="text-[11px] text-slate-400 mt-1">模板：{tplName}</div>
                    )}
                  </div>

                  <div className="space-y-1.5 text-xs text-slate-500">
                    <div className="flex items-center gap-2">
                      <Clock className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                      <span className="truncate">{formatDateTime(m.scheduled_start || m.created_at)}</span>
                    </div>
                    <div className="flex items-center gap-3 flex-wrap">
                      {orgName && (
                        <span className="inline-flex items-center gap-1 truncate">
                          <Building2 className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                          {orgName}
                        </span>
                      )}
                      {roomName && (
                        <span className="inline-flex items-center gap-1 truncate">
                          <MapPin className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                          {roomName}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                      <Languages className="w-3.5 h-3.5" />
                      <span>
                        {LANG_LABELS[m.language] || m.language} → {LANG_LABELS[m.target_language] || m.target_language}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="pt-3 border-t border-slate-100 flex items-center justify-between text-xs">
                  <div className="flex items-center gap-2 text-[11px] text-slate-500">
                    {m.transcript_count != null && (
                      <span className="px-2 py-0.5 rounded-md bg-slate-100">转写 {m.transcript_count}</span>
                    )}
                    {m.action_item_count != null && (
                      <span className="px-2 py-0.5 rounded-md bg-emerald-50 text-emerald-700">
                        待办 {m.action_item_count}
                      </span>
                    )}
                    {m.has_minutes && (
                      <span className="px-2 py-0.5 rounded-md bg-indigo-50 text-indigo-700 font-medium">
                        已出纪要
                      </span>
                    )}
                  </div>

                  <span className="text-indigo-600 font-medium inline-flex items-center gap-1 group-hover:translate-x-0.5 transition-transform">
                    进入工作台 <ArrowRight className="w-3.5 h-3.5" />
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Create Meeting Modal */}
      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        size="lg"
        title="新建智能会议"
        subtitle="配置场景类型、会议模板、语言方向与参会人员，创建后将立即进入会议工作台"
        footer={
          <>
            <button
              onClick={() => setCreateOpen(false)}
              className="px-4 py-2 rounded-xl border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-100"
            >
              取消
            </button>
            <button
              onClick={handleCreate}
              disabled={creating}
              className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {creating && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              {creating && createStepNote
                ? createStepNote
                : quickInputMode !== 'none' && ((quickInputMode === 'audio' && quickAudioFile) || (quickInputMode === 'text' && quickRawText.trim())) && autoRunAfterCreate
                  ? '创建、录入并自动生成纪要'
                  : '创建并进入工作台'}
            </button>
          </>
        }
      >
        <div className="space-y-4 text-xs">
          <div>
            <label className="block font-medium text-slate-700 mb-1">会议标题 *</label>
            <input
              type="text"
              value={form.title}
              onChange={(e) => setForm({ ...form, title: e.target.value })}
              placeholder="例如：Q4 AI 智能纪要平台架构评审会"
              className="w-full h-9 px-3 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">适用场景</label>
              <select
                value={form.scene_type}
                onChange={(e) => setForm({ ...form, scene_type: e.target.value })}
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
                value={form.language}
                onChange={(e) => setForm({ ...form, language: e.target.value })}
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
                value={form.target_language}
                onChange={(e) => setForm({ ...form, target_language: e.target.value })}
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
                value={form.organization_id}
                onChange={(e) => handleOrgChange(e.target.value)}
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
                value={form.room_id}
                onChange={(e) => setForm({ ...form, room_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">线上会议 / 未分配</option>
                {visibleRooms.map((r) => (
                  <option key={r.id} value={r.id}>
                    {selectedOrgIdNum && r.organization_id === selectedOrgIdNum ? '★ ' : ''}
                    {r.name} · {r.location || `${r.capacity}人`}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {roomConflictMsg && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-amber-900 flex flex-wrap items-center justify-between gap-2">
              <span>{roomConflictMsg}</span>
              <label className="inline-flex items-center gap-1.5 font-medium cursor-pointer">
                <input
                  type="checkbox"
                  checked={forceSchedule}
                  onChange={(e) => setForceSchedule(e.target.checked)}
                  className="rounded border-amber-400 text-amber-600"
                />
                允许强制冲突预约
              </label>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">主持人</label>
              <select
                aria-label="主持人"
                value={form.host_id}
                onChange={(e) => setForm({ ...form, host_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">未指定主持人</option>
                {visibleParticipants.map((p) => (
                  <option key={p.id} value={p.id}>
                    {selectedOrgIdNum && p.organization_id === selectedOrgIdNum ? '★ ' : ''}
                    {p.name}
                    {p.role_title ? ` (${p.role_title})` : ''}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">会议纪要模板</label>
              <select
                value={form.template_id}
                onChange={(e) => setForm({ ...form, template_id: e.target.value })}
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
              <label className="block font-medium text-slate-700 mb-1">会议开始时间</label>
              <input
                type="datetime-local"
                value={form.scheduled_start}
                onChange={(e) => setForm({ ...form, scheduled_start: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              />
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="font-medium text-slate-700">
                参会人员多选（已选 {form.participant_ids.length} 人）
              </label>
              {selectedOrgIdNum && (
                <label className="inline-flex items-center gap-1 text-[11px] text-slate-500 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={onlyOrgScope}
                    onChange={(e) => setOnlyOrgScope(e.target.checked)}
                    className="rounded border-slate-300 text-indigo-600"
                  />
                  仅显示本组织成员与会议室
                </label>
              )}
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-40 overflow-y-auto p-2.5 rounded-xl bg-slate-50 border border-slate-200">
              {visibleParticipants.map((p) => {
                const checked = form.participant_ids.includes(p.id);
                return (
                  <label
                    key={p.id}
                    className={`flex items-start gap-2 p-2 rounded-lg border cursor-pointer transition-colors ${
                      checked
                        ? 'bg-indigo-50 border-indigo-300 text-indigo-900'
                        : 'bg-white border-slate-200 hover:bg-slate-50'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleParticipant(p.id)}
                      className="mt-0.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                    />
                    <div className="min-w-0">
                      <div className="font-medium truncate">{p.name}</div>
                      <div className="text-[10px] text-slate-500 truncate">
                        {p.role_title || p.department || '参会人'}
                      </div>
                    </div>
                  </label>
                );
              })}
            </div>
          </div>

          {/* Optional One-Step Audio/Text Quick Import & Auto-Run */}
          <div className="pt-3 border-t border-slate-100 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-medium text-slate-700 flex items-center gap-1.5">
                <Sparkles className="w-3.5 h-3.5 text-indigo-600" />
                一步录入与自动生成（可选）
              </span>
              <div className="inline-flex rounded-lg border border-slate-200 p-0.5 bg-slate-50">
                {[
                  { id: 'none', label: '稍后在工作台录入' },
                  { id: 'audio', label: '直接附带录音文件' },
                  { id: 'text', label: '直接粘贴文字稿' },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setQuickInputMode(opt.id as 'none' | 'audio' | 'text')}
                    className={`px-2.5 py-1 rounded-md text-[11px] font-medium transition-all ${
                      quickInputMode === opt.id
                        ? 'bg-white text-indigo-700 shadow-sm'
                        : 'text-slate-600 hover:text-slate-900'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            {quickInputMode === 'audio' && (
              <div className="rounded-xl bg-indigo-50/50 border border-indigo-200/70 p-3 space-y-2">
                <input
                  type="file"
                  accept="audio/*,.wav,.mp3,.m4a,.ogg,.webm,.flac,.aac,.opus"
                  aria-label="选择会议录音文件"
                  onChange={(e) => {
                    const f = e.target.files?.[0] || null;
                    setQuickAudioFile(f);
                    if (f && !form.title.trim()) {
                      setForm((prev) => ({
                        ...prev,
                        title: f.name.replace(/\.[^/.]+$/, '').trim(),
                      }));
                    }
                  }}
                  className="block w-full text-xs text-slate-600 file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border-0 file:text-xs file:font-medium file:bg-indigo-600 file:text-white hover:file:bg-indigo-700"
                />
                {quickAudioFile && (
                  <div className="text-[11px] text-indigo-700">
                    已选录音：{quickAudioFile.name}（{(quickAudioFile.size / 1024).toFixed(1)} KB）
                  </div>
                )}
              </div>
            )}

            {quickInputMode === 'text' && (
              <textarea
                rows={4}
                aria-label="会议文字稿内容"
                value={quickRawText}
                onChange={(e) => setQuickRawText(e.target.value)}
                placeholder={'每行支持「[00:05] 发言人：内容」或「发言人：内容」，例如：\n张磊：今天确认仓储接口上线时间。\n李敏：我们决定周五前完成压测。'}
                className="w-full p-2.5 rounded-xl border border-slate-200 bg-white text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
              />
            )}

            {((quickInputMode === 'audio' && quickAudioFile) ||
              (quickInputMode === 'text' && quickRawText.trim())) && (
              <label className="inline-flex items-center gap-2 text-xs text-indigo-800 bg-indigo-50 px-3 py-2 rounded-xl border border-indigo-200/80 cursor-pointer">
                <input
                  type="checkbox"
                  checked={autoRunAfterCreate}
                  onChange={(e) => setAutoRunAfterCreate(e.target.checked)}
                  className="rounded border-indigo-300 text-indigo-600 focus:ring-indigo-500"
                />
                录入完成后自动进入工作台并运行全流程纪要 Agent
              </label>
            )}
          </div>
        </div>
      </Modal>
    </div>
  );
};

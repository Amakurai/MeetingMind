import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Building2,
  DoorOpen,
  Users,
  Calendar,
  FileText,
  CheckSquare,
  Sliders,
  Plus,
  Search,
  Pencil,
  Trash2,
  ExternalLink,
  CheckCheck,
  Save,
  Loader2,
  RefreshCw,
  PieChart,
  Activity,
  PlugZap,
  RotateCcw,
  CheckCircle2,
  AlertCircle,
  FolderOpen,
  HardDriveDownload,
  HardDrive,
  Eye,
  Archive,
  Cpu,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import type {
  ActionItem,
  AdminAnalytics,
  AgentRunLog,
  DashboardStats,
  Meeting,
  MeetingRoom,
  MeetingTemplate,
  MinutesDocument,
  Organization,
  Participant,
  SystemSettings,
  TestConnectionResult,
  ToolTrace,
} from '../types';
import {
  ACTION_STATUS_META,
  formatApiDateTimeInput,
  formatDateTime,
  formatLocalDateTimeInput,
  formatSeconds,
  MEETING_STATUS_META,
  MINUTES_STATUS_META,
  parseToolTraces,
  PRIORITY_META,
  SCENE_META,
} from '../utils/format';
import {
  backupDatabase,
  formatBytes,
  getDesktopAppInfo,
  openDataDirectory,
  type DesktopAppInfo,
} from '../utils/desktop';
import { MarkdownRenderer } from '../components/MarkdownRenderer';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';
import type { WorkbenchTab } from './WorkbenchPage';

function KeyInput({ label, stored, value, onChange }: {
  label: string;
  stored?: boolean;
  value?: string;
  onChange: (value?: string) => void;
}) {
  const clearing = stored && value === '';
  return (
    <div>
      <div className="flex justify-between items-center mb-1">
        <label htmlFor={label} className="font-medium text-slate-700">{label}</label>
        {stored && (
          <button type="button" className="text-xs text-indigo-600 hover:underline"
            onClick={() => onChange(clearing ? undefined : '')}>
            {clearing ? '撤销清除' : '清除已保存的密钥'}
          </button>
        )}
      </div>
      <input
        id={label} type="password" autoComplete="new-password" value={value ?? ''}
        onChange={(e) => onChange(e.target.value || undefined)}
        placeholder={clearing ? '保存后将清除密钥' : stored ? '已配置，留空保留原密钥' : '未配置'}
        className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
      />
    </div>
  );
}

export type AdminModule =
  | 'organizations'
  | 'rooms'
  | 'participants'
  | 'meetings'
  | 'minutes'
  | 'action_items'
  | 'agent_runs'
  | 'settings';

const PAGE_SIZE = 15;

const AGENT_TASK_LABELS: Record<string, string> = {
  minutes_pipeline: '纪要生成流水线',
  voice_qa: '语音/文本会议问答',
  sql_agent: '只读 SQL 数据分析',
  translate: '双语同传与润色',
  email_draft: '跟进邮件草稿',
  organize_transcript: '转写口语整理',
  terminology_check: '专业术语纠偏',
};

interface AdminPageProps {
  initialModule?: AdminModule;
  onOpenMeeting: (meetingId: number, tab?: WorkbenchTab) => void;
  onMeetingUpdated?: (meeting: Meeting) => void;
  onMeetingDeleted?: (meetingId: number) => void;
  onHealthChanged?: () => void;
}

const ROOM_STATUS_META: Record<string, { label: string; badge: string }> = {
  available: { label: '可用', badge: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  occupied: { label: '占用中', badge: 'bg-amber-50 text-amber-700 border-amber-200' },
  maintenance: { label: '维护中', badge: 'bg-rose-50 text-rose-700 border-rose-200' },
};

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

export const AdminPage: React.FC<AdminPageProps> = ({
  initialModule = 'organizations',
  onOpenMeeting,
  onMeetingUpdated,
  onMeetingDeleted,
  onHealthChanged,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [module, setModule] = useState<AdminModule>(initialModule);
  const [loading, setLoading] = useState(true);
  const [keyword, setKeyword] = useState('');
  const [desktopInfo, setDesktopInfo] = useState<DesktopAppInfo | null>(null);
  const [backingUp, setBackingUp] = useState(false);

  useEffect(() => {
    setModule(initialModule);
  }, [initialModule]);

  useEffect(() => {
    const syncDesktopInfo = () => {
      void getDesktopAppInfo().then((info) => {
        if (info) setDesktopInfo(info);
      });
    };
    syncDesktopInfo();
    window.addEventListener('pywebviewready', syncDesktopInfo);
    return () => window.removeEventListener('pywebviewready', syncDesktopInfo);
  }, []);

  const [dashboard, setDashboard] = useState<DashboardStats | null>(null);
  const [analytics, setAnalytics] = useState<AdminAnalytics | null>(null);
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [rooms, setRooms] = useState<MeetingRoom[]>([]);
  const [participants, setParticipants] = useState<Participant[]>([]);
  const [templates, setTemplates] = useState<MeetingTemplate[]>([]);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [minutesList, setMinutesList] = useState<MinutesDocument[]>([]);
  const [actionItems, setActionItems] = useState<ActionItem[]>([]);
  const savedSettings = useRef<SystemSettings | null>(null);
  const [settings, setSettings] = useState<SystemSettings>({
    llm_base_url: '',
    llm_model: 'gpt-4o-mini',
    asr_mode: 'local',
  });

  // Connectivity test & demo reset states
  const [testingTarget, setTestingTarget] = useState<'llm' | 'embedding' | 'asr' | null>(null);
  const [connResult, setConnResult] = useState<TestConnectionResult | null>(null);
  const [resettingDemo, setResettingDemo] = useState(false);

  // Extra filters & pagination
  const [meetingStatusFilter, setMeetingStatusFilter] = useState('all');
  const [minutesStatusFilter, setMinutesStatusFilter] = useState('all');
  const [actionStatusFilter, setActionStatusFilter] = useState('all');
  const [actionPriorityFilter, setActionPriorityFilter] = useState('all');
  const [selectedActionIds, setSelectedActionIds] = useState<number[]>([]);
  const [previewMinutes, setPreviewMinutes] = useState<MinutesDocument | null>(null);
  const [archivingMinutesId, setArchivingMinutesId] = useState<number | null>(null);

  // Global Agent Run Audit state (loaded lazily when tab is active)
  const [agentRuns, setAgentRuns] = useState<AgentRunLog[]>([]);
  const [agentRunsLoading, setAgentRunsLoading] = useState(false);
  const [agentTaskFilter, setAgentTaskFilter] = useState('all');
  const [agentStatusFilter, setAgentStatusFilter] = useState('all');
  const [page, setPage] = useState(1);

  // Modal states
  const [saving, setSaving] = useState(false);

  const [orgModal, setOrgModal] = useState<{ open: boolean; item: Organization | null }>({ open: false, item: null });
  const [orgForm, setOrgForm] = useState({ name: '', code: '', description: '', parent_id: '' });

  const [roomModal, setRoomModal] = useState<{ open: boolean; item: MeetingRoom | null }>({ open: false, item: null });
  const [roomForm, setRoomForm] = useState({
    name: '',
    location: '',
    capacity: 12,
    equipment: '4K大屏, 全向麦克风, 无线投屏',
    status: 'available',
    organization_id: '',
  });

  const [partModal, setPartModal] = useState<{ open: boolean; item: Participant | null }>({ open: false, item: null });
  const [partForm, setPartForm] = useState({
    name: '',
    email: '',
    role_title: '',
    department: '',
    aliases: '',
    expertise: '',
    organization_id: '',
  });

  const [meetingModal, setMeetingModal] = useState<{ open: boolean; item: Meeting | null }>({ open: false, item: null });
  const [meetingForm, setMeetingForm] = useState({
    title: '',
    scene_type: 'meeting',
    status: 'scheduled',
    language: 'zh',
    target_language: 'en',
    organization_id: '',
    room_id: '',
    template_id: '',
    host_id: '',
    scheduled_start: '',
    participant_ids: [] as number[],
  });

  const [actModal, setActModal] = useState<{ open: boolean; item: ActionItem | null }>({ open: false, item: null });
  const [actForm, setActForm] = useState({
    meeting_id: '',
    title: '',
    description: '',
    assignee_name: '',
    due_date: '',
    priority: 'medium',
    status: 'pending_confirm',
  });

  const loadAll = async () => {
    setLoading(true);
    try {
      const [dash, ana, o, r, p, tpls, m, min, act, st] = await Promise.all([
        api.getDashboard().catch(() => null),
        api.getAdminAnalytics().catch(() => null),
        api.listOrganizations().catch(() => []),
        api.listRooms().catch(() => []),
        api.listParticipants().catch(() => []),
        api.listTemplates().catch(() => []),
        api.listMeetings().catch(() => []),
        api.listAdminMinutes().catch(() => []),
        api.listActionItems().catch(() => []),
        api.getSettings().catch(() => null),
      ]);
      setDashboard(dash);
      setAnalytics(ana);
      setOrgs(o);
      setRooms(r);
      setParticipants(p);
      setTemplates(tpls);
      setMeetings(m);
      setMinutesList(min);
      setActionItems(act);
      if (st) {
        savedSettings.current = st;
        setSettings(st);
      } else {
        notify('未能读取系统设置，请刷新后重试', 'error');
      }
    } catch (err) {
      notify(`加载管理数据失败：${(err as Error).message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const loadAgentRuns = async () => {
    if (typeof api.listAdminAgentRuns !== 'function') return;
    setAgentRunsLoading(true);
    try {
      const list = await api.listAdminAgentRuns({ limit: 100 }).catch(() => []);
      setAgentRuns(list);
    } finally {
      setAgentRunsLoading(false);
    }
  };

  useEffect(() => {
    if (module === 'agent_runs') {
      void loadAgentRuns();
    }
  }, [module]);

  useEffect(() => {
    setPage(1);
  }, [
    module,
    keyword,
    meetingStatusFilter,
    minutesStatusFilter,
    actionStatusFilter,
    actionPriorityFilter,
    agentTaskFilter,
    agentStatusFilter,
  ]);

  const orgMap = useMemo(() => new Map(orgs.map((o) => [o.id, o.name])), [orgs]);
  const roomMap = useMemo(() => new Map(rooms.map((r) => [r.id, r.name])), [rooms]);
  const participantMap = useMemo(() => new Map(participants.map((p) => [p.id, p.name])), [participants]);
  const meetingMap = useMemo(() => new Map(meetings.map((m) => [m.id, m.title])), [meetings]);

  const kw = keyword.trim().toLowerCase();

  const filteredOrgs = useMemo(
    () =>
      orgs.filter(
        (o) =>
          !kw ||
          o.name.toLowerCase().includes(kw) ||
          o.code.toLowerCase().includes(kw) ||
          (o.description || '').toLowerCase().includes(kw)
      ),
    [orgs, kw]
  );

  const filteredRooms = useMemo(
    () =>
      rooms.filter(
        (r) =>
          !kw ||
          r.name.toLowerCase().includes(kw) ||
          (r.location || '').toLowerCase().includes(kw) ||
          (r.equipment || '').toLowerCase().includes(kw)
      ),
    [rooms, kw]
  );

  const filteredParticipants = useMemo(
    () =>
      participants.filter(
        (p) =>
          !kw ||
          p.name.toLowerCase().includes(kw) ||
          (p.email || '').toLowerCase().includes(kw) ||
          (p.department || '').toLowerCase().includes(kw) ||
          (p.expertise || '').toLowerCase().includes(kw)
      ),
    [participants, kw]
  );

  const filteredMeetings = useMemo(
    () =>
      meetings.filter((m) => {
        if (meetingStatusFilter !== 'all' && m.status !== meetingStatusFilter) return false;
        if (!kw) return true;
        const orgName = m.organization_name || (m.organization_id ? orgMap.get(m.organization_id) : '') || '';
        const roomName = m.room_name || (m.room_id ? roomMap.get(m.room_id) : '') || '';
        const hostName = m.host_name || (m.host_id ? participantMap.get(m.host_id) : '') || '';
        return (
          m.title.toLowerCase().includes(kw) ||
          orgName.toLowerCase().includes(kw) ||
          roomName.toLowerCase().includes(kw) ||
          hostName.toLowerCase().includes(kw)
        );
      }),
    [meetings, kw, meetingStatusFilter, orgMap, roomMap, participantMap]
  );

  const filteredMinutes = useMemo(
    () =>
      minutesList.filter((doc) => {
        if (minutesStatusFilter !== 'all' && doc.status !== minutesStatusFilter) return false;
        if (!kw) return true;
        return (
          doc.title.toLowerCase().includes(kw) ||
          (doc.summary || '').toLowerCase().includes(kw) ||
          (meetingMap.get(doc.meeting_id) || '').toLowerCase().includes(kw)
        );
      }),
    [minutesList, kw, minutesStatusFilter, meetingMap]
  );

  const filteredActions = useMemo(
    () =>
      actionItems.filter((a) => {
        if (actionStatusFilter !== 'all' && a.status !== actionStatusFilter) return false;
        if (actionPriorityFilter !== 'all' && a.priority !== actionPriorityFilter) return false;
        if (!kw) return true;
        return (
          a.title.toLowerCase().includes(kw) ||
          (a.description || '').toLowerCase().includes(kw) ||
          (a.assignee_name || '').toLowerCase().includes(kw)
        );
      }),
    [actionItems, kw, actionStatusFilter, actionPriorityFilter]
  );

  const filteredAgentRuns = useMemo(
    () =>
      agentRuns.filter((log) => {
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
      }),
    [agentRuns, kw, agentTaskFilter, agentStatusFilter, meetingMap]
  );

  const slicePage = <T,>(items: T[]): T[] => items.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const pagedOrgs = useMemo(() => slicePage(filteredOrgs), [filteredOrgs, page]);
  const pagedRooms = useMemo(() => slicePage(filteredRooms), [filteredRooms, page]);
  const pagedParticipants = useMemo(() => slicePage(filteredParticipants), [filteredParticipants, page]);
  const pagedMeetings = useMemo(() => slicePage(filteredMeetings), [filteredMeetings, page]);
  const pagedMinutes = useMemo(() => slicePage(filteredMinutes), [filteredMinutes, page]);
  const pagedActions = useMemo(() => slicePage(filteredActions), [filteredActions, page]);
  const pagedAgentRuns = useMemo(() => slicePage(filteredAgentRuns), [filteredAgentRuns, page]);

  const activeTotalCount =
    module === 'organizations'
      ? filteredOrgs.length
      : module === 'rooms'
        ? filteredRooms.length
        : module === 'participants'
          ? filteredParticipants.length
          : module === 'meetings'
            ? filteredMeetings.length
            : module === 'minutes'
              ? filteredMinutes.length
              : module === 'action_items'
                ? filteredActions.length
                : module === 'agent_runs'
                  ? filteredAgentRuns.length
                  : 0;
  const totalPages = Math.max(1, Math.ceil(activeTotalCount / PAGE_SIZE));

  const getExcludedParentOrgIds = (editingId?: number | null): Set<number> => {
    const excluded = new Set<number>();
    if (!editingId) return excluded;
    const stack = [editingId];
    while (stack.length > 0) {
      const curr = stack.pop()!;
      if (excluded.has(curr)) continue;
      excluded.add(curr);
      orgs.forEach((o) => {
        if (o.parent_id === curr && !excluded.has(o.id)) {
          stack.push(o.id);
        }
      });
    }
    return excluded;
  };

  // Donut chart geometry for meetings_by_scene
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

  // --- Organization Handlers ---
  const openOrg = (item?: Organization) => {
    setOrgModal({ open: true, item: item || null });
    setOrgForm({
      name: item?.name || '',
      code: item?.code || '',
      description: item?.description || '',
      parent_id: item?.parent_id ? String(item.parent_id) : '',
    });
  };
  const saveOrg = async () => {
    if (!orgForm.name.trim() || !orgForm.code.trim()) return notify('请填写组织名称和编码', 'error');
    setSaving(true);
    try {
      const payload = {
        name: orgForm.name.trim(),
        code: orgForm.code.trim(),
        description: orgForm.description,
        parent_id: orgForm.parent_id ? Number(orgForm.parent_id) : null,
      };
      if (orgModal.item) await api.updateOrganization(orgModal.item.id, payload);
      else await api.createOrganization(payload);
      setOrgModal({ open: false, item: null });
      await loadAll();
      notify('组织保存成功', 'success');
    } catch (e) {
      notify((e as Error).message, 'error');
    } finally {
      setSaving(false);
    }
  };
  const delOrg = async (o: Organization) => {
    const ok = await confirm({
      title: '删除组织机构',
      message: `确定要删除组织「${o.name} (${o.code})」吗？`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteOrganization(o.id);
      await loadAll();
      notify('已删除组织', 'info');
    } catch (e) {
      notify((e as Error).message, 'error');
    }
  };

  // --- Room Handlers ---
  const openRoom = (item?: MeetingRoom) => {
    setRoomModal({ open: true, item: item || null });
    setRoomForm({
      name: item?.name || '',
      location: item?.location || '',
      capacity: item?.capacity ?? 12,
      equipment: item?.equipment || '4K会议大屏, 全向麦克风',
      status: item?.status || 'available',
      organization_id: item?.organization_id ? String(item.organization_id) : orgs[0] ? String(orgs[0].id) : '',
    });
  };
  const saveRoom = async () => {
    if (!roomForm.name.trim()) return notify('请填写会议室名称', 'error');
    setSaving(true);
    try {
      const payload = {
        ...roomForm,
        capacity: Number(roomForm.capacity) || 10,
        organization_id: roomForm.organization_id ? Number(roomForm.organization_id) : null,
      };
      if (roomModal.item) await api.updateRoom(roomModal.item.id, payload);
      else await api.createRoom(payload);
      setRoomModal({ open: false, item: null });
      await loadAll();
      notify('会议室保存成功', 'success');
    } catch (e) {
      notify((e as Error).message, 'error');
    } finally {
      setSaving(false);
    }
  };
  const delRoom = async (r: MeetingRoom) => {
    const ok = await confirm({
      title: '删除会议室',
      message: `确定删除会议室「${r.name}」吗？`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteRoom(r.id);
      await loadAll();
      notify('已删除会议室', 'info');
    } catch (e) {
      notify((e as Error).message, 'error');
    }
  };

  // --- Participant Handlers ---
  const openPart = (item?: Participant) => {
    setPartModal({ open: true, item: item || null });
    setPartForm({
      name: item?.name || '',
      email: item?.email || '',
      role_title: item?.role_title || '',
      department: item?.department || '',
      aliases: item?.aliases || '',
      expertise: item?.expertise || '',
      organization_id: item?.organization_id ? String(item.organization_id) : orgs[0] ? String(orgs[0].id) : '',
    });
  };
  const savePart = async () => {
    if (!partForm.name.trim()) return notify('请填写参会人姓名', 'error');
    setSaving(true);
    try {
      const payload = {
        ...partForm,
        organization_id: partForm.organization_id ? Number(partForm.organization_id) : null,
      };
      if (partModal.item) await api.updateParticipant(partModal.item.id, payload);
      else await api.createParticipant(payload);
      setPartModal({ open: false, item: null });
      await loadAll();
      notify('参会人保存成功', 'success');
    } catch (e) {
      notify((e as Error).message, 'error');
    } finally {
      setSaving(false);
    }
  };
  const delPart = async (p: Participant) => {
    const ok = await confirm({
      title: '删除参会人',
      message: `确定从参会人档案中删除「${p.name}」吗？`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteParticipant(p.id);
      await loadAll();
      notify('已删除参会人', 'info');
    } catch (e) {
      notify((e as Error).message, 'error');
    }
  };

  // --- Meeting Handlers ---
  const extractMeetingParticipantIds = (item?: Meeting | null): number[] => {
    if (!item) return [];
    if (Array.isArray(item.participant_ids) && item.participant_ids.length > 0) {
      return Array.from(new Set(item.participant_ids));
    }
    const ids = (item.participants || [])
      .map((p) => p.participant_id ?? p.participant?.id)
      .filter((id): id is number => typeof id === 'number');
    return Array.from(new Set(ids));
  };

  const openMeeting = (item?: Meeting) => {
    setMeetingModal({ open: true, item: item || null });
    if (item) {
      setMeetingForm({
        title: item.title || '',
        scene_type: item.scene_type || 'meeting',
        status: item.status || 'scheduled',
        language: item.language || 'zh',
        target_language: item.target_language || 'en',
        organization_id: item.organization_id ? String(item.organization_id) : '',
        room_id: item.room_id ? String(item.room_id) : '',
        template_id: item.template_id ? String(item.template_id) : '',
        host_id: item.host_id ? String(item.host_id) : '',
        scheduled_start: formatApiDateTimeInput(item.scheduled_start),
        participant_ids: extractMeetingParticipantIds(item),
      });
    } else {
      setMeetingForm({
        title: '',
        scene_type: 'meeting',
        status: 'scheduled',
        language: 'zh',
        target_language: 'en',
        organization_id: orgs[0] ? String(orgs[0].id) : '',
        room_id: rooms[0] ? String(rooms[0].id) : '',
        template_id: templates[0] ? String(templates[0].id) : '',
        host_id: participants[0] ? String(participants[0].id) : '',
        scheduled_start: formatLocalDateTimeInput(new Date()),
        participant_ids: participants.slice(0, 3).map((p) => p.id),
      });
    }
  };

  const toggleMeetingParticipant = (pid: number) => {
    setMeetingForm((prev) => ({
      ...prev,
      participant_ids: prev.participant_ids.includes(pid)
        ? prev.participant_ids.filter((id) => id !== pid)
        : [...prev.participant_ids, pid],
    }));
  };

  const saveMeeting = async () => {
    const title = meetingForm.title.trim();
    if (!title) return notify('请填写会议标题', 'error');
    const parsedStart = meetingForm.scheduled_start ? new Date(meetingForm.scheduled_start) : null;
    const scheduledIso =
      parsedStart && !Number.isNaN(parsedStart.getTime()) ? parsedStart.toISOString() : null;
    const payload = {
      title,
      scene_type: meetingForm.scene_type,
      status: meetingForm.status,
      language: meetingForm.language,
      target_language: meetingForm.target_language,
      organization_id: meetingForm.organization_id ? Number(meetingForm.organization_id) : null,
      room_id: meetingForm.room_id ? Number(meetingForm.room_id) : null,
      template_id: meetingForm.template_id ? Number(meetingForm.template_id) : null,
      host_id: meetingForm.host_id ? Number(meetingForm.host_id) : null,
      scheduled_start: meetingModal.item ? scheduledIso : scheduledIso ?? undefined,
      participant_ids: meetingForm.participant_ids,
    };
    const submitMeeting = async (reqPayload: typeof payload & { force_schedule?: boolean }) => {
      if (meetingModal.item) {
        const updated = await api.updateMeeting(meetingModal.item.id, reqPayload);
        onMeetingUpdated?.(updated);
      } else {
        await api.createMeeting(reqPayload);
      }
      setMeetingModal({ open: false, item: null });
      await loadAll();
      notify(meetingModal.item ? '会议信息已更新' : '会议创建成功', 'success');
    };
    setSaving(true);
    try {
      await submitMeeting(payload);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const ok = await confirm({
          title: '会议室排期冲突',
          message: `${e.message}\n是否仍要强制预约该会议室时段？`,
          confirmText: '强制保存',
          tone: 'warning',
        });
        if (ok) {
          try {
            await submitMeeting({ ...payload, force_schedule: true });
            return;
          } catch (retryErr) {
            notify((retryErr as Error).message, 'error');
            return;
          }
        }
      } else {
        notify((e as Error).message, 'error');
      }
    } finally {
      setSaving(false);
    }
  };

  // --- Action Item Handlers ---
  const openAct = (item?: ActionItem) => {
    setActModal({ open: true, item: item || null });
    setActForm({
      meeting_id: item ? String(item.meeting_id) : meetings[0] ? String(meetings[0].id) : '',
      title: item?.title || '',
      description: item?.description || '',
      assignee_name: item?.assignee_name || '',
      due_date: item?.due_date || '',
      priority: item?.priority || 'medium',
      status: item?.status || 'pending_confirm',
    });
  };
  const saveAct = async () => {
    if (!actForm.title.trim() || !actForm.meeting_id) return notify('请填写任务标题并选择所属会议', 'error');
    setSaving(true);
    try {
      const payload = { ...actForm, meeting_id: Number(actForm.meeting_id) };
      if (actModal.item) await api.updateActionItem(actModal.item.id, payload);
      else await api.createActionItem(payload);
      setActModal({ open: false, item: null });
      await loadAll();
      notify('待办事项保存成功', 'success');
    } catch (e) {
      notify((e as Error).message, 'error');
    } finally {
      setSaving(false);
    }
  };

  // Clear selected action items whenever filters/search/module change
  useEffect(() => {
    setSelectedActionIds([]);
  }, [actionStatusFilter, actionPriorityFilter, keyword, module]);

  const batchUpdateActions = async (status: 'confirmed' | 'completed') => {
    if (selectedActionIds.length === 0) return notify('请先勾选待办事项', 'info');
    const targetIds = [...selectedActionIds];
    try {
      if (status === 'confirmed') {
        await api.batchConfirmActionItems(targetIds, 'confirmed');
      } else {
        await Promise.all(targetIds.map((id) => api.updateActionItem(id, { status: 'completed' })));
      }
      setSelectedActionIds([]);
      await loadAll();
      notify(`已批量更新 ${targetIds.length} 条待办状态`, 'success');
    } catch (e) {
      notify((e as Error).message, 'error');
    }
  };

  const handleOpenDataDir = async () => {
    const res = await openDataDirectory();
    if (!res.ok) {
      notify(res.error || '打开数据目录失败', 'error');
    } else if (res.path) {
      notify(`已打开数据目录：${res.path}`, 'info');
    }
  };

  const handleBackupDb = async () => {
    setBackingUp(true);
    try {
      const res = await backupDatabase();
      if (res.cancelled) return;
      if (res.ok) {
        notify(res.path ? `数据库已备份至：${res.path}` : '数据库备份完成', 'success');
      } else {
        notify(res.error || '数据库备份失败', 'error');
      }
    } finally {
      setBackingUp(false);
    }
  };

  // --- Settings, Test Connection & Reset Demo ---
  const saveSettings = async () => {
    setSaving(true);
    try {
      const saved = savedSettings.current;
      if (!saved) {
        notify('设置尚未加载，请刷新后重试', 'error');
        return;
      }
      const changes = Object.fromEntries(
        Object.entries(settings).filter(([key, value]) => value !== saved[key as keyof SystemSettings])
      );
      const updated = await api.updateSettings(changes);
      savedSettings.current = updated;
      setSettings(updated);
      onHealthChanged?.();
      notify('系统配置已保存并立即生效', 'success');
    } catch (e) {
      notify(`保存失败：${(e as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTestConnection = async (target: 'llm' | 'embedding' | 'asr' = 'llm') => {
    setTestingTarget(target);
    try {
      const res = await api.testConnection({
        target,
        llm_base_url: settings.llm_base_url || undefined,
        llm_api_key: settings.llm_api_key,
        llm_model: settings.llm_model || undefined,
        embedding_base_url: settings.embedding_base_url || undefined,
        embedding_api_key: settings.embedding_api_key,
        embedding_model: settings.embedding_model || undefined,
        asr_mode: settings.asr_mode || undefined,
        asr_base_url: settings.asr_base_url || undefined,
        asr_api_key: settings.asr_api_key,
        asr_model: settings.asr_model || undefined,
      });
      setConnResult(res);
      notify(res.ok ? `连通性检测通过（${res.latency_ms}ms）` : `连通性异常：${res.message}`, res.ok ? 'success' : 'error');
    } catch (err) {
      notify(`测试连通性失败：${(err as Error).message}`, 'error');
    } finally {
      setTestingTarget(null);
    }
  };

  const handlePublishAndArchiveMinutes = async (doc: MinutesDocument) => {
    setArchivingMinutesId(doc.id);
    try {
      await api.updateAdminMinutes(doc.id, { status: 'published' });
      await api.archiveMinutesToKnowledge(doc.meeting_id);
      await loadAll();
      setPreviewMinutes((prev) => (prev && prev.id === doc.id ? { ...prev, status: 'published' } : prev));
      notify('已发布该纪要并同步归档至知识库', 'success');
    } catch (err) {
      notify(`发布归档失败：${(err as Error).message}`, 'error');
    } finally {
      setArchivingMinutesId(null);
    }
  };

  const handleResetDemo = async () => {
    const ok = await confirm({
      title: '恢复初始预置样例数据',
      message:
        '将永久删除现有会议、录音、纪要、待办、知识库和已保存的系统设置，并重新初始化系统预置样例数据。数据库备份不包含录音。确定继续吗？',
      confirmText: '清空当前数据并初始化',
      tone: 'danger',
    });
    if (!ok) return;
    setResettingDemo(true);
    try {
      await api.resetDemoData();
      await loadAll();
      onHealthChanged?.();
      notify('系统预置样例数据已重新初始化', 'success');
    } catch (err) {
      notify(`初始化样例数据失败：${(err as Error).message}`, 'error');
    } finally {
      setResettingDemo(false);
    }
  };

  const statCards = [
    { label: '组织机构', value: dashboard?.organizations ?? orgs.length, icon: Building2, color: 'text-indigo-600 bg-indigo-50' },
    { label: '会议室', value: dashboard?.rooms ?? rooms.length, icon: DoorOpen, color: 'text-sky-600 bg-sky-50' },
    { label: '参会人员', value: dashboard?.participants ?? participants.length, icon: Users, color: 'text-violet-600 bg-violet-50' },
    { label: '会议总数', value: dashboard?.meetings ?? meetings.length, icon: Calendar, color: 'text-blue-600 bg-blue-50' },
    { label: '会议纪要', value: dashboard?.minutes ?? minutesList.length, icon: FileText, color: 'text-emerald-600 bg-emerald-50' },
    { label: '待办事项', value: dashboard?.action_items ?? actionItems.length, icon: CheckSquare, color: 'text-amber-600 bg-amber-50' },
  ];

  const navModules: { id: AdminModule; label: string; icon: React.FC<{ className?: string }>; count?: number }[] = [
    { id: 'organizations', label: '组织管理', icon: Building2, count: orgs.length },
    { id: 'rooms', label: '会议室管理', icon: DoorOpen, count: rooms.length },
    { id: 'participants', label: '参会人管理', icon: Users, count: participants.length },
    { id: 'meetings', label: '会议管理', icon: Calendar, count: meetings.length },
    { id: 'minutes', label: '纪要管理', icon: FileText, count: minutesList.length },
    { id: 'action_items', label: '待办事项管理', icon: CheckSquare, count: actionItems.length },
    { id: 'agent_runs', label: 'Agent 运行审计', icon: Cpu, count: agentRuns.length || undefined },
    { id: 'settings', label: '系统设置', icon: Sliders },
  ];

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

  return (
    <div className="p-6 max-w-[1440px] w-full mx-auto space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-900">后台管理与数据洞察中心</h1>
          <p className="text-xs text-slate-500 mt-1">
            全局数据可视化分析、组织/会议室/参会人/纪要/待办治理，以及大模型连通性检测与演示库管理
          </p>
        </div>
        <button
          onClick={loadAll}
          disabled={loading}
          className="h-9 px-3.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 inline-flex items-center gap-1.5"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-indigo-600' : ''}`} />
          刷新数据
        </button>
      </div>

      {/* Dashboard KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
        {statCards.map((c) => {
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

      {/* Data Visualization Analytics Grid (Pure SVG + CSS) */}
      {analytics && (
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          {/* Card 1: Scene Distribution Donut Chart */}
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

          {/* Card 2: Action Items Status & Priority Breakdown */}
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
                      <span className="font-mono text-slate-500">{row.count} ({pct}%)</span>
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

          {/* Card 3: Room Utilization & Organization Activity */}
          <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-bold text-slate-800 flex items-center gap-1.5">
                <Activity className="w-4 h-4 text-violet-600" />
                会议室使用与组织活跃度排行
              </h2>
            </div>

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

      {/* Module Container */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        {/* Module Tabs */}
        <div className="px-4 pt-3 border-b border-slate-200 flex items-center gap-1 overflow-x-auto">
          {navModules.map((m) => {
            const Icon = m.icon;
            const active = module === m.id;
            return (
              <button
                key={m.id}
                onClick={() => {
                  setModule(m.id);
                  setKeyword('');
                }}
                className={`px-3.5 py-2.5 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition-colors whitespace-nowrap ${
                  active
                    ? 'border-indigo-600 text-indigo-700'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                {m.label}
                {m.count !== undefined && (
                  <span className="px-1.5 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[10px] font-mono">
                    {m.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* Sub-toolbar (for non-settings modules) */}
        {module !== 'settings' && (
          <div className="p-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={keyword}
                  onChange={(e) => setKeyword(e.target.value)}
                  placeholder="搜索关键词..."
                  className="h-8 pl-8 pr-3 w-56 rounded-lg border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                />
              </div>

              {module === 'meetings' && (
                <select
                  value={meetingStatusFilter}
                  onChange={(e) => setMeetingStatusFilter(e.target.value)}
                  className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
                >
                  <option value="all">全部状态</option>
                  <option value="scheduled">待开始</option>
                  <option value="in_progress">进行中</option>
                  <option value="completed">已完成</option>
                  <option value="archived">已归档</option>
                </select>
              )}

              {module === 'minutes' && (
                <select
                  value={minutesStatusFilter}
                  onChange={(e) => setMinutesStatusFilter(e.target.value)}
                  className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
                >
                  <option value="all">全部状态</option>
                  <option value="draft">草稿 (draft)</option>
                  <option value="reviewed">已审校 (reviewed)</option>
                  <option value="published">已发布 (published)</option>
                </select>
              )}

              {module === 'agent_runs' && (
                <>
                  <select
                    value={agentTaskFilter}
                    onChange={(e) => setAgentTaskFilter(e.target.value)}
                    className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
                  >
                    <option value="all">全部任务类型</option>
                    <option value="minutes_pipeline">纪要生成流水线</option>
                    <option value="voice_qa">语音/文本会议问答</option>
                    <option value="sql_agent">只读 SQL 数据分析</option>
                    <option value="translate">双语同传与润色</option>
                    <option value="email_draft">跟进邮件草稿</option>
                    <option value="organize_transcript">转写口语整理</option>
                    <option value="terminology_check">专业术语纠偏</option>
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
                </>
              )}

              {module === 'action_items' && (
                <>
                  <select
                    value={actionStatusFilter}
                    onChange={(e) => setActionStatusFilter(e.target.value)}
                    className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
                  >
                    <option value="all">全部状态</option>
                    <option value="pending_confirm">待确认</option>
                    <option value="confirmed">已确认</option>
                    <option value="in_progress">进行中</option>
                    <option value="completed">已完成</option>
                    <option value="cancelled">已取消</option>
                  </select>
                  <select
                    value={actionPriorityFilter}
                    onChange={(e) => setActionPriorityFilter(e.target.value)}
                    className="h-8 px-2.5 rounded-lg border border-slate-200 text-xs bg-slate-50"
                  >
                    <option value="all">全部优先级</option>
                    <option value="urgent">紧急</option>
                    <option value="high">高</option>
                    <option value="medium">中</option>
                    <option value="low">低</option>
                  </select>
                </>
              )}
            </div>

            <div className="flex items-center gap-2">
              {module === 'organizations' && (
                <button
                  onClick={() => openOrg()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增组织
                </button>
              )}
              {module === 'rooms' && (
                <button
                  onClick={() => openRoom()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增会议室
                </button>
              )}
              {module === 'participants' && (
                <button
                  onClick={() => openPart()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增参会人
                </button>
              )}
              {module === 'meetings' && (
                <button
                  onClick={() => openMeeting()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增会议
                </button>
              )}
              {module === 'action_items' && (
                <>
                  <button
                    onClick={() => batchUpdateActions('confirmed')}
                    disabled={selectedActionIds.length === 0}
                    className="h-8 px-3 rounded-lg bg-indigo-50 text-indigo-700 border border-indigo-200 text-xs font-medium inline-flex items-center gap-1 disabled:opacity-40"
                  >
                    <CheckCheck className="w-3.5 h-3.5" /> 批量确认 ({selectedActionIds.length})
                  </button>
                  <button
                    onClick={() => batchUpdateActions('completed')}
                    disabled={selectedActionIds.length === 0}
                    className="h-8 px-3 rounded-lg bg-emerald-50 text-emerald-700 border border-emerald-200 text-xs font-medium inline-flex items-center gap-1 disabled:opacity-40"
                  >
                    批量完成
                  </button>
                  <button
                    onClick={() => openAct()}
                    className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                  >
                    <Plus className="w-3.5 h-3.5" /> 新增待办
                  </button>
                </>
              )}
              {module === 'agent_runs' && (
                <button
                  onClick={() => void loadAgentRuns()}
                  disabled={agentRunsLoading}
                  className="h-8 px-3 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${agentRunsLoading ? 'animate-spin text-indigo-600' : ''}`} />
                  刷新审计日志
                </button>
              )}
            </div>
          </div>
        )}

        {/* Module Body */}
        {loading ? (
          <div className="py-16 flex items-center justify-center gap-2 text-slate-500 text-sm">
            <Loader2 className="w-4 h-4 animate-spin" /> 加载数据中...
          </div>
        ) : module === 'organizations' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 px-4">组织名称</th>
                  <th className="py-2.5 px-4">编码</th>
                  <th className="py-2.5 px-4">上级组织</th>
                  <th className="py-2.5 px-4">组织简介</th>
                  <th className="py-2.5 px-4">创建时间</th>
                  <th className="py-2.5 px-4 text-right w-24">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedOrgs.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      <Building2 className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的组织机构记录
                    </td>
                  </tr>
                ) : (
                  pagedOrgs.map((o) => (
                    <tr key={o.id} className="hover:bg-slate-50/70">
                      <td className="py-3 px-4 font-semibold text-slate-900">{o.name}</td>
                      <td className="py-3 px-4 font-mono text-indigo-700">{o.code}</td>
                      <td className="py-3 px-4 text-slate-600">
                        {o.parent_id ? orgMap.get(o.parent_id) || `#${o.parent_id}` : '顶级组织'}
                      </td>
                      <td className="py-3 px-4 text-slate-600">{o.description || '—'}</td>
                      <td className="py-3 px-4 text-slate-400">{formatDateTime(o.created_at)}</td>
                      <td className="py-3 px-4 text-right">
                        <button onClick={() => openOrg(o)} className="p-1.5 text-slate-400 hover:text-indigo-600">
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button onClick={() => void delOrg(o)} className="p-1.5 text-slate-400 hover:text-rose-600">
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'rooms' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 px-4">会议室</th>
                  <th className="py-2.5 px-4">位置</th>
                  <th className="py-2.5 px-4">所属组织</th>
                  <th className="py-2.5 px-4">容纳人数</th>
                  <th className="py-2.5 px-4">配备设备</th>
                  <th className="py-2.5 px-4">状态</th>
                  <th className="py-2.5 px-4 text-right w-24">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedRooms.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-400">
                      <DoorOpen className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的会议室记录
                    </td>
                  </tr>
                ) : (
                  pagedRooms.map((r) => {
                    const st = ROOM_STATUS_META[r.status] || ROOM_STATUS_META.available;
                    return (
                      <tr key={r.id} className="hover:bg-slate-50/70">
                        <td className="py-3 px-4 font-semibold text-slate-900">{r.name}</td>
                        <td className="py-3 px-4 text-slate-600">{r.location || '—'}</td>
                        <td className="py-3 px-4 text-slate-600">
                          {r.organization_name || (r.organization_id ? orgMap.get(r.organization_id) || `#${r.organization_id}` : '公共')}
                        </td>
                        <td className="py-3 px-4 font-mono">{r.capacity} 人</td>
                        <td className="py-3 px-4 text-slate-600 max-w-xs truncate">{r.equipment || '—'}</td>
                        <td className="py-3 px-4">
                          <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${st.badge}`}>
                            {st.label}
                          </span>
                        </td>
                        <td className="py-3 px-4 text-right">
                          <button onClick={() => openRoom(r)} className="p-1.5 text-slate-400 hover:text-indigo-600">
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button onClick={() => void delRoom(r)} className="p-1.5 text-slate-400 hover:text-rose-600">
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'participants' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 px-4">姓名</th>
                  <th className="py-2.5 px-4">邮箱</th>
                  <th className="py-2.5 px-4">组织 / 部门</th>
                  <th className="py-2.5 px-4">职位</th>
                  <th className="py-2.5 px-4">别名</th>
                  <th className="py-2.5 px-4">专长领域</th>
                  <th className="py-2.5 px-4 text-right w-24">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedParticipants.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-400">
                      <Users className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的参会人档案
                    </td>
                  </tr>
                ) : (
                  pagedParticipants.map((p) => (
                    <tr key={p.id} className="hover:bg-slate-50/70">
                      <td className="py-3 px-4 font-semibold text-slate-900">{p.name}</td>
                      <td className="py-3 px-4 font-mono text-slate-600">{p.email || '—'}</td>
                      <td className="py-3 px-4 text-slate-600">
                        {(p.organization_name || (p.organization_id ? orgMap.get(p.organization_id) : '')) || '—'}
                        {p.department ? ` · ${p.department}` : ''}
                      </td>
                      <td className="py-3 px-4 text-slate-700">{p.role_title || '—'}</td>
                      <td className="py-3 px-4 text-slate-500">{p.aliases || '—'}</td>
                      <td className="py-3 px-4 text-slate-600 max-w-xs truncate">{p.expertise || '—'}</td>
                      <td className="py-3 px-4 text-right">
                        <button onClick={() => openPart(p)} className="p-1.5 text-slate-400 hover:text-indigo-600">
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button onClick={() => void delPart(p)} className="p-1.5 text-slate-400 hover:text-rose-600">
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'meetings' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 px-4">会议标题</th>
                  <th className="py-2.5 px-4">场景</th>
                  <th className="py-2.5 px-4">语言方向</th>
                  <th className="py-2.5 px-4">状态切换</th>
                  <th className="py-2.5 px-4">开始时间</th>
                  <th className="py-2.5 px-4 text-right w-44">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedMeetings.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      <Calendar className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的会议记录
                    </td>
                  </tr>
                ) : (
                  pagedMeetings.map((m) => {
                    const scene = SCENE_META[m.scene_type] || SCENE_META.meeting;
                    const st = MEETING_STATUS_META[m.status] || MEETING_STATUS_META.scheduled;
                    const metaParts = [
                      m.organization_name || (m.organization_id ? orgMap.get(m.organization_id) : ''),
                      m.room_name || (m.room_id ? roomMap.get(m.room_id) : ''),
                      m.host_name || (m.host_id ? participantMap.get(m.host_id) : ''),
                      m.participants && m.participants.length > 0 ? `${m.participants.length} 人参会` : '',
                    ].filter(Boolean);
                    return (
                      <tr key={m.id} className="hover:bg-slate-50/70">
                        <td className="py-3 px-4">
                          <div className="font-semibold text-slate-900">{m.title}</div>
                          {metaParts.length > 0 && (
                            <div className="text-[11px] text-slate-400 mt-0.5 truncate max-w-md">
                              {metaParts.join(' · ')}
                            </div>
                          )}
                        </td>
                        <td className="py-3 px-4">
                          <span className={`px-2 py-0.5 rounded-full text-[11px] border ${scene.bg} ${scene.color} ${scene.border}`}>
                            {scene.label}
                          </span>
                        </td>
                        <td className="py-3 px-4 font-mono text-slate-600">
                          {m.language} → {m.target_language}
                        </td>
                        <td className="py-3 px-4">
                          <select
                            value={m.status}
                            onChange={async (e) => {
                              try {
                                const updated = await api.updateMeeting(m.id, { status: e.target.value });
                                onMeetingUpdated?.(updated);
                                await loadAll();
                                notify('会议状态已更新', 'success');
                              } catch (err) {
                                notify(`状态更新失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            className={`px-2 py-1 rounded-lg text-[11px] font-medium border ${st.badge}`}
                          >
                            <option value="scheduled">待开始</option>
                            <option value="in_progress">进行中</option>
                            <option value="completed">已完成</option>
                            <option value="archived">已归档</option>
                          </select>
                        </td>
                        <td className="py-3 px-4 text-slate-500">{formatDateTime(m.scheduled_start || m.created_at)}</td>
                        <td className="py-3 px-4 text-right whitespace-nowrap">
                          <button
                            onClick={() => onOpenMeeting(m.id, 'transcript')}
                            className="px-2 py-1 rounded-lg bg-indigo-50 text-indigo-700 hover:bg-indigo-100 text-[11px] font-medium inline-flex items-center gap-1 mr-1"
                          >
                            工作台 <ExternalLink className="w-3 h-3" />
                          </button>
                          <button
                            onClick={() => openMeeting(m)}
                            title="编辑会议"
                            aria-label={`编辑会议 ${m.title}`}
                            className="p-1.5 text-slate-400 hover:text-indigo-600 mr-0.5"
                          >
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button
                            onClick={async () => {
                              const ok = await confirm({
                                title: '删除会议',
                                message: `确定删除会议「${m.title}」及其全部转写、纪要和待办吗？`,
                                confirmText: '确认删除',
                                tone: 'danger',
                              });
                              if (!ok) return;
                              try {
                                await api.deleteMeeting(m.id);
                                onMeetingDeleted?.(m.id);
                                await loadAll();
                                notify('已删除会议', 'info');
                              } catch (err) {
                                notify(`删除失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            title="删除会议"
                            aria-label={`删除会议 ${m.title}`}
                            className="p-1.5 text-slate-400 hover:text-rose-600"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'minutes' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 px-4">纪要标题</th>
                  <th className="py-2.5 px-4">关联会议</th>
                  <th className="py-2.5 px-4">版本</th>
                  <th className="py-2.5 px-4">审核状态</th>
                  <th className="py-2.5 px-4">更新时间</th>
                  <th className="py-2.5 px-4 text-right w-48">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedMinutes.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      <FileText className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的会议纪要记录
                    </td>
                  </tr>
                ) : (
                  pagedMinutes.map((doc) => {
                    const st = MINUTES_STATUS_META[doc.status] || MINUTES_STATUS_META.draft;
                    return (
                      <tr key={doc.id} className="hover:bg-slate-50/70">
                        <td className="py-3 px-4">
                          <div className="font-semibold text-slate-900">{doc.title}</div>
                          <div className="text-[11px] text-slate-500 line-clamp-1 max-w-md">{doc.summary}</div>
                        </td>
                        <td className="py-3 px-4 text-slate-600">
                          {doc.meeting_title || meetingMap.get(doc.meeting_id) || `会议 #${doc.meeting_id}`}
                        </td>
                        <td className="py-3 px-4 font-mono text-indigo-700 font-semibold">v{doc.current_version}</td>
                        <td className="py-3 px-4">
                          <select
                            value={doc.status}
                            onChange={async (e) => {
                              try {
                                await api.updateAdminMinutes(doc.id, { status: e.target.value });
                                await loadAll();
                                notify('纪要审核状态已更新', 'success');
                              } catch (err) {
                                notify(`状态更新失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            className={`px-2 py-1 rounded-lg text-[11px] font-medium border ${st.badge}`}
                          >
                            <option value="draft">草稿 (draft)</option>
                            <option value="reviewed">已审校 (reviewed)</option>
                            <option value="published">已发布 (published)</option>
                          </select>
                        </td>
                        <td className="py-3 px-4 text-slate-400">{formatDateTime(doc.updated_at || doc.created_at)}</td>
                        <td className="py-3 px-4 text-right whitespace-nowrap">
                          <button
                            onClick={() => setPreviewMinutes(doc)}
                            className="px-2 py-1 rounded-lg bg-emerald-50 text-emerald-700 hover:bg-emerald-100 text-[11px] font-medium inline-flex items-center gap-1 mr-1"
                          >
                            <Eye className="w-3 h-3" /> 预览审校
                          </button>
                          <button
                            onClick={() => onOpenMeeting(doc.meeting_id, 'minutes')}
                            className="px-2 py-1 rounded-lg bg-indigo-50 text-indigo-700 hover:bg-indigo-100 text-[11px] font-medium inline-flex items-center gap-1 mr-1"
                          >
                            编辑 <ExternalLink className="w-3 h-3" />
                          </button>
                          <button
                            onClick={async () => {
                              const ok = await confirm({
                                title: '删除会议纪要',
                                message: `确定删除纪要「${doc.title}」及其全部历史版本吗？`,
                                confirmText: '确认删除',
                                tone: 'danger',
                              });
                              if (!ok) return;
                              try {
                                await api.deleteAdminMinutes(doc.id);
                                await loadAll();
                                notify('已删除纪要', 'info');
                              } catch (err) {
                                notify(`删除失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            className="p-1.5 text-slate-400 hover:text-rose-600"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'action_items' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                  <th className="py-2.5 pl-4 pr-2 w-10">
                    <input
                      type="checkbox"
                      checked={filteredActions.length > 0 && selectedActionIds.length === filteredActions.length}
                      onChange={() =>
                        setSelectedActionIds(
                          selectedActionIds.length === filteredActions.length
                            ? []
                            : filteredActions.map((a) => a.id)
                        )
                      }
                      className="rounded border-slate-300 text-indigo-600"
                    />
                  </th>
                  <th className="py-2.5 px-3">任务标题</th>
                  <th className="py-2.5 px-3">所属会议</th>
                  <th className="py-2.5 px-3">负责人</th>
                  <th className="py-2.5 px-3">截止时间</th>
                  <th className="py-2.5 px-3">优先级</th>
                  <th className="py-2.5 px-3">状态</th>
                  <th className="py-2.5 px-4 text-right w-24">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {pagedActions.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="py-12 text-center text-slate-400">
                      <CheckSquare className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                      暂无匹配的行动待办事项
                    </td>
                  </tr>
                ) : (
                  pagedActions.map((a) => {
                    const pMeta = PRIORITY_META[a.priority] || PRIORITY_META.medium;
                    const sMeta = ACTION_STATUS_META[a.status] || ACTION_STATUS_META.pending_confirm;
                    return (
                      <tr key={a.id} className="hover:bg-slate-50/70">
                        <td className="py-3 pl-4 pr-2">
                          <input
                            type="checkbox"
                            checked={selectedActionIds.includes(a.id)}
                            onChange={() =>
                              setSelectedActionIds((prev) =>
                                prev.includes(a.id) ? prev.filter((x) => x !== a.id) : [...prev, a.id]
                              )
                            }
                            className="rounded border-slate-300 text-indigo-600"
                          />
                        </td>
                        <td className="py-3 px-3">
                          <div className="font-medium text-slate-900">{a.title}</div>
                          {a.description && (
                            <div className="text-[11px] text-slate-400 line-clamp-1 mt-0.5 max-w-md">{a.description}</div>
                          )}
                        </td>
                        <td className="py-3 px-3 text-slate-500 max-w-[180px] truncate">
                          {a.meeting_title || meetingMap.get(a.meeting_id) || `会议 #${a.meeting_id}`}
                        </td>
                        <td className="py-3 px-3 text-slate-700">{a.assignee_name || '待认领'}</td>
                        <td className="py-3 px-3 font-mono text-slate-500">{a.due_date || '—'}</td>
                        <td className="py-3 px-3">
                          <span className={`px-2 py-0.5 rounded-full text-[11px] border ${pMeta.badge}`}>
                            {pMeta.label}
                          </span>
                        </td>
                        <td className="py-3 px-3">
                          <select
                            value={a.status}
                            onChange={async (e) => {
                              try {
                                await api.updateActionItem(a.id, { status: e.target.value });
                                await loadAll();
                                notify('待办状态已更新', 'success');
                              } catch (err) {
                                notify(`状态更新失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            className={`px-2 py-1 rounded-lg text-[11px] font-medium border ${sMeta.badge}`}
                          >
                            <option value="pending_confirm">待确认</option>
                            <option value="confirmed">已确认</option>
                            <option value="in_progress">进行中</option>
                            <option value="completed">已完成</option>
                            <option value="cancelled">已取消</option>
                          </select>
                        </td>
                        <td className="py-3 px-4 text-right">
                          <button onClick={() => openAct(a)} className="p-1.5 text-slate-400 hover:text-indigo-600">
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button
                            onClick={async () => {
                              const ok = await confirm({
                                title: '删除待办事项',
                                message: `确定删除待办「${a.title}」吗？`,
                                confirmText: '确认删除',
                                tone: 'danger',
                              });
                              if (!ok) return;
                              try {
                                await api.deleteActionItem(a.id);
                                await loadAll();
                                notify('已删除待办', 'info');
                              } catch (err) {
                                notify(`删除失败：${(err as Error).message}`, 'error');
                              }
                            }}
                            className="p-1.5 text-slate-400 hover:text-rose-600"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        ) : module === 'agent_runs' ? (
          <div className="overflow-x-auto">
            {agentRunsLoading ? (
              <div className="py-16 flex items-center justify-center gap-2 text-slate-500 text-sm">
                <Loader2 className="w-4 h-4 animate-spin" /> 正在加载 Agent 运行审计记录...
              </div>
            ) : (
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500">
                    <th className="py-2.5 px-4">执行时间</th>
                    <th className="py-2.5 px-4">任务类型</th>
                    <th className="py-2.5 px-4">关联会议</th>
                    <th className="py-2.5 px-4">执行状态</th>
                    <th className="py-2.5 px-4">工具调用轨迹与输出摘要</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {pagedAgentRuns.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="py-12 text-center text-slate-400">
                        <Cpu className="w-7 h-7 mx-auto mb-1.5 text-slate-300" />
                        暂无匹配的 Agent 运行审计日志
                      </td>
                    </tr>
                  ) : (
                    pagedAgentRuns.map((log) => {
                      const traces: ToolTrace[] =
                        Array.isArray(log.tool_traces) && log.tool_traces.length > 0
                          ? log.tool_traces
                          : parseToolTraces(log.tool_traces_json);
                      const isBlocked = log.status === 'blocked' || log.status === 'failed';
                      const mTitle =
                        log.meeting_title ||
                        (log.meeting_id ? meetingMap.get(log.meeting_id) || `会议 #${log.meeting_id}` : '全局查询');
                      return (
                        <tr key={log.id} className="hover:bg-slate-50/70 align-top">
                          <td className="py-3 px-4 text-slate-500 whitespace-nowrap font-mono text-[11px]">
                            {formatDateTime(log.created_at)}
                          </td>
                          <td className="py-3 px-4 whitespace-nowrap">
                            <span className="px-2 py-0.5 rounded-md bg-indigo-50 text-indigo-700 border border-indigo-200/80 text-[11px] font-medium">
                              {AGENT_TASK_LABELS[log.task_type] || log.task_type}
                            </span>
                          </td>
                          <td className="py-3 px-4">
                            {log.meeting_id ? (
                              <button
                                onClick={() => onOpenMeeting(log.meeting_id!, 'minutes')}
                                className="text-indigo-600 hover:underline inline-flex items-center gap-1 text-left"
                              >
                                <span className="max-w-[180px] truncate">{mTitle}</span>
                                <ExternalLink className="w-3 h-3 shrink-0" />
                              </button>
                            ) : (
                              <span className="text-slate-500">{mTitle}</span>
                            )}
                          </td>
                          <td className="py-3 px-4 whitespace-nowrap">
                            <span
                              className={`px-2 py-0.5 rounded-full text-[10px] font-semibold border ${
                                isBlocked
                                  ? 'bg-rose-50 text-rose-700 border-rose-200'
                                  : 'bg-emerald-50 text-emerald-700 border-emerald-200'
                              }`}
                            >
                              {isBlocked ? '已拦截/异常' : '已完成'} ({log.status})
                            </span>
                          </td>
                          <td className="py-3 px-4 space-y-1.5">
                            {log.output_summary && (
                              <div className="text-slate-700 leading-relaxed max-w-2xl">{log.output_summary}</div>
                            )}
                            {traces.length > 0 && (
                              <div className="flex flex-wrap gap-1">
                                {traces.map((tr, idx) => (
                                  <span
                                    key={`${log.id}-tr-${idx}`}
                                    title={tr.summary || tr.tool}
                                    className={`px-1.5 py-0.5 rounded font-mono text-[10px] border ${
                                      tr.status === 'blocked' || tr.status === 'error'
                                        ? 'bg-rose-50 text-rose-700 border-rose-200'
                                        : 'bg-slate-100 text-slate-600 border-slate-200'
                                    }`}
                                  >
                                    {tr.tool}
                                    {tr.duration_ms !== undefined ? ` · ${tr.duration_ms}ms` : ''}
                                  </span>
                                ))}
                              </div>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            )}
          </div>
        ) : (
          /* System Settings + Test Connection + Data Initialization */
          <div className="p-6 grid grid-cols-1 lg:grid-cols-12 gap-6 text-xs">
            <div className="lg:col-span-7 space-y-5">
              <div>
                <h3 className="text-sm font-bold text-slate-900">大模型、向量模型与语音转写引擎配置</h3>
                <p className="text-slate-500 mt-1">
                  对话模型（LLM）、向量检索模型（Embedding）与语音识别引擎（ASR）分别独立配置；未配置外部 API 时自动运行本地离线规则与 BM25+TF-IDF 混合检索引擎。
                </p>
              </div>

              <div className="space-y-3.5">
                <div>
                  <label className="block font-medium text-slate-700 mb-1">LLM Base URL</label>
                  <input
                    type="text"
                    value={settings.llm_base_url}
                    onChange={(e) => setSettings({ ...settings, llm_base_url: e.target.value })}
                    placeholder="https://api.openai.com/v1"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>

                <KeyInput label="LLM API Key" stored={settings.has_llm_api_key}
                  value={settings.llm_api_key}
                  onChange={(value) => setSettings({ ...settings, llm_api_key: value })} />

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                  <div>
                    <label className="block font-medium text-slate-700 mb-1">默认模型 (LLM Model)</label>
                    <input
                      type="text"
                      value={settings.llm_model}
                      onChange={(e) => setSettings({ ...settings, llm_model: e.target.value })}
                      placeholder="gpt-4o-mini / deepseek-chat / qwen-plus"
                      className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                    />
                  </div>
                  <div>
                    <label htmlFor="asr-mode" className="block font-medium text-slate-700 mb-1">语音识别模式</label>
                    <select
                      id="asr-mode"
                      value={settings.asr_mode}
                      onChange={(e) => {
                        const mode = e.target.value;
                        const original = savedSettings.current;
                        setSettings({ ...settings, asr_mode: mode,
                          asr_model: mode === original?.asr_mode ? original.asr_model
                            : mode === 'faster_whisper' ? '' : 'whisper-1',
                        });
                      }}
                      className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                    >
                      <option value="local">{settings.has_offline_model ? '内置离线 Whisper' : '本地录音与分段（无识别模型）'}</option>
                      <option value="faster_whisper">自定义本地 Whisper 模型</option>
                      <option value="openai_whisper">云端语音识别（兼容 OpenAI）</option>
                    </select>
                  </div>
                </div>
                {settings.asr_mode === 'openai_whisper' && (
                  <>
                    <label className="block font-medium text-slate-700">
                      语音识别服务地址
                      <input type="url" value={settings.asr_base_url ?? ''}
                        onChange={(e) => setSettings({ ...settings, asr_base_url: e.target.value })}
                        placeholder="https://api.openai.com/v1"
                        className="mt-1 w-full h-9 px-3 rounded-xl border border-slate-200 font-mono" />
                    </label>
                    <KeyInput label="ASR API Key" stored={settings.has_asr_api_key}
                      value={settings.asr_api_key}
                      onChange={(value) => setSettings({ ...settings, asr_api_key: value })} />
                    <p className="text-slate-500">留空时，仅在两个服务地址相同时沿用大模型密钥。可使用下方按钮分别检测 LLM / Embedding / ASR 连通性。</p>
                  </>
                )}
                {settings.asr_mode !== 'local' && (
                  <label className="block font-medium text-slate-700">
                    {settings.asr_mode === 'openai_whisper' ? '语音识别模型' : '已下载的模型目录或本地缓存名称'}
                    <input type="text" value={settings.asr_model ?? ''}
                      onChange={(e) => setSettings({ ...settings, asr_model: e.target.value })}
                      placeholder={settings.asr_mode === 'openai_whisper' ? 'whisper-1' : '留空使用内置模型或本地 tiny 缓存'}
                      className="mt-1 w-full h-9 px-3 rounded-xl border border-slate-200 font-mono" />
                  </label>
                )}

                {/* RAG Embedding Model Section */}
                <div className="pt-3 border-t border-slate-200/80 space-y-3">
                  <div>
                    <h4 className="text-xs font-bold text-slate-800">RAG 向量检索模型配置（可选）</h4>
                    <p className="text-[11px] text-slate-500 mt-0.5">
                      未配置时自动采用纯本地中英文混合分词 + BM25 + TF-IDF 余弦混合检索。
                    </p>
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Embedding Base URL</label>
                      <input
                        type="text"
                        value={settings.embedding_base_url ?? ''}
                        onChange={(e) => setSettings({ ...settings, embedding_base_url: e.target.value })}
                        placeholder="留空则沿用 LLM Base URL"
                        className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                      />
                    </div>
                    <div>
                      <label className="block font-medium text-slate-700 mb-1">Embedding 模型名称</label>
                      <input
                        type="text"
                        value={settings.embedding_model ?? ''}
                        onChange={(e) => setSettings({ ...settings, embedding_model: e.target.value })}
                        placeholder="text-embedding-3-small / bge-m3"
                        className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                      />
                    </div>
                  </div>
                  <KeyInput
                    label="Embedding API Key"
                    stored={settings.has_embedding_api_key}
                    value={settings.embedding_api_key}
                    onChange={(value) => setSettings({ ...settings, embedding_api_key: value })}
                  />
                </div>

                {/* Default Meeting Languages */}
                <div className="pt-3 border-t border-slate-200/80 space-y-2.5">
                  <h4 className="text-xs font-bold text-slate-800">新建会议默认语言偏好</h4>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                    <div>
                      <label htmlFor="default-source-lang" className="block font-medium text-slate-700 mb-1">
                        默认会议源语言
                      </label>
                      <select
                        id="default-source-lang"
                        value={settings.default_language || 'zh'}
                        onChange={(e) => setSettings({ ...settings, default_language: e.target.value })}
                        className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                      >
                        <option value="zh">中文 (ZH)</option>
                        <option value="en">English (EN)</option>
                        <option value="ja">日本語 (JA)</option>
                      </select>
                    </div>
                    <div>
                      <label htmlFor="default-target-lang" className="block font-medium text-slate-700 mb-1">
                        默认目标翻译语言
                      </label>
                      <select
                        id="default-target-lang"
                        value={settings.default_target_language || 'en'}
                        onChange={(e) => setSettings({ ...settings, default_target_language: e.target.value })}
                        className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                      >
                        <option value="en">English (EN)</option>
                        <option value="zh">中文 (ZH)</option>
                        <option value="ja">日本語 (JA)</option>
                      </select>
                    </div>
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-2">
                <button
                  onClick={saveSettings}
                  disabled={saving || !savedSettings.current}
                  className="h-9 px-5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                >
                  {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  保存系统设置
                </button>

                <button
                  onClick={() => void handleTestConnection('llm')}
                  disabled={testingTarget !== null}
                  className="h-9 px-3.5 rounded-xl border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
                >
                  {testingTarget === 'llm' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
                  测试 LLM 连通性
                </button>

                <button
                  onClick={() => void handleTestConnection('embedding')}
                  disabled={testingTarget !== null}
                  className="h-9 px-3.5 rounded-xl border border-sky-200 bg-sky-50 hover:bg-sky-100 text-sky-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
                >
                  {testingTarget === 'embedding' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
                  测试 Embedding 连通性
                </button>

                <button
                  onClick={() => void handleTestConnection('asr')}
                  disabled={testingTarget !== null}
                  className="h-9 px-3.5 rounded-xl border border-violet-200 bg-violet-50 hover:bg-violet-100 text-violet-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
                >
                  {testingTarget === 'asr' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
                  测试语音识别状态
                </button>
              </div>

              {/* Connection Test Result Banner */}
              {connResult && (
                <div
                  className={`rounded-xl border p-3.5 flex items-start gap-3 ${
                    connResult.ok
                      ? 'bg-emerald-50/70 border-emerald-200 text-emerald-900'
                      : 'bg-rose-50/70 border-rose-200 text-rose-900'
                  }`}
                >
                  {connResult.ok ? (
                    <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
                  ) : (
                    <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                  )}
                  <div className="space-y-1 flex-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-2 font-semibold">
                      <span>{connResult.ok ? '连通性检测通过' : '连通性检测失败'}</span>
                      <span className="px-2 py-0.5 rounded-full bg-white/80 font-mono text-[10px] border border-current/15">
                        {connResult.mode}
                      </span>
                      <span className="px-2 py-0.5 rounded-full bg-white/80 font-mono text-[10px]">
                        耗时 {connResult.latency_ms} ms
                      </span>
                    </div>
                    <div className="text-[11px] opacity-90">
                      引擎模型：<span className="font-mono">{connResult.model}</span>
                    </div>
                    <p className="text-[11px] leading-relaxed">{connResult.message}</p>
                  </div>
                </div>
              )}
            </div>

            {/* Right Column: Desktop Data Management + System Sample Data Initialization */}
            <div className="lg:col-span-5 space-y-4">
              {desktopInfo && (
                <div className="rounded-2xl border border-indigo-200/80 bg-indigo-50/40 p-5 space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-indigo-950 font-bold text-sm">
                      <HardDrive className="w-4 h-4 text-indigo-600" />
                      本地桌面数据管理
                    </div>
                    <span className="px-2 py-0.5 rounded-full bg-white border border-indigo-200 text-indigo-700 font-mono text-[10px]">
                      v{desktopInfo.version} · {formatBytes(desktopInfo.db_size_bytes)}
                    </span>
                  </div>
                  <div className="space-y-1 text-[11px] text-slate-600 bg-white/80 rounded-xl p-3 border border-indigo-100 font-mono break-all">
                    <div>数据目录：{desktopInfo.data_dir}</div>
                    <div>日志目录：{desktopInfo.logs_dir}</div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => void handleOpenDataDir()}
                      className="h-9 px-3.5 rounded-xl border border-indigo-200 bg-white hover:bg-indigo-50 text-indigo-700 font-medium inline-flex items-center gap-1.5 shadow-sm"
                    >
                      <FolderOpen className="w-3.5 h-3.5" />
                      打开数据目录
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleBackupDb()}
                      disabled={backingUp}
                      className="h-9 px-3.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                    >
                      {backingUp ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <HardDriveDownload className="w-3.5 h-3.5" />
                      )}
                      备份 SQLite 数据库
                    </button>
                  </div>
                </div>
              )}

              <div className="rounded-2xl border border-amber-200/90 bg-amber-50/40 p-5 space-y-3">
                <div className="flex items-center gap-2 text-amber-900 font-bold text-sm">
                  <RotateCcw className="w-4 h-4 text-amber-600" />
                  系统数据初始化与预置样例恢复
                </div>
                <p className="text-xs text-amber-900/80 leading-relaxed">
                  初始化将清空当前数据库中的会议、转写、知识库及已保存的配置，并恢复 6 场完整预置样例会议（含真实人声 WAV）。SQLite 备份仅含数据库文件，请另行妥善保存重要录音。
                </p>
                <button
                  onClick={handleResetDemo}
                  disabled={resettingDemo}
                  className="h-9 px-4 rounded-xl bg-amber-600 hover:bg-amber-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                >
                  {resettingDemo ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
                  恢复初始样例数据
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Lightweight Pagination Footer (only rendered when total > PAGE_SIZE) */}
        {module !== 'settings' && activeTotalCount > PAGE_SIZE && (
          <div className="px-4 py-3 border-t border-slate-100 bg-slate-50/50 flex items-center justify-between text-xs text-slate-600">
            <span>
              共 <span className="font-mono font-semibold text-slate-800">{activeTotalCount}</span> 条记录 · 第{' '}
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

      {/* Organization Modal */}
      <Modal
        open={orgModal.open}
        onClose={() => setOrgModal({ open: false, item: null })}
        title={orgModal.item ? '编辑组织' : '新增组织'}
        footer={
          <>
            <button onClick={() => setOrgModal({ open: false, item: null })} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">取消</button>
            <button onClick={saveOrg} disabled={saving} className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium">保存</button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="block font-medium text-slate-700 mb-1">组织名称 *</label>
            <input type="text" value={orgForm.name} onChange={(e) => setOrgForm({ ...orgForm, name: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">组织编码 *</label>
            <input type="text" value={orgForm.code} onChange={(e) => setOrgForm({ ...orgForm, code: e.target.value })} placeholder="例如：AI-LAB" className="w-full h-9 px-3 rounded-lg border border-slate-200 font-mono" />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">上级组织</label>
            <select
              value={orgForm.parent_id}
              onChange={(e) => setOrgForm({ ...orgForm, parent_id: e.target.value })}
              className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
            >
              <option value="">顶级组织（无上级）</option>
              {(() => {
                const excluded = getExcludedParentOrgIds(orgModal.item?.id);
                return orgs
                  .filter((o) => !excluded.has(o.id))
                  .map((o) => (
                    <option key={o.id} value={o.id}>
                      {o.name} ({o.code})
                    </option>
                  ));
              })()}
            </select>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">描述</label>
            <textarea rows={3} value={orgForm.description} onChange={(e) => setOrgForm({ ...orgForm, description: e.target.value })} className="w-full p-2.5 rounded-lg border border-slate-200" />
          </div>
        </div>
      </Modal>

      {/* Room Modal */}
      <Modal
        open={roomModal.open}
        onClose={() => setRoomModal({ open: false, item: null })}
        title={roomModal.item ? '编辑会议室' : '新增会议室'}
        footer={
          <>
            <button onClick={() => setRoomModal({ open: false, item: null })} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">取消</button>
            <button onClick={saveRoom} disabled={saving} className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium">保存</button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">会议室名称 *</label>
              <input type="text" value={roomForm.name} onChange={(e) => setRoomForm({ ...roomForm, name: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">位置</label>
              <input type="text" value={roomForm.location} onChange={(e) => setRoomForm({ ...roomForm, location: e.target.value })} placeholder="A座 8层 802" className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">容量（人）</label>
              <input type="number" value={roomForm.capacity} onChange={(e) => setRoomForm({ ...roomForm, capacity: Number(e.target.value) })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">状态</label>
              <select value={roomForm.status} onChange={(e) => setRoomForm({ ...roomForm, status: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
                <option value="available">可用</option>
                <option value="occupied">占用中</option>
                <option value="maintenance">维护中</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">所属组织</label>
              <select value={roomForm.organization_id} onChange={(e) => setRoomForm({ ...roomForm, organization_id: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
                <option value="">公共</option>
                {orgs.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
            </div>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">设备配置</label>
            <input type="text" value={roomForm.equipment} onChange={(e) => setRoomForm({ ...roomForm, equipment: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
          </div>
        </div>
      </Modal>

      {/* Participant Modal */}
      <Modal
        open={partModal.open}
        onClose={() => setPartModal({ open: false, item: null })}
        title={partModal.item ? '编辑参会人' : '新增参会人'}
        footer={
          <>
            <button onClick={() => setPartModal({ open: false, item: null })} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">取消</button>
            <button onClick={savePart} disabled={saving} className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium">保存</button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">姓名 *</label>
              <input type="text" value={partForm.name} onChange={(e) => setPartForm({ ...partForm, name: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">邮箱</label>
              <input type="email" value={partForm.email} onChange={(e) => setPartForm({ ...partForm, email: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">所属组织</label>
              <select value={partForm.organization_id} onChange={(e) => setPartForm({ ...partForm, organization_id: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
                <option value="">未分配</option>
                {orgs.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">部门</label>
              <input type="text" value={partForm.department} onChange={(e) => setPartForm({ ...partForm, department: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">职位</label>
              <input type="text" value={partForm.role_title} onChange={(e) => setPartForm({ ...partForm, role_title: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">中英文别名</label>
              <input type="text" value={partForm.aliases} onChange={(e) => setPartForm({ ...partForm, aliases: e.target.value })} placeholder="例如：Alex, 张工" className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">专长领域</label>
              <input type="text" value={partForm.expertise} onChange={(e) => setPartForm({ ...partForm, expertise: e.target.value })} placeholder="例如：大模型推理, RAG" className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
          </div>
        </div>
      </Modal>

      {/* Meeting Modal */}
      <Modal
        open={meetingModal.open}
        onClose={() => setMeetingModal({ open: false, item: null })}
        size="lg"
        title={meetingModal.item ? '编辑会议信息' : '新增会议'}
        subtitle="配置会议场景、状态、语言方向、组织、会议室、纪要模板、主持人与参会人员"
        footer={
          <>
            <button
              onClick={() => setMeetingModal({ open: false, item: null })}
              className="px-4 py-2 rounded-xl border border-slate-200 text-xs"
            >
              取消
            </button>
            <button
              onClick={saveMeeting}
              disabled={saving}
              className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              保存会议
            </button>
          </>
        }
      >
        <div className="space-y-3.5 text-xs">
          <div>
            <label htmlFor="admin-meeting-title" className="block font-medium text-slate-700 mb-1">
              会议标题 *
            </label>
            <input
              id="admin-meeting-title"
              type="text"
              value={meetingForm.title}
              onChange={(e) => setMeetingForm({ ...meetingForm, title: e.target.value })}
              placeholder="例如：Q4 产品与研发架构评审会"
              className="w-full h-9 px-3 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div>
              <label htmlFor="admin-meeting-scene" className="block font-medium text-slate-700 mb-1">
                适用场景
              </label>
              <select
                id="admin-meeting-scene"
                value={meetingForm.scene_type}
                onChange={(e) => setMeetingForm({ ...meetingForm, scene_type: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="meeting">项目会议</option>
                <option value="classroom">高校课堂</option>
                <option value="interview">客户访谈</option>
              </select>
            </div>
            <div>
              <label htmlFor="admin-meeting-status" className="block font-medium text-slate-700 mb-1">
                会议状态
              </label>
              <select
                id="admin-meeting-status"
                value={meetingForm.status}
                onChange={(e) => setMeetingForm({ ...meetingForm, status: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="scheduled">待开始</option>
                <option value="in_progress">进行中</option>
                <option value="completed">已完成</option>
                <option value="archived">已归档</option>
              </select>
            </div>
            <div>
              <label htmlFor="admin-meeting-lang" className="block font-medium text-slate-700 mb-1">
                源语言
              </label>
              <select
                id="admin-meeting-lang"
                value={meetingForm.language}
                onChange={(e) => setMeetingForm({ ...meetingForm, language: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="zh">中文 (ZH)</option>
                <option value="en">English (EN)</option>
                <option value="ja">日本語 (JA)</option>
              </select>
            </div>
            <div>
              <label htmlFor="admin-meeting-target-lang" className="block font-medium text-slate-700 mb-1">
                目标翻译语言
              </label>
              <select
                id="admin-meeting-target-lang"
                value={meetingForm.target_language}
                onChange={(e) => setMeetingForm({ ...meetingForm, target_language: e.target.value })}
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
              <label htmlFor="admin-meeting-org" className="block font-medium text-slate-700 mb-1">
                所属组织
              </label>
              <select
                id="admin-meeting-org"
                value={meetingForm.organization_id}
                onChange={(e) => setMeetingForm({ ...meetingForm, organization_id: e.target.value })}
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
              <label htmlFor="admin-meeting-room" className="block font-medium text-slate-700 mb-1">
                会议室
              </label>
              <select
                id="admin-meeting-room"
                value={meetingForm.room_id}
                onChange={(e) => setMeetingForm({ ...meetingForm, room_id: e.target.value })}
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
              <label htmlFor="admin-meeting-template" className="block font-medium text-slate-700 mb-1">
                会议纪要模板
              </label>
              <select
                id="admin-meeting-template"
                value={meetingForm.template_id}
                onChange={(e) => setMeetingForm({ ...meetingForm, template_id: e.target.value })}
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
              <label htmlFor="admin-meeting-host" className="block font-medium text-slate-700 mb-1">
                主持人
              </label>
              <select
                id="admin-meeting-host"
                value={meetingForm.host_id}
                onChange={(e) => setMeetingForm({ ...meetingForm, host_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">未指定</option>
                {participants.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                    {p.role_title ? ` (${p.role_title})` : ''}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="admin-meeting-start" className="block font-medium text-slate-700 mb-1">
                会议开始时间
              </label>
              <input
                id="admin-meeting-start"
                type="datetime-local"
                value={meetingForm.scheduled_start}
                onChange={(e) => setMeetingForm({ ...meetingForm, scheduled_start: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              />
            </div>
          </div>

          <div>
            <div className="font-medium text-slate-700 mb-1.5">
              参会人员多选（已选 {meetingForm.participant_ids.length} 人）
            </div>
            {participants.length === 0 ? (
              <div className="p-3 rounded-xl bg-slate-50 border border-slate-200 text-slate-400">
                暂无可选参会人，可先在「参会人管理」中新增
              </div>
            ) : (
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 max-h-40 overflow-y-auto p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                {participants.map((p) => {
                  const checked = meetingForm.participant_ids.includes(p.id);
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
                        onChange={() => toggleMeetingParticipant(p.id)}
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
            )}
          </div>
        </div>
      </Modal>

      {/* Action Item Modal */}
      <Modal
        open={actModal.open}
        onClose={() => setActModal({ open: false, item: null })}
        title={actModal.item ? '编辑待办事项' : '新增待办事项'}
        footer={
          <>
            <button onClick={() => setActModal({ open: false, item: null })} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">取消</button>
            <button onClick={saveAct} disabled={saving} className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium">保存</button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="block font-medium text-slate-700 mb-1">所属会议 *</label>
            <select value={actForm.meeting_id} onChange={(e) => setActForm({ ...actForm, meeting_id: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
              {meetings.map((m) => <option key={m.id} value={m.id}>{m.title}</option>)}
            </select>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">任务标题 *</label>
            <input type="text" value={actForm.title} onChange={(e) => setActForm({ ...actForm, title: e.target.value })} className="w-full h-9 px-3 rounded-lg border border-slate-200" />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">任务详情与验收说明</label>
            <textarea
              rows={3}
              value={actForm.description}
              onChange={(e) => setActForm({ ...actForm, description: e.target.value })}
              placeholder="补充任务目标、交付物或验收标准..."
              className="w-full p-2.5 rounded-lg border border-slate-200"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">负责人</label>
              <input
                type="text"
                list="admin-assignee-options"
                value={actForm.assignee_name}
                onChange={(e) => setActForm({ ...actForm, assignee_name: e.target.value })}
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
              <datalist id="admin-assignee-options">
                {participants.map((p) => (
                  <option key={p.id} value={p.name} />
                ))}
              </datalist>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">截止时间</label>
              <input type="text" value={actForm.due_date} onChange={(e) => setActForm({ ...actForm, due_date: e.target.value })} placeholder="2026-12-05" className="w-full h-9 px-3 rounded-lg border border-slate-200" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">优先级</label>
              <select value={actForm.priority} onChange={(e) => setActForm({ ...actForm, priority: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
                <option value="low">低</option>
                <option value="medium">中</option>
                <option value="high">高</option>
                <option value="urgent">紧急</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">状态</label>
              <select value={actForm.status} onChange={(e) => setActForm({ ...actForm, status: e.target.value })} className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white">
                <option value="pending_confirm">待确认</option>
                <option value="confirmed">已确认</option>
                <option value="in_progress">进行中</option>
                <option value="completed">已完成</option>
                <option value="cancelled">已取消</option>
              </select>
            </div>
          </div>
        </div>
      </Modal>

      {/* Minutes Review & Preview Modal */}
      <Modal
        open={Boolean(previewMinutes)}
        onClose={() => setPreviewMinutes(null)}
        size="xl"
        title={previewMinutes ? `纪要审校预览 — ${previewMinutes.title}` : '纪要审校预览'}
        subtitle={
          previewMinutes
            ? `关联会议：${previewMinutes.meeting_title || meetingMap.get(previewMinutes.meeting_id) || `会议 #${previewMinutes.meeting_id}`} · 版本 v${previewMinutes.current_version}`
            : undefined
        }
        footer={
          previewMinutes ? (
            <div className="flex flex-wrap items-center justify-between gap-2 w-full">
              <button
                onClick={() => setPreviewMinutes(null)}
                className="px-4 py-2 rounded-xl border border-slate-200 text-xs text-slate-600"
              >
                关闭
              </button>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  onClick={async () => {
                    try {
                      await api.updateAdminMinutes(previewMinutes.id, { status: 'reviewed' });
                      await loadAll();
                      setPreviewMinutes({ ...previewMinutes, status: 'reviewed' });
                      notify('已标记为已审校', 'success');
                    } catch (err) {
                      notify(`更新失败：${(err as Error).message}`, 'error');
                    }
                  }}
                  className="px-3.5 py-2 rounded-xl border border-sky-200 bg-sky-50 hover:bg-sky-100 text-sky-700 text-xs font-medium"
                >
                  标记为已审校
                </button>
                <button
                  onClick={() => void handlePublishAndArchiveMinutes(previewMinutes)}
                  disabled={archivingMinutesId === previewMinutes.id}
                  className="px-3.5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                >
                  {archivingMinutesId === previewMinutes.id ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Archive className="w-3.5 h-3.5" />
                  )}
                  发布并归档至知识库
                </button>
                <button
                  onClick={() => {
                    const mid = previewMinutes.meeting_id;
                    setPreviewMinutes(null);
                    onOpenMeeting(mid, 'minutes');
                  }}
                  className="px-3.5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  前往工作台深度编辑 <ExternalLink className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ) : undefined
        }
      >
        {previewMinutes && (
          <div className="space-y-4 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-mono font-semibold">
                v{previewMinutes.current_version}
              </span>
              <span
                className={`px-2 py-0.5 rounded-full border font-medium ${
                  (MINUTES_STATUS_META[previewMinutes.status] || MINUTES_STATUS_META.draft).badge
                }`}
              >
                {(MINUTES_STATUS_META[previewMinutes.status] || MINUTES_STATUS_META.draft).label}
              </span>
              <span className="text-slate-400">
                最后更新：{formatDateTime(previewMinutes.updated_at || previewMinutes.created_at)}
              </span>
            </div>

            {previewMinutes.summary && (
              <div className="rounded-xl bg-indigo-50/50 border border-indigo-100 p-3.5 space-y-1">
                <div className="text-[11px] font-bold text-indigo-800">执行摘要</div>
                <p className="text-slate-700 leading-relaxed">{previewMinutes.summary}</p>
              </div>
            )}

            <div className="rounded-xl border border-slate-200 bg-white p-4 max-h-[55vh] overflow-y-auto">
              <MarkdownRenderer content={previewMinutes.markdown_content || previewMinutes.summary || '暂无正文内容'} />
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
};

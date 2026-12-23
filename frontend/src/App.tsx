import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Calendar, Plus, Settings, Sparkles } from 'lucide-react';
import { api } from './api/client';
import { Layout, type NavSection } from './components/Layout';
import { ToastProvider, useToast } from './components/Toast';
import { ConfirmProvider, useConfirm } from './components/ConfirmDialog';
import { CommandPalette } from './components/CommandPalette';
import { ErrorBoundary } from './components/ErrorBoundary';
import { MeetingsPage } from './pages/MeetingsPage';
import { AUDIO_BUSY_MESSAGE, WorkbenchPage, type WorkbenchTab } from './pages/WorkbenchPage';
import { AgentPage } from './pages/AgentPage';
import { KnowledgePage } from './pages/KnowledgePage';
import { InsightsPage } from './pages/InsightsPage';
import { AdminPage, type AdminModule } from './pages/AdminPage';
import { SettingsPage } from './pages/SettingsPage';
import type { HealthInfo, Meeting } from './types';

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  return target.isContentEditable;
}

function AppShell() {
  const { notify } = useToast();
  const confirm = useConfirm();

  const [activeNav, setActiveNav] = useState<NavSection>('meetings');
  const [activeMeeting, setActiveMeeting] = useState<Pick<Meeting, 'id' | 'title'> | null>(null);
  const activeMeetingId = activeMeeting?.id ?? null;
  const [workbenchTab, setWorkbenchTab] = useState<WorkbenchTab>('transcript');
  const [autoRunMeetingId, setAutoRunMeetingId] = useState<number | null>(null);
  const [agentMeetingId, setAgentMeetingId] = useState<number | null>(null);
  const [adminModule, setAdminModule] = useState<AdminModule>('organizations');
  const [createMeetingSignal, setCreateMeetingSignal] = useState(0);
  const [hasUnsavedMinutes, setHasUnsavedMinutes] = useState(false);
  const [audioBusy, setAudioBusy] = useState(false);

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthOk, setHealthOk] = useState(true);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [recentMeetings, setRecentMeetings] = useState<Meeting[]>([]);

  const retryTimerRef = useRef<number | null>(null);
  const retryAttemptRef = useRef(0);

  const checkHealth = useCallback((scheduleRetry = true) => {
    if (retryTimerRef.current !== null) {
      window.clearTimeout(retryTimerRef.current);
      retryTimerRef.current = null;
    }

    api
      .health()
      .then((info) => {
        retryAttemptRef.current = 0;
        setHealth(info);
        setHealthOk(true);
      })
      .catch(() => {
        setHealthOk(false);
        if (scheduleRetry) {
          const attempt = retryAttemptRef.current;
          const delay = Math.min(8000, 600 * Math.pow(2, attempt));
          retryAttemptRef.current = Math.min(attempt + 1, 5);
          retryTimerRef.current = window.setTimeout(() => {
            checkHealth(true);
          }, delay);
        }
      });
  }, []);

  useEffect(() => {
    checkHealth(true);
    const onFocus = () => {
      if (!healthOk) checkHealth(true);
    };
    window.addEventListener('focus', onFocus);
    return () => {
      window.removeEventListener('focus', onFocus);
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current);
      }
    };
  }, [checkHealth, healthOk]);

  // Prevent accidental full-window file drop from navigating WebView away from the app
  useEffect(() => {
    const preventFileNavigation = (e: DragEvent) => {
      if (e.dataTransfer?.types?.includes('Files')) {
        e.preventDefault();
      }
    };
    window.addEventListener('dragover', preventFileNavigation);
    window.addEventListener('drop', preventFileNavigation);
    return () => {
      window.removeEventListener('dragover', preventFileNavigation);
      window.removeEventListener('drop', preventFileNavigation);
    };
  }, []);

  useLayoutEffect(() => {
    if (activeNav !== 'workbench' || (!audioBusy && !hasUnsavedMinutes)) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener('beforeunload', warnBeforeUnload);
    return () => window.removeEventListener('beforeunload', warnBeforeUnload);
  }, [activeNav, audioBusy, hasUnsavedMinutes]);

  const canLeaveWorkbench = useCallback(async (): Promise<boolean> => {
    if (activeNav !== 'workbench') return true;
    if (audioBusy) {
      notify(AUDIO_BUSY_MESSAGE, 'info');
      return false;
    }
    if (!hasUnsavedMinutes) return true;
    const ok = await confirm({
      title: '放弃未保存的纪要修改？',
      message: '当前会议纪要存在尚未保存的编辑内容，离开当前页面将会丢失这些修改。确定要离开吗？',
      confirmText: '放弃并离开',
      cancelText: '留在本页',
      tone: 'warning',
    });
    if (ok) setHasUnsavedMinutes(false);
    return ok;
  }, [activeNav, audioBusy, hasUnsavedMinutes, notify, confirm]);

  const navigateTo = useCallback(
    async (nav: NavSection) => {
      if (nav === activeNav) return;
      const canLeave = await canLeaveWorkbench();
      if (!canLeave) return;
      setActiveNav(nav);
    },
    [activeNav, canLeaveWorkbench]
  );

  const handleOpenMeeting = useCallback(
    async (meetingId: number, tab: WorkbenchTab = 'transcript') => {
      if (activeMeetingId !== meetingId || workbenchTab !== tab) {
        const canLeave = await canLeaveWorkbench();
        if (!canLeave) return;
      }
      if (activeMeetingId !== meetingId) setActiveMeeting({ id: meetingId, title: '' });
      setWorkbenchTab(tab);
      setActiveNav('workbench');
    },
    [activeMeetingId, workbenchTab, canLeaveWorkbench]
  );

  const handleMeetingLoaded = useCallback((meeting: Meeting) => {
    setActiveMeeting((current) =>
      current?.id === meeting.id ? { id: meeting.id, title: meeting.title } : current
    );
  }, []);

  const handleMeetingDeleted = useCallback(
    (deletedId: number) => {
      if (activeMeetingId === deletedId) {
        setActiveMeeting(null);
        setHasUnsavedMinutes(false);
        if (activeNav === 'workbench') {
          setActiveNav('meetings');
        }
      }
      checkHealth(false);
    },
    [activeMeetingId, activeNav, checkHealth]
  );

  const handleOpenSettings = useCallback(async () => {
    const canLeave = await canLeaveWorkbench();
    if (!canLeave) return;
    setActiveNav('settings');
  }, [canLeaveWorkbench]);

  const handleOpenAgent = useCallback(
    async (meetingId?: number | null) => {
      const canLeave = await canLeaveWorkbench();
      if (!canLeave) return;
      if (meetingId !== undefined) {
        setAgentMeetingId(meetingId);
      }
      setActiveNav('agent');
    },
    [canLeaveWorkbench]
  );

  const handleNewMeeting = useCallback(async () => {
    const canLeave = await canLeaveWorkbench();
    if (!canLeave) return;
    setActiveNav('meetings');
    setCreateMeetingSignal((n) => n + 1);
  }, [canLeaveWorkbench]);

  useEffect(() => {
    if (activeNav !== 'workbench' || activeMeetingId !== null) return;
    let cancelled = false;
    api
      .listMeetings()
      .then((list) => {
        if (!cancelled) setRecentMeetings(list.slice(0, 5));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeNav, activeMeetingId]);

  // Global desktop shortcuts: Ctrl+K (palette), Ctrl+N (new meeting), Ctrl+, (settings), Ctrl+1..6 (nav)
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const key = e.key.toLowerCase();

      if (key === 'k') {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
        return;
      }

      if (isEditableElement(e.target)) return;

      if (key === 'n') {
        e.preventDefault();
        void handleNewMeeting();
      } else if (key === ',') {
        e.preventDefault();
        void navigateTo('settings');
      } else if (key === '1') {
        e.preventDefault();
        void navigateTo('meetings');
      } else if (key === '2') {
        e.preventDefault();
        void navigateTo('workbench');
      } else if (key === '3') {
        e.preventDefault();
        void navigateTo('agent');
      } else if (key === '4') {
        e.preventDefault();
        void navigateTo('knowledge');
      } else if (key === '5') {
        e.preventDefault();
        void navigateTo('insights');
      } else if (key === '6') {
        e.preventDefault();
        void navigateTo('admin');
      } else if (key === '7') {
        e.preventDefault();
        void navigateTo('settings');
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleNewMeeting, navigateTo]);

  return (
    <Layout
      activeNav={activeNav}
      onNavigate={(nav) => void navigateTo(nav)}
      onOpenSettings={() => void handleOpenSettings()}
      onOpenCommandPalette={() => setPaletteOpen(true)}
      onRetryHealth={() => checkHealth(true)}
      activeMeetingTitle={activeMeeting?.title}
      hasActiveMeeting={activeMeetingId !== null}
      health={health}
      healthOk={healthOk}
    >
      {activeNav === 'meetings' && (
        <MeetingsPage
          onSelectMeeting={(id) => void handleOpenMeeting(id, 'transcript')}
          onAutoRunMeeting={(id) => {
            setAutoRunMeetingId(id);
            void handleOpenMeeting(id, 'transcript');
          }}
          onOpenSettings={() => void handleOpenSettings()}
          onMeetingDeleted={handleMeetingDeleted}
          createSignal={createMeetingSignal}
        />
      )}

      {activeNav === 'workbench' && activeMeetingId !== null && (
        <WorkbenchPage
          meetingId={activeMeetingId}
          initialTab={workbenchTab}
          autoRunPipeline={autoRunMeetingId === activeMeetingId}
          onAutoRunConsumed={() => setAutoRunMeetingId(null)}
          onTabChange={setWorkbenchTab}
          onBusyChange={setAudioBusy}
          onBack={() => void navigateTo('meetings')}
          onMeetingLoaded={handleMeetingLoaded}
          onUnsavedMinutesChange={setHasUnsavedMinutes}
          onOpenAgent={(mid) => void handleOpenAgent(mid)}
        />
      )}

      {activeNav === 'workbench' && activeMeetingId === null && (
        <div className="flex-1 flex items-center justify-center p-6">
          <div className="w-full max-w-xl bg-white rounded-2xl border border-slate-200/90 shadow-soft p-8 text-center space-y-5">
            <div className="w-12 h-12 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center mx-auto">
              <Sparkles className="w-6 h-6" />
            </div>
            <div className="space-y-1.5">
              <h2 className="text-lg font-bold text-slate-900">选择或新建一场会议开始全流程</h2>
              <p className="text-xs text-slate-500 leading-relaxed">
                会议工作台用于单场会议的 5 步端到端执行：
                <span className="font-medium text-slate-700">
                  ① 录音/导入转写 → ② AI 生成与校对纪要 → ③ 双语对照 → ④ 核对确认待办 → ⑤ 起草邮件并归档入库
                </span>
              </p>
            </div>
            <div className="flex flex-wrap items-center justify-center gap-2.5 pt-1">
              <button
                type="button"
                onClick={() => void navigateTo('meetings')}
                className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm"
              >
                <Calendar className="w-3.5 h-3.5" />
                前往会议中心选会
              </button>
              <button
                type="button"
                onClick={() => void handleNewMeeting()}
                className="h-9 px-4 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5"
              >
                <Plus className="w-3.5 h-3.5" />
                新建会议
              </button>
              <button
                type="button"
                onClick={() => void handleOpenSettings()}
                className="h-9 px-4 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5"
              >
                <Settings className="w-3.5 h-3.5" />
                调整模型设置
              </button>
            </div>
            {recentMeetings.length > 0 && (
              <div className="pt-3 border-t border-slate-100 text-left space-y-2">
                <div className="text-[11px] font-semibold text-slate-500">最近会议快捷进入</div>
                <div className="space-y-1.5">
                  {recentMeetings.map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => void handleOpenMeeting(m.id, 'transcript')}
                      className="w-full px-3 py-2 rounded-xl border border-slate-200/90 hover:border-indigo-300 hover:bg-indigo-50/40 text-left flex items-center justify-between gap-2 transition-colors"
                    >
                      <span className="text-xs font-medium text-slate-800 truncate">
                        #{m.id} {m.title}
                      </span>
                      <span className="text-[10px] text-slate-400 shrink-0">
                        {m.has_minutes ? '已有纪要' : '待生成纪要'}
                      </span>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {activeNav === 'agent' && (
        <AgentPage
          initialMeetingId={agentMeetingId}
          activeWorkbenchMeeting={activeMeeting}
          health={health}
          onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)}
          onOpenSettings={() => void handleOpenSettings()}
        />
      )}

      {activeNav === 'knowledge' && (
        <KnowledgePage onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)} />
      )}

      {activeNav === 'insights' && <InsightsPage />}

      {activeNav === 'admin' && (
        <AdminPage
          initialModule={adminModule}
          onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)}
          onMeetingUpdated={handleMeetingLoaded}
          onMeetingDeleted={handleMeetingDeleted}
          onHealthChanged={() => checkHealth(false)}
        />
      )}

      {activeNav === 'settings' && (
        <SettingsPage onHealthChanged={() => checkHealth(false)} />
      )}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)}
        onNavigate={(nav) => {
          if (nav === 'admin') setAdminModule('organizations');
          void navigateTo(nav);
        }}
      />
    </Layout>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <ToastProvider>
        <ConfirmProvider>
          <AppShell />
        </ConfirmProvider>
      </ToastProvider>
    </ErrorBoundary>
  );
}

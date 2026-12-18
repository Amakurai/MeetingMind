import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api } from './api/client';
import { Layout, type NavSection } from './components/Layout';
import { ToastProvider, useToast } from './components/Toast';
import { ConfirmProvider, useConfirm } from './components/ConfirmDialog';
import { CommandPalette } from './components/CommandPalette';
import { ErrorBoundary } from './components/ErrorBoundary';
import { MeetingsPage } from './pages/MeetingsPage';
import { WorkbenchPage, type WorkbenchTab } from './pages/WorkbenchPage';
import { KnowledgePage } from './pages/KnowledgePage';
import { AdminPage, type AdminModule } from './pages/AdminPage';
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
  const [activeMeetingId, setActiveMeetingId] = useState<number | null>(null);
  const [activeMeetingTitle, setActiveMeetingTitle] = useState<string>('');
  const [workbenchTab, setWorkbenchTab] = useState<WorkbenchTab>('transcript');
  const [adminModule, setAdminModule] = useState<AdminModule>('organizations');
  const [createMeetingSignal, setCreateMeetingSignal] = useState(0);
  const [hasUnsavedMinutes, setHasUnsavedMinutes] = useState(false);

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthOk, setHealthOk] = useState(true);
  const [paletteOpen, setPaletteOpen] = useState(false);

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

  const confirmLeaveDirtyMinutes = useCallback(async (): Promise<boolean> => {
    if (!hasUnsavedMinutes || activeNav !== 'workbench') return true;
    const ok = await confirm({
      title: '放弃未保存的纪要修改？',
      message: '当前会议纪要存在尚未保存的编辑内容，离开当前页面将会丢失这些修改。确定要离开吗？',
      confirmText: '放弃并离开',
      cancelText: '留在本页',
      tone: 'warning',
    });
    if (ok) setHasUnsavedMinutes(false);
    return ok;
  }, [hasUnsavedMinutes, activeNav, confirm]);

  const navigateTo = useCallback(
    async (nav: NavSection) => {
      if (nav === activeNav) return;
      const canLeave = await confirmLeaveDirtyMinutes();
      if (!canLeave) return;
      if (nav === 'workbench' && !activeMeetingId) {
        setActiveNav('meetings');
      } else {
        setActiveNav(nav);
      }
    },
    [activeNav, activeMeetingId, confirmLeaveDirtyMinutes]
  );

  const handleOpenMeeting = useCallback(
    async (meetingId: number, tab: WorkbenchTab = 'transcript') => {
      if (activeMeetingId !== meetingId) {
        const canLeave = await confirmLeaveDirtyMinutes();
        if (!canLeave) return;
      }
      setActiveMeetingId(meetingId);
      setWorkbenchTab(tab);
      setActiveNav('workbench');
    },
    [activeMeetingId, confirmLeaveDirtyMinutes]
  );

  const handleMeetingLoaded = useCallback((meeting: Meeting) => {
    setActiveMeetingTitle(meeting.title);
  }, []);

  const handleMeetingDeleted = useCallback(
    (deletedId: number) => {
      if (activeMeetingId === deletedId) {
        setActiveMeetingId(null);
        setActiveMeetingTitle('');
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
    const canLeave = await confirmLeaveDirtyMinutes();
    if (!canLeave) return;
    setAdminModule('settings');
    setActiveNav('admin');
  }, [confirmLeaveDirtyMinutes]);

  // Global desktop shortcuts: Ctrl+K (palette), Ctrl+N (new meeting), Ctrl+1..4 (nav)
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
        void (async () => {
          const canLeave = await confirmLeaveDirtyMinutes();
          if (!canLeave) return;
          setActiveNav('meetings');
          setCreateMeetingSignal((n) => n + 1);
        })();
      } else if (key === '1') {
        e.preventDefault();
        void navigateTo('meetings');
      } else if (key === '2') {
        e.preventDefault();
        if (activeMeetingId) {
          void navigateTo('workbench');
        } else {
          notify('请先从会议列表中选择一场会议', 'info');
        }
      } else if (key === '3') {
        e.preventDefault();
        void navigateTo('knowledge');
      } else if (key === '4') {
        e.preventDefault();
        void navigateTo('admin');
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [activeMeetingId, confirmLeaveDirtyMinutes, navigateTo, notify]);

  return (
    <Layout
      activeNav={activeNav}
      onNavigate={(nav) => void navigateTo(nav)}
      onOpenSettings={() => void handleOpenSettings()}
      onOpenCommandPalette={() => setPaletteOpen(true)}
      onRetryHealth={() => checkHealth(true)}
      activeMeetingTitle={activeMeetingTitle}
      hasActiveMeeting={activeMeetingId !== null}
      health={health}
      healthOk={healthOk}
    >
      {activeNav === 'meetings' && (
        <MeetingsPage
          onSelectMeeting={(id) => void handleOpenMeeting(id, 'transcript')}
          onMeetingDeleted={handleMeetingDeleted}
          createSignal={createMeetingSignal}
        />
      )}
      {activeNav === 'workbench' && activeMeetingId !== null && (
        <WorkbenchPage
          meetingId={activeMeetingId}
          initialTab={workbenchTab}
          onBack={() => void navigateTo('meetings')}
          onMeetingLoaded={handleMeetingLoaded}
          onUnsavedMinutesChange={setHasUnsavedMinutes}
        />
      )}
      {activeNav === 'knowledge' && (
        <KnowledgePage onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)} />
      )}
      {activeNav === 'admin' && (
        <AdminPage
          initialModule={adminModule}
          onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)}
          onMeetingDeleted={handleMeetingDeleted}
          onHealthChanged={() => checkHealth(false)}
        />
      )}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        onOpenMeeting={(id, tab) => void handleOpenMeeting(id, tab)}
        onNavigate={(nav) => void navigateTo(nav)}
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

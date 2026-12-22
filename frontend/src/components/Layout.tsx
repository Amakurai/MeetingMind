import React, { useEffect, useState } from 'react';
import {
  Sparkles,
  Calendar,
  BookOpen,
  Settings,
  ChevronRight,
  Radio,
  Layers,
  Search,
  Cpu,
  PanelLeftClose,
  PanelLeftOpen,
  FolderOpen,
  HardDriveDownload,
  RefreshCw,
  Database,
  Loader2,
} from 'lucide-react';
import type { HealthInfo } from '../types';
import {
  backupDatabase,
  formatBytes,
  hasDesktopBridge,
  isDesktopEnvironment,
  openDataDirectory,
} from '../utils/desktop';
import { useToast } from './Toast';

export type NavSection = 'meetings' | 'workbench' | 'knowledge' | 'admin';

interface LayoutProps {
  activeNav: NavSection;
  onNavigate: (nav: NavSection) => void;
  onOpenSettings: () => void;
  onOpenCommandPalette: () => void;
  onRetryHealth?: () => void;
  activeMeetingTitle?: string;
  hasActiveMeeting?: boolean;
  health?: HealthInfo | null;
  healthOk?: boolean;
  children: React.ReactNode;
}

const SIDEBAR_STORAGE_KEY = 'meetingmind.sidebar.collapsed';

function loadInitialCollapsed(): boolean {
  try {
    const saved = window.localStorage.getItem(SIDEBAR_STORAGE_KEY);
    if (saved === '1') return true;
    if (saved === '0') return false;
  } catch {
    // ignore storage restrictions
  }
  return typeof window !== 'undefined' ? window.innerWidth < 1180 : false;
}

export const Layout: React.FC<LayoutProps> = ({
  activeNav,
  onNavigate,
  onOpenSettings,
  onOpenCommandPalette,
  onRetryHealth,
  activeMeetingTitle,
  hasActiveMeeting,
  health,
  healthOk = true,
  children,
}) => {
  const { notify } = useToast();
  const [collapsed, setCollapsed] = useState<boolean>(loadInitialCollapsed);
  const [bridgeReady, setBridgeReady] = useState<boolean>(() => hasDesktopBridge());
  const [backingUp, setBackingUp] = useState(false);

  useEffect(() => {
    const syncBridge = () => setBridgeReady(hasDesktopBridge());
    syncBridge();
    window.addEventListener('pywebviewready', syncBridge);
    return () => window.removeEventListener('pywebviewready', syncBridge);
  }, []);

  const toggleCollapsed = () => {
    setCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? '1' : '0');
      } catch {
        // ignore storage errors
      }
      return next;
    });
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

  const navItems: {
    id: NavSection;
    label: string;
    desc: string;
    shortcut: string;
    icon: React.FC<{ className?: string }>;
  }[] = [
    { id: 'meetings', label: '会议工作台', desc: '全部会议与新建', shortcut: 'Ctrl+1', icon: Calendar },
    ...(hasActiveMeeting
      ? [
          {
            id: 'workbench' as NavSection,
            label: '当前会议',
            desc: activeMeetingTitle || '工作台视图',
            shortcut: 'Ctrl+2',
            icon: Layers,
          },
        ]
      : []),
    { id: 'knowledge', label: '知识库中心', desc: 'RAG 检索与术语挖掘', shortcut: 'Ctrl+3', icon: BookOpen },
    { id: 'admin', label: '后台管理', desc: '数据分析·组织·系统', shortcut: 'Ctrl+4', icon: Settings },
  ];

  const isExternalLlm =
    health?.llm_mode === 'configured' || health?.llm_mode === 'external_llm';
  const appVersion = health?.app_version || health?.version || '2.4.1';
  const desktopMode = bridgeReady || isDesktopEnvironment(health);

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Left Collapsible Sidebar */}
      <aside
        className={`${
          collapsed ? 'w-[72px]' : 'w-60'
        } shrink-0 bg-white border-r border-slate-200/80 flex flex-col justify-between sticky top-0 h-screen transition-[width] duration-200 select-none`}
      >
        <div>
          {/* Brand Header */}
          <div
            className={`border-b border-slate-100 flex items-center ${
              collapsed ? 'justify-center px-2 py-3.5' : 'justify-between px-4 py-3.5'
            } gap-2`}
          >
            <button
              type="button"
              onClick={() => onNavigate('meetings')}
              className="flex items-center gap-3 min-w-0 text-left group"
              title="MeetingMind AI · 返回会议列表"
            >
              <div className="w-9 h-9 rounded-xl bg-gradient-to-br from-indigo-600 to-violet-600 flex items-center justify-center text-white shadow-sm group-hover:shadow transition-shadow shrink-0">
                <Sparkles className="w-5 h-5" />
              </div>
              {!collapsed && (
                <div className="min-w-0">
                  <div className="text-sm font-bold tracking-tight text-slate-900 truncate">
                    MeetingMind
                  </div>
                  <div className="text-[11px] text-slate-500 truncate">
                    智能会议桌面工作台
                  </div>
                </div>
              )}
            </button>

            {!collapsed && (
              <button
                type="button"
                onClick={toggleCollapsed}
                title="收起侧边栏（适合紧凑桌面窗口）"
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors shrink-0"
              >
                <PanelLeftClose className="w-4 h-4" />
              </button>
            )}
          </div>

          {collapsed && (
            <div className="px-2 pt-2.5 flex justify-center">
              <button
                type="button"
                onClick={toggleCollapsed}
                title="展开侧边栏"
                className="w-10 h-8 rounded-xl bg-slate-50 hover:bg-slate-100 border border-slate-200/80 text-slate-500 hover:text-slate-800 flex items-center justify-center transition-colors"
              >
                <PanelLeftOpen className="w-4 h-4" />
              </button>
            </div>
          )}

          {/* Global Ctrl+K Search Trigger */}
          <div className={collapsed ? 'px-2 pt-2.5' : 'px-3 pt-3'}>
            <button
              type="button"
              onClick={onOpenCommandPalette}
              title="全局快捷搜索 (Ctrl+K)"
              className={`w-full h-9 rounded-xl bg-slate-50 hover:bg-indigo-50/70 border border-slate-200/90 hover:border-indigo-200 text-slate-500 hover:text-indigo-700 text-xs flex items-center transition-all ${
                collapsed ? 'justify-center px-0' : 'justify-between px-3 gap-2'
              }`}
            >
              <span className="inline-flex items-center gap-2 truncate">
                <Search className="w-3.5 h-3.5 shrink-0" />
                {!collapsed && <span className="truncate">全局快捷搜索...</span>}
              </span>
              {!collapsed && (
                <kbd className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-[10px] font-mono text-slate-400 shrink-0">
                  Ctrl K
                </kbd>
              )}
            </button>
          </div>

          {/* Primary Navigation */}
          <nav className={collapsed ? 'p-2 space-y-1.5 mt-1' : 'p-3 space-y-1'}>
            {!collapsed && (
              <div className="px-2.5 pt-1 pb-1.5 text-[11px] font-medium uppercase tracking-wider text-slate-400">
                工作空间
              </div>
            )}
            {navItems.map((item) => {
              const Icon = item.icon;
              const isActive = activeNav === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => onNavigate(item.id)}
                  title={`${item.label} (${item.shortcut}) — ${item.desc}`}
                  className={`w-full flex items-center rounded-xl text-left transition-all ${
                    collapsed ? 'justify-center p-2.5' : 'gap-3 px-3 py-2.5'
                  } ${
                    isActive
                      ? 'bg-indigo-50 text-indigo-700 font-medium shadow-sm ring-1 ring-indigo-200/70'
                      : 'text-slate-600 hover:bg-slate-100/80 hover:text-slate-900'
                  }`}
                >
                  <Icon
                    className={`w-4 h-4 shrink-0 ${
                      isActive ? 'text-indigo-600' : 'text-slate-400'
                    }`}
                  />
                  {!collapsed && (
                    <>
                      <div className="min-w-0 flex-1">
                        <div className="text-sm leading-tight truncate">{item.label}</div>
                        <div
                          className={`text-[11px] truncate mt-0.5 ${
                            isActive ? 'text-indigo-500/90' : 'text-slate-400'
                          }`}
                        >
                          {item.desc}
                        </div>
                      </div>
                      {isActive && <ChevronRight className="w-3.5 h-3.5 text-indigo-400 shrink-0" />}
                    </>
                  )}
                </button>
              );
            })}
          </nav>
        </div>

        {/* Bottom Local Desktop Engine Status Card */}
        <div className={collapsed ? 'p-2 border-t border-slate-100 space-y-1.5' : 'p-3 border-t border-slate-100'}>
          {collapsed ? (
            <div className="flex flex-col items-center gap-1.5">
              <button
                type="button"
                onClick={healthOk ? onOpenSettings : onRetryHealth}
                title={
                  healthOk
                    ? `本地桌面引擎 v${appVersion} · ${isExternalLlm ? '外部大模型' : '离线智能引擎'}（点击进入系统设置）`
                    : '引擎连接中断，点击重试'
                }
                className={`w-10 h-10 rounded-xl border flex items-center justify-center transition-colors ${
                  healthOk
                    ? 'bg-emerald-50/70 border-emerald-200 text-emerald-600 hover:bg-emerald-100/70'
                    : 'bg-rose-50 border-rose-200 text-rose-600 hover:bg-rose-100'
                }`}
              >
                <Radio className="w-4 h-4" />
              </button>
              {bridgeReady && (
                <>
                  <button
                    type="button"
                    onClick={handleOpenDataDir}
                    title="打开本地数据目录"
                    className="w-10 h-8 rounded-lg border border-slate-200 bg-slate-50 hover:bg-indigo-50 text-slate-600 hover:text-indigo-700 flex items-center justify-center transition-colors"
                  >
                    <FolderOpen className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={handleBackupDb}
                    disabled={backingUp}
                    title="备份 SQLite 数据库"
                    className="w-10 h-8 rounded-lg border border-slate-200 bg-slate-50 hover:bg-emerald-50 text-slate-600 hover:text-emerald-700 flex items-center justify-center transition-colors disabled:opacity-50"
                  >
                    {backingUp ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <HardDriveDownload className="w-3.5 h-3.5" />
                    )}
                  </button>
                </>
              )}
            </div>
          ) : (
            <div className="rounded-xl bg-slate-50 border border-slate-200/70 p-3 space-y-2">
              <div className="flex items-center justify-between text-xs">
                <span className="font-medium text-slate-700 flex items-center gap-1.5">
                  <Radio className={`w-3.5 h-3.5 ${healthOk ? 'text-emerald-500' : 'text-rose-500 animate-pulse'}`} />
                  {desktopMode ? '本地桌面引擎' : '本地智能引擎'}
                </span>
                {healthOk ? (
                  <span className="px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-emerald-100 text-emerald-700">
                    就绪 · v{appVersion}
                  </span>
                ) : (
                  <button
                    type="button"
                    onClick={onRetryHealth}
                    className="px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-rose-100 text-rose-700 hover:bg-rose-200 inline-flex items-center gap-1"
                  >
                    <RefreshCw className="w-2.5 h-2.5" /> 重连
                  </button>
                )}
              </div>

              <div className="grid grid-cols-2 gap-1.5 text-[10px]">
                <button
                  type="button"
                  onClick={onOpenSettings}
                  title="点击配置大模型或离线引擎"
                  className="px-2 py-1 rounded-lg bg-white hover:bg-indigo-50/70 border border-slate-200/70 hover:border-indigo-200 flex items-center gap-1 text-slate-600 hover:text-indigo-700 transition-colors"
                >
                  <Cpu className="w-3 h-3 text-violet-500 shrink-0" />
                  <span className="truncate">{isExternalLlm ? '外部大模型' : '离线引擎'}</span>
                </button>
                <div
                  className="px-2 py-1 rounded-lg bg-white border border-slate-200/70 flex items-center gap-1 text-slate-600 font-mono"
                  title={health?.data_dir ? `本地数据库：${health.data_dir}` : '本地 SQLite 存储'}
                >
                  <Database className="w-3 h-3 text-indigo-500 shrink-0" />
                  <span className="truncate">
                    {health?.db_size_bytes != null ? formatBytes(health.db_size_bytes) : 'SQLite'}
                  </span>
                </div>
              </div>

              {bridgeReady ? (
                <div className="grid grid-cols-2 gap-1.5 pt-0.5">
                  <button
                    type="button"
                    onClick={handleOpenDataDir}
                    className="h-7 px-2 rounded-lg bg-white hover:bg-indigo-50 border border-slate-200/80 hover:border-indigo-200 text-[10px] font-medium text-slate-600 hover:text-indigo-700 inline-flex items-center justify-center gap-1 transition-colors"
                  >
                    <FolderOpen className="w-3 h-3 shrink-0" />
                    数据目录
                  </button>
                  <button
                    type="button"
                    onClick={handleBackupDb}
                    disabled={backingUp}
                    className="h-7 px-2 rounded-lg bg-white hover:bg-emerald-50 border border-slate-200/80 hover:border-emerald-200 text-[10px] font-medium text-slate-600 hover:text-emerald-700 inline-flex items-center justify-center gap-1 transition-colors disabled:opacity-50"
                  >
                    {backingUp ? (
                      <Loader2 className="w-3 h-3 animate-spin shrink-0" />
                    ) : (
                      <HardDriveDownload className="w-3 h-3 shrink-0" />
                    )}
                    备份数据
                  </button>
                </div>
              ) : (
                <p className="text-[10px] text-slate-400 leading-relaxed">
                  ASR · 混合 RAG · 纪要 Agent · SQL 问答就绪
                </p>
              )}
            </div>
          )}
        </div>
      </aside>

      {/* Main Content Area */}
      <main className="flex-1 min-w-0 flex flex-col min-h-screen">
        {children}
      </main>
    </div>
  );
};

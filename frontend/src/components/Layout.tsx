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
  PieChart,
  Building2,
  Bot,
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

export type NavSection =
  | 'meetings'
  | 'workbench'
  | 'agent'
  | 'knowledge'
  | 'insights'
  | 'admin'
  | 'settings';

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

  const isExternalLlm =
    health?.llm_mode === 'configured' || health?.llm_mode === 'external_llm';
  const activeModelLabel = isExternalLlm
    ? health?.llm_model || '外部大模型'
    : '离线规则引擎';
  const appVersion = health?.app_version || health?.version || '2.4.2';
  const desktopMode = bridgeReady || isDesktopEnvironment(health);

  type NavItemDef = {
    id: NavSection;
    label: string;
    desc: string;
    shortcut: string;
    badge?: string;
    icon: React.FC<{ className?: string }>;
  };

  const navGroups: { title: string; items: NavItemDef[] }[] = [
    {
      title: '核心会议流程',
      items: [
        {
          id: 'meetings',
          label: '会议中心',
          desc: '全流程向导与全部会议',
          shortcut: 'Ctrl+1',
          icon: Calendar,
        },
        {
          id: 'workbench',
          label: '会议工作台',
          desc: hasActiveMeeting ? activeMeetingTitle || '当前会议 5 步闭环' : '单场会议 5 步执行',
          shortcut: 'Ctrl+2',
          badge: hasActiveMeeting ? '进行中' : undefined,
          icon: Layers,
        },
        {
          id: 'agent',
          label: 'AI Agent',
          desc: '对话交流 · 跨会议与自主执行',
          shortcut: 'Ctrl+3',
          icon: Bot,
        },
        {
          id: 'knowledge',
          label: '知识库中心',
          desc: 'RAG 检索·资料·术语·模板',
          shortcut: 'Ctrl+4',
          icon: BookOpen,
        },
      ],
    },
    {
      title: '洞察与后台',
      items: [
        {
          id: 'insights',
          label: '数据洞察',
          desc: '统计图表与 Agent 审计',
          shortcut: 'Ctrl+5',
          icon: PieChart,
        },
        {
          id: 'admin',
          label: '后台管理',
          desc: '组织·会议室·参会人·会议·纪要·待办',
          shortcut: 'Ctrl+6',
          icon: Building2,
        },
      ],
    },
    {
      title: '模型与系统',
      items: [
        {
          id: 'settings',
          label: '模型与设置',
          desc: activeModelLabel,
          shortcut: 'Ctrl+7',
          badge: isExternalLlm ? '已接入' : '去配置',
          icon: Settings,
        },
      ],
    },
  ];

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Left Collapsible Sidebar */}
      <aside
        className={`${
          collapsed ? 'w-[72px]' : 'w-60'
        } shrink-0 bg-white border-r border-slate-200/80 flex flex-col justify-between sticky top-0 h-screen transition-[width] duration-200 select-none overflow-y-auto`}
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
              title="MeetingMind AI · 返回会议中心"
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
                    智能会议纪要与同传系统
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

          {/* Grouped Navigation */}
          <nav className={collapsed ? 'p-2 space-y-2 mt-1' : 'p-3 space-y-3'}>
            {navGroups.map((group) => (
              <div key={group.title} className="space-y-1">
                {!collapsed && (
                  <div className="px-2.5 pt-1 pb-0.5 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                    {group.title}
                  </div>
                )}
                {group.items.map((item) => {
                  const Icon = item.icon;
                  const isActive = activeNav === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() => onNavigate(item.id)}
                      title={`${item.label} (${item.shortcut}) — ${item.desc}`}
                      className={`w-full flex items-center rounded-xl text-left transition-all ${
                        collapsed ? 'justify-center p-2.5' : 'gap-3 px-3 py-2'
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
                            <div className="flex items-center gap-1.5">
                              <span className="text-sm leading-tight truncate">{item.label}</span>
                              {item.badge && (
                                <span
                                  className={`px-1.5 py-0.2 rounded-full text-[9px] font-medium shrink-0 ${
                                    item.id === 'settings'
                                      ? isExternalLlm
                                        ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                        : 'bg-amber-50 text-amber-700 border border-amber-200'
                                      : 'bg-indigo-100 text-indigo-700'
                                  }`}
                                >
                                  {item.badge}
                                </span>
                              )}
                            </div>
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
              </div>
            ))}
          </nav>
        </div>

        {/* Bottom Local Engine Status Card */}
        <div className={collapsed ? 'p-2 border-t border-slate-100 space-y-1.5' : 'p-3 border-t border-slate-100'}>
          {collapsed ? (
            <div className="flex flex-col items-center gap-1.5">
              <button
                type="button"
                onClick={healthOk ? onOpenSettings : onRetryHealth}
                title={
                  healthOk
                    ? `本地引擎 v${appVersion} · ${activeModelLabel}（点击进入模型与设置）`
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
                    v{appVersion}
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
                  title="点击调整对话大模型、语音识别与向量模型"
                  className="px-2 py-1 rounded-lg bg-white hover:bg-indigo-50/70 border border-slate-200/70 hover:border-indigo-200 flex items-center gap-1 text-slate-600 hover:text-indigo-700 transition-colors"
                >
                  <Cpu className="w-3 h-3 text-violet-500 shrink-0" />
                  <span className="truncate">{activeModelLabel}</span>
                </button>
                <div
                  className="px-2 py-1 rounded-lg bg-white border border-slate-200/70 flex items-center gap-1 text-slate-600 font-mono"
                  title={health?.data_dir ? `本地数据库：${health.data_dir}` : '数据库状态'}
                >
                  <Database className="w-3 h-3 text-indigo-500 shrink-0" />
                  <span className="truncate">
                    {health?.db_dialect === 'mysql'
                      ? 'MySQL 8'
                      : health?.db_size_bytes != null
                        ? formatBytes(health.db_size_bytes)
                        : 'SQLite'}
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
                  Ctrl+, 随时打开模型与系统设置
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

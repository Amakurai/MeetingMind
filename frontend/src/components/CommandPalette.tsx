import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  Calendar,
  BookOpen,
  Tag,
  CheckSquare,
  Settings,
  ArrowRight,
  X,
  Loader2,
  CornerDownLeft,
} from 'lucide-react';
import { api } from '../api/client';
import type { ActionItem, GlossaryTerm, KnowledgeDocument, Meeting } from '../types';
import { ACTION_STATUS_META, SCENE_META } from '../utils/format';
import type { NavSection } from './Layout';
import type { WorkbenchTab } from '../pages/WorkbenchPage';

interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onOpenMeeting: (meetingId: number, tab?: WorkbenchTab) => void;
  onNavigate: (nav: NavSection) => void;
}

interface PaletteItem {
  id: string;
  group: 'quick' | 'meeting' | 'knowledge' | 'glossary' | 'action';
  title: string;
  subtitle: string;
  badge?: string;
  onSelect: () => void;
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  open,
  onClose,
  onOpenMeeting,
  onNavigate,
}) => {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [selectedIndex, setSelectedIndex] = useState(0);

  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [glossary, setGlossary] = useState<GlossaryTerm[]>([]);
  const [actions, setActions] = useState<ActionItem[]>([]);

  useEffect(() => {
    if (!open) return;
    setQuery('');
    setSelectedIndex(0);
    setTimeout(() => inputRef.current?.focus(), 40);

    let cancelled = false;
    setLoading(true);
    Promise.all([
      api.listMeetings().catch(() => []),
      api.listKnowledgeDocs().catch(() => []),
      api.listGlossary().catch(() => []),
      api.listActionItems().catch(() => []),
    ])
      .then(([m, d, g, a]) => {
        if (cancelled) return;
        setMeetings(m);
        setDocs(d);
        setGlossary(g);
        setActions(a);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open]);

  const items = useMemo<PaletteItem[]>(() => {
    const q = query.trim().toLowerCase();
    const list: PaletteItem[] = [];

    // Quick Navigation
    const quickLinks: PaletteItem[] = [
      {
        id: 'nav-meetings',
        group: 'quick',
        title: '会议中心 — 全部会议与快速体验',
        subtitle: '浏览全部跨场景会议、一键体验或创建新会议',
        badge: 'Ctrl+1',
        onSelect: () => {
          onNavigate('meetings');
          onClose();
        },
      },
      {
        id: 'nav-agent',
        group: 'quick',
        title: 'AI Agent 助手 — 对话交流与自主执行任务',
        subtitle: '跨会议问答、SQL 统计、知识库检索或一键调度 9 大工具',
        badge: 'Ctrl+3',
        onSelect: () => {
          onNavigate('agent');
          onClose();
        },
      },
      {
        id: 'nav-knowledge',
        group: 'quick',
        title: '知识库中心（Hybrid RAG & 术语挖掘）',
        subtitle: '检索 5 类知识源、上传资料、术语管理与会议模板',
        badge: 'Ctrl+4',
        onSelect: () => {
          onNavigate('knowledge');
          onClose();
        },
      },
      {
        id: 'nav-insights',
        group: 'quick',
        title: '数据洞察与 Agent 运行审计',
        subtitle: '查看会议统计图表、Agent 调用轨迹与提示词/工具库',
        badge: 'Ctrl+5',
        onSelect: () => {
          onNavigate('insights');
          onClose();
        },
      },
      {
        id: 'nav-admin',
        group: 'quick',
        title: '后台管理 — 组织/会议室/参会人/会议/纪要/待办管理',
        subtitle: '集中管理组织机构、会议室、参会人、会议、纪要与待办事项',
        badge: 'Ctrl+6',
        onSelect: () => {
          onNavigate('admin');
          onClose();
        },
      },
      {
        id: 'nav-settings',
        group: 'quick',
        title: '模型与系统设置（LLM / ASR / RAG 向量 / SMTP）',
        subtitle: '调整 DeepSeek / OpenAI / 豆包语音 / Gemini 向量模型与连通测试',
        badge: 'Ctrl+,',
        onSelect: () => {
          onNavigate('settings');
          onClose();
        },
      },
    ];

    if (!q) {
      list.push(...quickLinks);
    } else {
      quickLinks.forEach((ql) => {
        if (ql.title.toLowerCase().includes(q) || ql.subtitle.toLowerCase().includes(q)) {
          list.push(ql);
        }
      });
    }

    // Meetings
    meetings
      .filter(
        (m) =>
          !q ||
          m.title.toLowerCase().includes(q) ||
          (m.room_name || '').toLowerCase().includes(q) ||
          (m.organization_name || '').toLowerCase().includes(q)
      )
      .slice(0, q ? 6 : 4)
      .forEach((m) => {
        const scene = SCENE_META[m.scene_type]?.label || m.scene_type;
        list.push({
          id: `m-${m.id}`,
          group: 'meeting',
          title: m.title,
          subtitle: `${scene} · ${m.organization_name || '默认组织'}${m.room_name ? ` · ${m.room_name}` : ''}`,
          badge: `${m.language}→${m.target_language}`,
          onSelect: () => {
            onOpenMeeting(m.id, 'transcript');
            onClose();
          },
        });
      });

    // Knowledge Docs
    docs
      .filter(
        (d) =>
          !q ||
          d.title.toLowerCase().includes(q) ||
          (d.tags || '').toLowerCase().includes(q) ||
          d.content.toLowerCase().includes(q)
      )
      .slice(0, q ? 5 : 2)
      .forEach((d) => {
        list.push({
          id: `d-${d.id}`,
          group: 'knowledge',
          title: d.title,
          subtitle: d.tags ? `标签：${d.tags}` : d.content.slice(0, 65),
          badge: d.category === 'historical_minutes' ? '历史纪要' : '项目资料',
          onSelect: () => {
            if (d.meeting_id) {
              onOpenMeeting(d.meeting_id, 'minutes');
            } else {
              onNavigate('knowledge');
            }
            onClose();
          },
        });
      });

    // Glossary
    glossary
      .filter(
        (g) =>
          !q ||
          g.source_term.toLowerCase().includes(q) ||
          g.target_term.toLowerCase().includes(q) ||
          (g.aliases || '').toLowerCase().includes(q)
      )
      .slice(0, q ? 5 : 2)
      .forEach((g) => {
        list.push({
          id: `g-${g.id}`,
          group: 'glossary',
          title: `${g.source_term} → ${g.target_term}`,
          subtitle: g.aliases ? `易错别名：${g.aliases}` : g.description || '专业术语词条',
          badge: g.category || '术语',
          onSelect: () => {
            onNavigate('knowledge');
            onClose();
          },
        });
      });

    // Action Items
    actions
      .filter(
        (a) =>
          !q ||
          a.title.toLowerCase().includes(q) ||
          (a.assignee_name || '').toLowerCase().includes(q)
      )
      .slice(0, q ? 5 : 2)
      .forEach((a) => {
        list.push({
          id: `a-${a.id}`,
          group: 'action',
          title: a.title,
          subtitle: `负责人：${a.assignee_name || '待认领'} · 截止：${a.due_date || '待定'}`,
          badge: ACTION_STATUS_META[a.status]?.label || a.status,
          onSelect: () => {
            onOpenMeeting(a.meeting_id, 'actions');
            onClose();
          },
        });
      });

    return list;
  }, [query, meetings, docs, glossary, actions, onNavigate, onOpenMeeting, onClose]);

  useEffect(() => {
    setSelectedIndex(0);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSelectedIndex((i) => (items.length ? (i + 1) % items.length : 0));
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSelectedIndex((i) => (items.length ? (i - 1 + items.length) % items.length : 0));
      } else if (e.key === 'Enter' && items[selectedIndex]) {
        e.preventDefault();
        items[selectedIndex].onSelect();
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [open, items, selectedIndex, onClose]);

  if (!open) return null;

  const iconForGroup = (group: PaletteItem['group']) => {
    switch (group) {
      case 'meeting':
        return <Calendar className="w-4 h-4 text-indigo-500" />;
      case 'knowledge':
        return <BookOpen className="w-4 h-4 text-violet-500" />;
      case 'glossary':
        return <Tag className="w-4 h-4 text-emerald-500" />;
      case 'action':
        return <CheckSquare className="w-4 h-4 text-amber-500" />;
      default:
        return <Settings className="w-4 h-4 text-slate-500" />;
    }
  };

  return (
    <div
      className="fixed inset-0 z-[90] flex items-start justify-center pt-[10vh] px-4 bg-slate-900/45 backdrop-blur-[2px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-2xl bg-white rounded-2xl border border-slate-200 shadow-2xl overflow-hidden flex flex-col max-h-[72vh]"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Search Input Header */}
        <div className="px-4 py-3.5 border-b border-slate-100 flex items-center gap-3">
          {loading ? (
            <Loader2 className="w-4 h-4 text-indigo-500 animate-spin shrink-0" />
          ) : (
            <Search className="w-4 h-4 text-slate-400 shrink-0" />
          )}
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="全局搜索会议、知识库资料、专业术语、行动待办或快速跳转页面..."
            className="flex-1 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
          />
          <kbd className="hidden sm:inline-flex px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[10px] font-mono text-slate-500">
            ESC
          </kbd>
          <button
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-slate-700 hover:bg-slate-100"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Results List */}
        <div className="overflow-y-auto flex-1 p-2 space-y-1">
          {items.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-400">
              未找到匹配「{query}」的会议、知识文档、术语或待办事项
            </div>
          ) : (
            items.map((item, idx) => {
              const active = idx === selectedIndex;
              return (
                <button
                  key={item.id}
                  onMouseEnter={() => setSelectedIndex(idx)}
                  onClick={item.onSelect}
                  className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-left transition-colors ${
                    active ? 'bg-indigo-50 text-indigo-900' : 'hover:bg-slate-50 text-slate-800'
                  }`}
                >
                  <div className="w-8 h-8 rounded-lg bg-white border border-slate-200/80 flex items-center justify-center shrink-0">
                    {iconForGroup(item.group)}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-semibold truncate">{item.title}</div>
                    <div className="text-[11px] text-slate-500 truncate mt-0.5">{item.subtitle}</div>
                  </div>
                  {item.badge && (
                    <span className="px-2 py-0.5 rounded-full bg-white border border-slate-200 text-[10px] font-medium text-slate-600 shrink-0">
                      {item.badge}
                    </span>
                  )}
                  <ArrowRight
                    className={`w-3.5 h-3.5 shrink-0 transition-opacity ${
                      active ? 'text-indigo-500 opacity-100' : 'opacity-0'
                    }`}
                  />
                </button>
              );
            })
          )}
        </div>

        {/* Footer Hints */}
        <div className="px-4 py-2.5 bg-slate-50 border-t border-slate-100 flex items-center justify-between text-[11px] text-slate-400">
          <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-1">
              <kbd className="px-1 rounded bg-white border border-slate-200 font-mono text-[10px]">↑↓</kbd> 选择
            </span>
            <span className="inline-flex items-center gap-1">
              <CornerDownLeft className="w-3 h-3" /> Enter 跳转
            </span>
          </div>
          <span>共索引 {meetings.length} 场会议 · {docs.length} 份资料 · {glossary.length} 条术语 · {actions.length} 条待办</span>
        </div>
      </div>
    </div>
  );
};

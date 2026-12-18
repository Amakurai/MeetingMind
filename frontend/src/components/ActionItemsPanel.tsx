import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckSquare,
  Sparkles,
  Plus,
  Pencil,
  Trash2,
  Loader2,
  CheckCheck,
  Clock,
  User,
  Calendar,
  ArrowRightCircle,
  Play,
} from 'lucide-react';
import { api } from '../api/client';
import type { ActionItem, ActionPriority, ActionStatus, Participant } from '../types';
import {
  ACTION_STATUS_META,
  formatSeconds,
  parseTimestampToSeconds,
  PRIORITY_META,
} from '../utils/format';
import { Modal } from './Modal';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface ActionItemsPanelProps {
  meetingId: number;
  items: ActionItem[];
  participants: Participant[];
  hasAudio?: boolean;
  onSeekAudio?: (seconds: number) => void;
  onRefresh: () => Promise<void>;
}

const NEXT_STATUS: Record<string, ActionStatus | null> = {
  pending_confirm: 'confirmed',
  confirmed: 'in_progress',
  in_progress: 'completed',
  completed: null,
  cancelled: null,
};

export const ActionItemsPanel: React.FC<ActionItemsPanelProps> = ({
  meetingId,
  items,
  participants,
  hasAudio = false,
  onSeekAudio,
  onRefresh,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [statusFilter, setStatusFilter] = useState('all');
  const [extracting, setExtracting] = useState(false);
  const [batching, setBatching] = useState(false);

  // Clear selection whenever filter or meeting changes so batch actions never hit hidden rows
  useEffect(() => {
    setSelectedIds([]);
  }, [statusFilter, meetingId]);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<ActionItem | null>(null);
  const [saving, setSaving] = useState(false);

  const [form, setForm] = useState({
    title: '',
    description: '',
    assignee_name: '',
    due_date: '',
    priority: 'medium' as ActionPriority | string,
    status: 'pending_confirm' as ActionStatus | string,
    source_timestamp: '',
  });

  const filtered = useMemo(
    () => items.filter((it) => statusFilter === 'all' || it.status === statusFilter),
    [items, statusFilter]
  );

  const pendingCount = items.filter((i) => i.status === 'pending_confirm').length;

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const toggleSelectAll = () => {
    if (selectedIds.length === filtered.length) setSelectedIds([]);
    else setSelectedIds(filtered.map((i) => i.id));
  };

  const handleExtract = async () => {
    setExtracting(true);
    try {
      const res = await api.extractActionItems(meetingId);
      await onRefresh();
      notify(`已从会议纪要与转写中抽取 ${res.action_items.length} 条待办事项`, 'success');
    } catch (err) {
      notify(`抽取待办失败：${(err as Error).message}`, 'error');
    } finally {
      setExtracting(false);
    }
  };

  const handleBatchConfirm = async () => {
    const targetIds =
      selectedIds.length > 0
        ? selectedIds
        : items.filter((i) => i.status === 'pending_confirm').map((i) => i.id);
    if (targetIds.length === 0) {
      notify('没有需要确认的待办事项', 'info');
      return;
    }
    setBatching(true);
    try {
      await api.batchConfirmActionItems(targetIds, 'confirmed');
      setSelectedIds([]);
      await onRefresh();
      notify(`已批量确认 ${targetIds.length} 条待办事项`, 'success');
    } catch (err) {
      notify(`批量确认失败：${(err as Error).message}`, 'error');
    } finally {
      setBatching(false);
    }
  };

  const advanceStatus = async (item: ActionItem) => {
    const next = NEXT_STATUS[item.status];
    if (!next) return;
    try {
      await api.updateActionItem(item.id, { status: next });
      await onRefresh();
      notify(`状态已更新为「${ACTION_STATUS_META[next]?.label || next}」`, 'success');
    } catch (err) {
      notify(`状态更新失败：${(err as Error).message}`, 'error');
    }
  };

  const changeStatus = async (item: ActionItem, status: string) => {
    try {
      await api.updateActionItem(item.id, { status });
      await onRefresh();
    } catch (err) {
      notify(`更新失败：${(err as Error).message}`, 'error');
    }
  };

  const openCreate = () => {
    setEditing(null);
    setForm({
      title: '',
      description: '',
      assignee_name: participants[0]?.name || '',
      due_date: '',
      priority: 'medium',
      status: 'pending_confirm',
      source_timestamp: '',
    });
    setModalOpen(true);
  };

  const openEdit = (item: ActionItem) => {
    setEditing(item);
    setForm({
      title: item.title,
      description: item.description || '',
      assignee_name: item.assignee_name || '',
      due_date: item.due_date || '',
      priority: item.priority || 'medium',
      status: item.status || 'pending_confirm',
      source_timestamp:
        item.source_timestamp == null
          ? ''
          : typeof item.source_timestamp === 'number'
            ? formatSeconds(item.source_timestamp)
            : String(item.source_timestamp),
    });
    setModalOpen(true);
  };

  const handleSave = async () => {
    if (!form.title.trim()) {
      notify('请填写任务标题', 'error');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        title: form.title.trim(),
        description: form.description.trim(),
        assignee_name: form.assignee_name.trim(),
        due_date: form.due_date.trim() || null,
        priority: form.priority,
        status: form.status,
        source_timestamp: parseTimestampToSeconds(form.source_timestamp),
      };
      if (editing) {
        await api.updateActionItem(editing.id, payload);
        notify('待办事项已更新', 'success');
      } else {
        await api.createActionItem({ ...payload, meeting_id: meetingId });
        notify('待办事项已创建', 'success');
      }
      setModalOpen(false);
      await onRefresh();
    } catch (err) {
      notify(`保存失败：${(err as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (item: ActionItem) => {
    const ok = await confirm({
      title: '删除待办事项',
      message: `确定删除待办事项「${item.title}」吗？此操作无法撤销。`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteActionItem(item.id);
      setSelectedIds((prev) => prev.filter((x) => x !== item.id));
      await onRefresh();
      notify('已删除待办事项', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  return (
    <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
      {/* Header Toolbar */}
      <div className="p-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-1.5">
          {[
            { id: 'all', label: `全部 (${items.length})` },
            { id: 'pending_confirm', label: `待确认 (${pendingCount})` },
            { id: 'confirmed', label: '已确认' },
            { id: 'in_progress', label: '进行中' },
            { id: 'completed', label: '已完成' },
          ].map((tab) => (
            <button
              key={tab.id}
              onClick={() => setStatusFilter(tab.id)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                statusFilter === tab.id
                  ? 'bg-indigo-50 text-indigo-700 border border-indigo-200'
                  : 'text-slate-600 hover:bg-slate-100 border border-transparent'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={handleExtract}
            disabled={extracting}
            className="h-8 px-3 rounded-lg bg-violet-50 hover:bg-violet-100 text-violet-700 border border-violet-200 text-xs font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
          >
            {extracting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            从纪要抽取待办
          </button>

          <button
            onClick={handleBatchConfirm}
            disabled={batching || (selectedIds.length === 0 && pendingCount === 0)}
            className="h-8 px-3 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
          >
            {batching ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <CheckCheck className="w-3.5 h-3.5" />}
            {selectedIds.length > 0 ? `批量确认选中 (${selectedIds.length})` : `一键确认全部待确认 (${pendingCount})`}
          </button>

          <button
            onClick={openCreate}
            className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1 transition-colors"
          >
            <Plus className="w-3.5 h-3.5" /> 新增待办
          </button>
        </div>
      </div>

      {/* Table */}
      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="bg-slate-50/80 border-b border-slate-200/80 text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              <th className="py-2.5 pl-4 pr-2 w-10">
                <input
                  type="checkbox"
                  checked={filtered.length > 0 && selectedIds.length === filtered.length}
                  onChange={toggleSelectAll}
                  className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                />
              </th>
              <th className="py-2.5 px-3">任务内容</th>
              <th className="py-2.5 px-3 w-28">负责人</th>
              <th className="py-2.5 px-3 w-32">截止时间</th>
              <th className="py-2.5 px-3 w-20">优先级</th>
              <th className="py-2.5 px-3 w-36">流转状态</th>
              <th className="py-2.5 px-3 w-24">来源时刻</th>
              <th className="py-2.5 pl-2 pr-4 w-28 text-right">操作</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100 text-xs">
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={8} className="py-14 text-center text-slate-400">
                  <CheckSquare className="w-8 h-8 mx-auto mb-2 text-slate-300" />
                  <p className="text-sm font-medium text-slate-600">暂无待办事项</p>
                  <p className="text-xs mt-1">点击右上角「从纪要抽取待办」自动识别会议行动项</p>
                </td>
              </tr>
            ) : (
              filtered.map((item) => {
                const pMeta = PRIORITY_META[item.priority] || PRIORITY_META.medium;
                const sMeta = ACTION_STATUS_META[item.status] || ACTION_STATUS_META.pending_confirm;
                const nextStatus = NEXT_STATUS[item.status];
                return (
                  <tr key={item.id} className="hover:bg-slate-50/70 transition-colors">
                    <td className="py-3 pl-4 pr-2">
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(item.id)}
                        onChange={() => toggleSelect(item.id)}
                        className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                      />
                    </td>
                    <td className="py-3 px-3">
                      <div
                        className={`font-medium text-slate-900 ${
                          item.status === 'completed' ? 'line-through text-slate-400' : ''
                        }`}
                      >
                        {item.title}
                      </div>
                      {item.description && (
                        <div className="text-[11px] text-slate-500 mt-0.5 line-clamp-2">
                          {item.description}
                        </div>
                      )}
                    </td>
                    <td className="py-3 px-3">
                      <span className="inline-flex items-center gap-1 text-slate-700 font-medium">
                        <User className="w-3 h-3 text-slate-400" />
                        {item.assignee_name || '待认领'}
                      </span>
                    </td>
                    <td className="py-3 px-3">
                      <span className="inline-flex items-center gap-1 text-slate-600 font-mono text-[11px]">
                        <Calendar className="w-3 h-3 text-slate-400" />
                        {item.due_date || '待定'}
                      </span>
                    </td>
                    <td className="py-3 px-3">
                      <span className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${pMeta.badge}`}>
                        {pMeta.label}
                      </span>
                    </td>
                    <td className="py-3 px-3">
                      <select
                        value={item.status}
                        onChange={(e) => changeStatus(item, e.target.value)}
                        className={`px-2 py-1 rounded-lg text-[11px] font-medium border cursor-pointer focus:outline-none ${sMeta.badge}`}
                      >
                        <option value="pending_confirm">待确认</option>
                        <option value="confirmed">已确认</option>
                        <option value="in_progress">进行中</option>
                        <option value="completed">已完成</option>
                        <option value="cancelled">已取消</option>
                      </select>
                    </td>
                    <td className="py-3 px-3">
                      {item.source_timestamp != null && item.source_timestamp !== '' ? (
                        (() => {
                          const sec = parseTimestampToSeconds(item.source_timestamp);
                          const label =
                            typeof item.source_timestamp === 'number'
                              ? formatSeconds(item.source_timestamp)
                              : item.source_timestamp;
                          if (sec !== null && onSeekAudio) {
                            return (
                              <button
                                type="button"
                                onClick={() => onSeekAudio(sec)}
                                title={
                                  hasAudio
                                    ? `点击跳转到录音 ${formatSeconds(sec)} 处播放`
                                    : '点击跳转至转写时间轴'
                                }
                                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded font-mono text-[11px] transition-colors ${
                                  hasAudio
                                    ? 'bg-indigo-50 text-indigo-700 hover:bg-indigo-600 hover:text-white'
                                    : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                                }`}
                              >
                                {hasAudio ? (
                                  <Play className="w-2.5 h-2.5 fill-current" />
                                ) : (
                                  <Clock className="w-2.5 h-2.5 text-slate-400" />
                                )}
                                {label}
                              </button>
                            );
                          }
                          return (
                            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-mono text-[11px]">
                              <Clock className="w-2.5 h-2.5 text-slate-400" />
                              {label}
                            </span>
                          );
                        })()
                      ) : (
                        <span className="text-slate-300">—</span>
                      )}
                    </td>
                    <td className="py-3 pl-2 pr-4 text-right">
                      <div className="inline-flex items-center gap-1">
                        {nextStatus && (
                          <button
                            onClick={() => advanceStatus(item)}
                            title={`推进至「${ACTION_STATUS_META[nextStatus]?.label}」`}
                            className="p-1.5 rounded-lg text-indigo-600 hover:bg-indigo-50"
                          >
                            <ArrowRightCircle className="w-3.5 h-3.5" />
                          </button>
                        )}
                        <button
                          onClick={() => openEdit(item)}
                          title="编辑"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-indigo-50"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => void handleDelete(item)}
                          title="删除"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {/* Add / Edit Modal */}
      <Modal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        title={editing ? '编辑待办事项' : '新增待办事项'}
        footer={
          <>
            <button
              onClick={() => setModalOpen(false)}
              className="px-3.5 py-2 rounded-xl border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-100"
            >
              取消
            </button>
            <button
              onClick={handleSave}
              disabled={saving}
              className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              保存
            </button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="block font-medium text-slate-700 mb-1">任务标题 *</label>
            <input
              type="text"
              value={form.title}
              onChange={(e) => setForm({ ...form, title: e.target.value })}
              placeholder="例如：周五前完成 RAG 混合检索压测报告"
              className="w-full h-9 px-3 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">任务详情</label>
            <textarea
              rows={2}
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="补充验收标准或背景说明"
              className="w-full p-2.5 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">负责人</label>
              <input
                type="text"
                list="participant-suggestions"
                value={form.assignee_name}
                onChange={(e) => setForm({ ...form, assignee_name: e.target.value })}
                placeholder="输入或选择负责人"
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
              <datalist id="participant-suggestions">
                {participants.map((p) => (
                  <option key={p.id} value={p.name} />
                ))}
              </datalist>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">截止时间</label>
              <input
                type="text"
                value={form.due_date}
                onChange={(e) => setForm({ ...form, due_date: e.target.value })}
                placeholder="如 2026-12-01 或 下周五"
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">优先级</label>
              <select
                value={form.priority}
                onChange={(e) => setForm({ ...form, priority: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200"
              >
                <option value="low">低</option>
                <option value="medium">中</option>
                <option value="high">高</option>
                <option value="urgent">紧急</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">状态</label>
              <select
                value={form.status}
                onChange={(e) => setForm({ ...form, status: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200"
              >
                <option value="pending_confirm">待确认</option>
                <option value="confirmed">已确认</option>
                <option value="in_progress">进行中</option>
                <option value="completed">已完成</option>
                <option value="cancelled">已取消</option>
              </select>
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">来源时间戳</label>
              <input
                type="text"
                value={form.source_timestamp}
                onChange={(e) => setForm({ ...form, source_timestamp: e.target.value })}
                placeholder="如 02:35"
                className="w-full h-9 px-3 rounded-lg border border-slate-200 font-mono"
              />
            </div>
          </div>
        </div>
      </Modal>
    </div>
  );
};

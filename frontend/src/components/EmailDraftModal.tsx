import React, { useEffect, useState } from 'react';
import {
  Mail,
  Copy,
  Sparkles,
  Loader2,
  Check,
  Clock,
  Users,
} from 'lucide-react';
import { api } from '../api/client';
import type { EmailDraft } from '../types';
import { formatDateTime } from '../utils/format';
import { copyToClipboard } from '../utils/desktop';
import { Modal } from './Modal';
import { useToast } from './Toast';

interface EmailDraftModalProps {
  open: boolean;
  onClose: () => void;
  meetingId: number;
  meetingTitle: string;
}

export const EmailDraftModal: React.FC<EmailDraftModalProps> = ({
  open,
  onClose,
  meetingId,
  meetingTitle,
}) => {
  const { notify } = useToast();
  const [language, setLanguage] = useState<'zh' | 'en' | 'bilingual'>('zh');
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [drafts, setDrafts] = useState<EmailDraft[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);

  const [recipients, setRecipients] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [copied, setCopied] = useState(false);

  const loadDrafts = async () => {
    setLoading(true);
    setDrafts([]);
    setActiveId(null);
    setRecipients('');
    setSubject('');
    setBody('');
    try {
      const list = await api.listEmailDrafts(meetingId);
      setDrafts(list);
      if (list.length > 0) {
        const latest = list[0];
        setActiveId(latest.id);
        setRecipients(latest.recipients || '');
        setSubject(latest.subject || '');
        setBody(latest.body_markdown || '');
      }
    } catch {
      // ignore initial empty error
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open) {
      void loadDrafts();
    }
  }, [open, meetingId]);

  const handleGenerate = async () => {
    setGenerating(true);
    try {
      const draft = await api.generateEmailDraft(meetingId, { language });
      setDrafts((prev) => [draft, ...prev.filter((d) => d.id !== draft.id)]);
      setActiveId(draft.id);
      setRecipients(draft.recipients || '');
      setSubject(draft.subject || '');
      setBody(draft.body_markdown || '');
      notify('已基于会议纪要与待办事项生成跟进邮件草稿', 'success');
    } catch (err) {
      notify(`生成邮件草稿失败：${(err as Error).message}`, 'error');
    } finally {
      setGenerating(false);
    }
  };

  const selectDraft = (d: EmailDraft) => {
    setActiveId(d.id);
    setRecipients(d.recipients || '');
    setSubject(d.subject || '');
    setBody(d.body_markdown || '');
  };

  const handleCopyAll = async () => {
    const fullText = `收件人：${recipients}\n主题：${subject}\n\n${body}`;
    const ok = await copyToClipboard(fullText);
    if (ok) {
      setCopied(true);
      notify('已复制完整邮件内容到剪贴板', 'success');
      setTimeout(() => setCopied(false), 1800);
    } else {
      notify('复制失败，请手动选择复制', 'error');
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title="会议跟进邮件草稿"
      subtitle={`会议：${meetingTitle} · 自动汇总执行摘要、决议事项与行动待办`}
      footer={
        <div className="w-full flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <select
              value={language}
              onChange={(e) => setLanguage(e.target.value as 'zh' | 'en' | 'bilingual')}
              className="h-9 px-2.5 rounded-xl border border-slate-200 bg-white text-xs text-slate-700"
            >
              <option value="zh">中文正式邮件</option>
              <option value="en">English Follow-up</option>
              <option value="bilingual">中英双语邮件</option>
            </select>
            <button
              onClick={handleGenerate}
              disabled={generating}
              className="h-9 px-3.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
              {drafts.length > 0 ? '重新生成草稿' : '一键生成邮件草稿'}
            </button>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handleCopyAll}
              disabled={!body && !subject}
              className="h-9 px-3.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              复制邮件内容
            </button>
            <button
              onClick={onClose}
              className="h-9 px-3.5 rounded-xl border border-slate-200 bg-white text-xs font-medium text-slate-600 hover:bg-slate-100"
            >
              关闭
            </button>
          </div>
        </div>
      }
    >
      {loading ? (
        <div className="py-12 flex items-center justify-center gap-2 text-slate-500 text-sm">
          <Loader2 className="w-4 h-4 animate-spin" /> 加载历史草稿中...
        </div>
      ) : drafts.length === 0 && !subject && !body ? (
        <div className="py-12 text-center">
          <div className="w-12 h-12 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center mx-auto mb-3">
            <Mail className="w-6 h-6" />
          </div>
          <p className="text-sm font-medium text-slate-800">尚未生成会议邮件草稿</p>
          <p className="text-xs text-slate-500 mt-1 mb-4">
            AI 将自动拉取参会人邮箱、会议纪要摘要、核心决议与待办清单生成可直接发送的邮件
          </p>
          <button
            onClick={handleGenerate}
            disabled={generating}
            className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5"
          >
            {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            立即生成邮件草稿
          </button>
        </div>
      ) : (
        <div className="space-y-3 text-xs">
          {drafts.length > 1 && (
            <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
              <span className="text-slate-400 shrink-0">历史草稿：</span>
              {drafts.map((d, i) => (
                <button
                  key={d.id}
                  onClick={() => selectDraft(d)}
                  className={`px-2.5 py-1 rounded-lg border shrink-0 inline-flex items-center gap-1 ${
                    activeId === d.id
                      ? 'bg-indigo-50 border-indigo-200 text-indigo-700 font-medium'
                      : 'bg-slate-50 border-slate-200 text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  <Clock className="w-3 h-3" />
                  草稿 #{drafts.length - i} ({formatDateTime(d.created_at).slice(5)})
                </button>
              ))}
            </div>
          )}

          <div>
            <label className="font-medium text-slate-700 mb-1 flex items-center gap-1">
              <Users className="w-3.5 h-3.5 text-slate-400" />
              收件人 (Recipients)
            </label>
            <input
              type="text"
              value={recipients}
              onChange={(e) => setRecipients(e.target.value)}
              placeholder="alice@company.com, bob@company.com"
              className="w-full h-9 px-3 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>

          <div>
            <label className="block font-medium text-slate-700 mb-1">邮件主题 (Subject)</label>
            <input
              type="text"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              className="w-full h-9 px-3 rounded-lg border border-slate-200 font-medium text-slate-900 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>

          <div>
            <label className="block font-medium text-slate-700 mb-1">邮件正文 (可自由编辑后复制发送)</label>
            <textarea
              rows={13}
              value={body}
              onChange={(e) => setBody(e.target.value)}
              className="w-full p-3 rounded-xl border border-slate-200 font-mono text-xs leading-relaxed text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>
        </div>
      )}
    </Modal>
  );
};

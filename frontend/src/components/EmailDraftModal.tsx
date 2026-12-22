import React, { useEffect, useRef, useState } from 'react';
import {
  Mail,
  Copy,
  Sparkles,
  Loader2,
  Check,
  Clock,
  Users,
  Save,
  Trash2,
  Download,
  ExternalLink,
  Eye,
  Code2,
  Send,
} from 'lucide-react';
import { api } from '../api/client';
import type { EmailDraft, Participant } from '../types';
import { formatDateTime } from '../utils/format';
import { copyToClipboard, downloadFromUrl } from '../utils/desktop';
import { MarkdownRenderer } from './MarkdownRenderer';
import { Modal } from './Modal';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface EmailDraftModalProps {
  open: boolean;
  onClose: () => void;
  meetingId: number;
  meetingTitle: string;
  participants?: Participant[];
}

export const EmailDraftModal: React.FC<EmailDraftModalProps> = ({
  open,
  onClose,
  meetingId,
  meetingTitle,
  participants = [],
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [language, setLanguage] = useState<'zh' | 'en' | 'bilingual'>('zh');
  const [customNote, setCustomNote] = useState('');
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [deleting, setDeleting] = useState(false);
  const [sendingEmail, setSendingEmail] = useState(false);
  const [previewMode, setPreviewMode] = useState(false);
  const [drafts, setDrafts] = useState<EmailDraft[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);

  const [recipients, setRecipients] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [copied, setCopied] = useState(false);

  const activeDraft = drafts.find((d) => d.id === activeId) || null;
  const hasEdits = Boolean(
    activeDraft &&
      (recipients !== (activeDraft.recipients || '') ||
        subject !== (activeDraft.subject || '') ||
        body !== (activeDraft.body_markdown || ''))
  );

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
      const draft = await api.generateEmailDraft(meetingId, {
        language,
        recipients: recipients.trim() || undefined,
        custom_note: customNote.trim() || undefined,
      });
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

  const handleSave = async (): Promise<boolean> => {
    if (!activeId || savingRef.current) return false;
    if (!subject.trim()) {
      notify('邮件主题不能为空', 'error');
      return false;
    }
    const submitted = { recipients: recipients.trim(), subject: subject.trim(), body };
    savingRef.current = true;
    setSaving(true);
    try {
      const updated = await api.updateEmailDraft(meetingId, activeId, {
        recipients: submitted.recipients,
        subject: submitted.subject,
        body_markdown: submitted.body,
        language,
      });
      setDrafts((prev) => prev.map((d) => (d.id === updated.id ? updated : d)));
      // Keep anything the user typed while the request was in flight.
      setRecipients((prev) =>
        prev.trim() === submitted.recipients ? updated.recipients || '' : prev
      );
      setSubject((prev) =>
        prev.trim() === submitted.subject ? updated.subject || '' : prev
      );
      setBody((prev) => (prev === submitted.body ? updated.body_markdown || '' : prev));
      notify('邮件草稿修改已保存', 'success');
      return true;
    } catch (err) {
      notify(`保存邮件草稿失败：${(err as Error).message}`, 'error');
      return false;
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!activeId) return;
    const ok = await confirm({
      title: '删除邮件草稿',
      message: '确定永久删除当前选中的邮件草稿吗？',
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    setDeleting(true);
    try {
      await api.deleteEmailDraft(meetingId, activeId);
      const remaining = drafts.filter((d) => d.id !== activeId);
      setDrafts(remaining);
      if (remaining.length > 0) {
        selectDraft(remaining[0]);
      } else {
        setActiveId(null);
        setRecipients('');
        setSubject('');
        setBody('');
      }
      notify('邮件草稿已删除', 'info');
    } catch (err) {
      notify(`删除草稿失败：${(err as Error).message}`, 'error');
    } finally {
      setDeleting(false);
    }
  };

  const selectDraft = (d: EmailDraft) => {
    setActiveId(d.id);
    setRecipients(d.recipients || '');
    setSubject(d.subject || '');
    setBody(d.body_markdown || '');
    if (d.language === 'zh' || d.language === 'en' || d.language === 'bilingual') {
      setLanguage(d.language);
    }
  };

  const toggleRecipientEmail = (email: string) => {
    const list = recipients
      .split(/[,，;；\s]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (list.includes(email)) {
      setRecipients(list.filter((e) => e !== email).join(', '));
    } else {
      setRecipients([...list, email].join(', '));
    }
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

  const handleExportEml = async () => {
    if (!activeId || savingRef.current) return;
    if (hasEdits) {
      const saved = await handleSave();
      if (!saved) return;
    }
    const url = api.getEmailDraftEmlUrl(meetingId, activeId);
    const res = await downloadFromUrl(url, `meeting_${meetingId}_draft_${activeId}.eml`);
    if (res.cancelled) return;
    if (res.ok) {
      notify(res.path ? `标准邮件文件已保存至：${res.path}` : '已导出标准 .eml 邮件文件', 'success');
    } else {
      notify(res.error || '导出 .eml 失败', 'error');
    }
  };

  const handleSendSmtp = async () => {
    if (!activeId || savingRef.current || sendingEmail) return;
    if (hasEdits) {
      const saved = await handleSave();
      if (!saved) return;
    }
    setSendingEmail(true);
    try {
      const res = await api.sendEmailDraft(meetingId, activeId);
      if (res.draft) {
        setDrafts((prev) => prev.map((d) => (d.id === res.draft.id ? res.draft : d)));
      }
      notify(res.message || '邮件已通过 SMTP 成功发送', 'success');
    } catch (err) {
      notify(`SMTP 发送失败：${(err as Error).message}`, 'error');
    } finally {
      setSendingEmail(false);
    }
  };

  const mailtoHref = `mailto:${encodeURIComponent(recipients.replace(/；|;/g, ','))}?subject=${encodeURIComponent(
    subject
  )}&body=${encodeURIComponent(body.slice(0, 1800))}`;

  const participantEmails = participants.filter((p) => p.email && p.email.trim());

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      title="会议跟进邮件草稿"
      subtitle={`会议：${meetingTitle} · 支持定制语气、在线编辑保存、排版预览与 .eml / 邮件客户端导出`}
      footer={
        <div className="w-full flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="邮件语言"
              value={language}
              onChange={(e) => setLanguage(e.target.value as 'zh' | 'en' | 'bilingual')}
              className="h-9 px-2.5 rounded-xl border border-slate-200 bg-white text-xs text-slate-700"
            >
              <option value="zh">中文正式邮件</option>
              <option value="en">English Follow-up</option>
              <option value="bilingual">中英双语邮件</option>
            </select>
            <button
              type="button"
              onClick={() => void handleGenerate()}
              disabled={generating}
              className="h-9 px-3.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
              {drafts.length > 0 ? '重新生成草稿' : '一键生成邮件草稿'}
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {activeId && (
              <>
                <button
                  type="button"
                  onClick={() => void handleSave()}
                  disabled={saving || generating || deleting || !hasEdits}
                  className="h-9 px-3 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-40"
                >
                  {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  保存修改
                </button>
                <button
                  type="button"
                  onClick={() => void handleSendSmtp()}
                  disabled={saving || generating || deleting || sendingEmail}
                  className="h-9 px-3 rounded-xl bg-violet-600 hover:bg-violet-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                  title="通过后台配置的 SMTP 服务器直接发送该邮件"
                >
                  {sendingEmail ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                  {activeDraft?.status === 'sent' ? '重新 SMTP 发送' : 'SMTP 直接发送'}
                </button>
                <button
                  type="button"
                  onClick={() => void handleExportEml()}
                  disabled={saving || generating || deleting}
                  className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5"
                >
                  <Download className="w-3.5 h-3.5" />
                  导出 .eml
                </button>
                <a
                  href={mailtoHref}
                  className="h-9 px-3 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  唤起客户端
                </a>
                <button
                  type="button"
                  onClick={() => void handleDelete()}
                  disabled={deleting}
                  className="h-9 px-2.5 rounded-xl border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-700 text-xs font-medium inline-flex items-center gap-1 disabled:opacity-50"
                  title="删除当前草稿"
                >
                  {deleting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                  删除
                </button>
              </>
            )}
            <button
              type="button"
              onClick={() => void handleCopyAll()}
              disabled={!body && !subject}
              className="h-9 px-3.5 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
              复制全文
            </button>
            <button
              type="button"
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
      ) : (
        <div className="space-y-3 text-xs">
          {/* Generation Options: Custom Tone / Note */}
          <div className="rounded-xl bg-slate-50 border border-slate-200/80 p-3 space-y-2">
            <label className="block font-medium text-slate-700">
              生成补充说明 / 语气风格（可选，重新生成时生效）
            </label>
            <input
              type="text"
              aria-label="补充说明"
              value={customNote}
              onChange={(e) => setCustomNote(e.target.value)}
              placeholder="例如：语气正式精炼，重点提醒本周五截止的高优待办事项并抄送项目总监"
              className="w-full h-8 px-3 rounded-lg border border-slate-200 bg-white text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            />
          </div>

          {drafts.length === 0 && !subject && !body ? (
            <div className="py-10 text-center">
              <div className="w-12 h-12 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center mx-auto mb-3">
                <Mail className="w-6 h-6" />
              </div>
              <p className="text-sm font-medium text-slate-800">尚未生成会议邮件草稿</p>
              <p className="text-xs text-slate-500 mt-1 mb-4">
                AI 将自动拉取参会人邮箱、会议纪要摘要、核心决议与待办清单生成可直接发送的跟进邮件
              </p>
              <button
                type="button"
                onClick={() => void handleGenerate()}
                disabled={generating}
                className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5"
              >
                {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                立即生成邮件草稿
              </button>
            </div>
          ) : (
            <>
              {drafts.length > 1 && (
                <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                  <span className="text-slate-400 shrink-0">历史草稿：</span>
                  {drafts.map((d, i) => (
                    <button
                      key={d.id}
                      type="button"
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
                  aria-label="收件人"
                  value={recipients}
                  onChange={(e) => setRecipients(e.target.value)}
                  placeholder="alice@company.com, bob@company.com"
                  className="w-full h-9 px-3 rounded-lg border border-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                />
                {participantEmails.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 mt-1.5">
                    {participantEmails.slice(0, 8).map((p) => {
                      const email = (p.email || '').trim();
                      const selected = recipients.includes(email);
                      return (
                        <button
                          key={p.id}
                          type="button"
                          onClick={() => toggleRecipientEmail(email)}
                          className={`px-2 py-0.5 rounded-full text-[11px] border transition-colors ${
                            selected
                              ? 'bg-indigo-50 border-indigo-300 text-indigo-700 font-medium'
                              : 'bg-white border-slate-200 text-slate-600 hover:border-indigo-300'
                          }`}
                        >
                          {p.name} ({email})
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <div>
                <label className="block font-medium text-slate-700 mb-1">邮件主题 (Subject)</label>
                <input
                  type="text"
                  aria-label="邮件主题"
                  value={subject}
                  onChange={(e) => setSubject(e.target.value)}
                  className="w-full h-9 px-3 rounded-lg border border-slate-200 font-medium text-slate-900 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                />
              </div>

              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="font-medium text-slate-700">
                    邮件正文 {hasEdits && <span className="text-amber-600 ml-1">· 有未保存修改</span>}
                    {activeDraft?.status === 'sent' && (
                      <span className="ml-2 px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px]">
                        已通过 SMTP 发送
                      </span>
                    )}
                  </label>
                  <button
                    type="button"
                    onClick={() => setPreviewMode((v) => !v)}
                    className="px-2 py-0.5 rounded-md border border-slate-200 bg-slate-50 hover:bg-slate-100 text-[11px] text-slate-600 inline-flex items-center gap-1"
                  >
                    {previewMode ? <Code2 className="w-3 h-3" /> : <Eye className="w-3 h-3" />}
                    {previewMode ? '切换源码编辑' : 'Markdown 预览'}
                  </button>
                </div>
                {previewMode ? (
                  <div className="min-h-[260px] max-h-[340px] overflow-y-auto p-4 rounded-xl border border-slate-200 bg-slate-50/40">
                    <MarkdownRenderer content={body || '（暂无正文）'} />
                  </div>
                ) : (
                  <textarea
                    rows={12}
                    aria-label="邮件正文"
                    value={body}
                    onChange={(e) => setBody(e.target.value)}
                    className="w-full p-3 rounded-xl border border-slate-200 font-mono text-xs leading-relaxed text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                  />
                )}
              </div>
            </>
          )}
        </div>
      )}
    </Modal>
  );
};

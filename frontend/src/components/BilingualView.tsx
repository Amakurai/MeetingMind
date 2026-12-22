import React, { useEffect, useRef, useState } from 'react';
import {
  Languages,
  Sparkles,
  Loader2,
  Clock,
  ArrowRight,
  Copy,
  FileText,
  MessageSquare,
  Maximize2,
  Eye,
  Code2,
  Pencil,
  Check,
  X,
  Save,
} from 'lucide-react';
import { api } from '../api/client';
import type { Meeting, MinutesDocument, TranscriptSegment } from '../types';
import { formatSeconds, getSpeakerColor, LANG_LABELS } from '../utils/format';
import { copyToClipboard } from '../utils/desktop';
import { MarkdownRenderer } from './MarkdownRenderer';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface BilingualViewProps {
  meeting: Meeting;
  segments: TranscriptSegment[];
  minutes: MinutesDocument | null;
  onRefresh: () => Promise<void>;
  onOpenLiveCaption: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

export const BilingualView: React.FC<BilingualViewProps> = ({
  meeting,
  segments,
  minutes,
  onRefresh,
  onOpenLiveCaption,
  onDirtyChange,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [sourceLang, setSourceLang] = useState(meeting.language || 'zh');
  const [targetLang, setTargetLang] = useState(meeting.target_language || 'en');
  const [viewMode, setViewMode] = useState<'transcripts' | 'minutes'>('transcripts');
  const [renderMarkdown, setRenderMarkdown] = useState(true);
  const [translating, setTranslating] = useState(false);

  // Per-segment translation proofreading
  const [editingSegId, setEditingSegId] = useState<number | null>(null);
  const [segTransDraft, setSegTransDraft] = useState('');
  const [segTransBaseline, setSegTransBaseline] = useState('');
  const [savingSegTrans, setSavingSegTrans] = useState(false);

  // Full minutes translation proofreading
  const [editingMinutesTrans, setEditingMinutesTrans] = useState(false);
  const [minutesTransDraft, setMinutesTransDraft] = useState('');
  const [minutesTransBaseline, setMinutesTransBaseline] = useState('');
  const [minutesTransBaseVersion, setMinutesTransBaseVersion] = useState(0);
  const [savingMinutesTrans, setSavingMinutesTrans] = useState(false);
  const onDirtyChangeRef = useRef(onDirtyChange);
  useEffect(() => {
    onDirtyChangeRef.current = onDirtyChange;
  }, [onDirtyChange]);

  const segTransDirty = editingSegId !== null && segTransDraft !== segTransBaseline;
  const minutesTransDirty = editingMinutesTrans && minutesTransDraft !== minutesTransBaseline;
  const isDirty = segTransDirty || minutesTransDirty;
  const hasMinutesTransConflict =
    editingMinutesTrans && minutesTransBaseVersion !== (minutes?.current_version ?? 0);

  useEffect(() => {
    onDirtyChangeRef.current?.(isDirty);
  }, [isDirty]);

  useEffect(
    () => () => {
      onDirtyChangeRef.current?.(false);
    },
    []
  );

  // A pristine translation editor follows the latest saved version; a dirty
  // one stays open, shows the conflict banner and refuses stale saves.
  useEffect(() => {
    if (editingMinutesTrans && !minutesTransDirty && hasMinutesTransConflict) {
      setEditingMinutesTrans(false);
    }
  }, [editingMinutesTrans, hasMinutesTransConflict, minutesTransDirty]);

  // Sync language selectors whenever switching meetings
  useEffect(() => {
    setSourceLang(meeting.language || 'zh');
    setTargetLang(meeting.target_language || 'en');
    setEditingSegId(null);
    setSegTransBaseline('');
    setEditingMinutesTrans(false);
    setMinutesTransBaseline('');
  }, [meeting.id, meeting.language, meeting.target_language]);

  const translatedCount = segments.filter((s) => Boolean(s.translated_text)).length;
  const savedTarget = meeting.target_language || 'en';
  const hasTranslation = translatedCount > 0 || Boolean(minutes?.translated_markdown);
  const displayedLanguage = hasTranslation ? savedTarget : targetLang;
  const targetLabel = LANG_LABELS[displayedLanguage] || displayedLanguage;

  const handleTranslate = async () => {
    if (editingSegId !== null || editingMinutesTrans) return;
    setTranslating(true);
    try {
      const res = await api.translateMeeting(meeting.id, {
        source_language: sourceLang,
        target_language: targetLang,
        include_minutes: true,
        polish: true,
      });
      await onRefresh();
      notify(
        res.summary || `AI 双语翻译与润色完成（已翻译 ${res.translated_count ?? segments.length} 条片段）`,
        'success'
      );
    } catch (err) {
      notify(`翻译失败：${(err as Error).message}`, 'error');
    } finally {
      setTranslating(false);
    }
  };

  const handleSaveSegTranslation = async (seg: TranscriptSegment) => {
    setSavingSegTrans(true);
    try {
      await api.updateTranscript(meeting.id, seg.id, {
        translated_text: segTransDraft.trim() || null,
      });
      setEditingSegId(null);
      setSegTransBaseline('');
      await onRefresh();
      notify('单段译文校对已保存', 'success');
    } catch (err) {
      notify(`保存译文失败：${(err as Error).message}`, 'error');
    } finally {
      setSavingSegTrans(false);
    }
  };

  const handleSaveMinutesTranslation = async () => {
    if (!minutes) return;
    if (hasMinutesTransConflict) {
      notify('纪要在其他位置已更新，当前译文草稿基于旧版本。请先载入最新译文后再保存。', 'error');
      return;
    }
    setSavingMinutesTrans(true);
    try {
      await api.updateMeetingMinutes(meeting.id, {
        translated_markdown: minutesTransDraft.trim() || null,
        expected_version: minutesTransBaseVersion,
        change_note: '人工校对双语纪要译文',
      });
      setEditingMinutesTrans(false);
      setMinutesTransBaseline('');
      await onRefresh();
      notify('纪要双语译文已保存', 'success');
    } catch (err) {
      notify(`保存纪要译文失败：${(err as Error).message}`, 'error');
    } finally {
      setSavingMinutesTrans(false);
    }
  };

  const cancelSegEdit = async () => {
    if (segTransDirty) {
      const ok = await confirm({
        title: '放弃未保存的译文修改？',
        message: '当前单段译文有尚未保存的校对内容，取消后将恢复为已保存译文。',
        confirmText: '放弃修改',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok) return;
    }
    setEditingSegId(null);
    setSegTransBaseline('');
  };

  const cancelMinutesTrans = async () => {
    if (minutesTransDirty) {
      const ok = await confirm({
        title: '放弃未保存的译文修改？',
        message: '当前纪要译文有尚未保存的校对内容，取消后将恢复为已保存译文。',
        confirmText: '放弃修改',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok) return;
    }
    setEditingMinutesTrans(false);
    setMinutesTransBaseline('');
  };

  const reloadMinutesTranslation = async () => {
    if (minutesTransDirty) {
      const ok = await confirm({
        title: `放弃译文草稿并载入 v${minutes?.current_version ?? 0}？`,
        message: '当前译文草稿基于旧版本，载入最新译文会丢弃尚未保存的修改。',
        confirmText: '放弃并载入',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok) return;
    }
    const latest = minutes?.translated_markdown || '';
    setMinutesTransDraft(latest);
    setMinutesTransBaseline(latest);
    setMinutesTransBaseVersion(minutes?.current_version ?? 0);
  };

  const copyText = async (text: string, label: string) => {
    const ok = await copyToClipboard(text);
    notify(ok ? `已复制${label}` : '复制失败，请手动选择复制', ok ? 'success' : 'error');
  };

  return (
    <div className="space-y-4">
      {/* Control Header */}
      <div className="bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="w-8 h-8 rounded-xl bg-indigo-50 text-indigo-600 flex items-center justify-center">
            <Languages className="w-4 h-4" />
          </div>
          <div className="flex items-center gap-2">
            <select
              aria-label="源语言"
              value={sourceLang}
              onChange={(e) => setSourceLang(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-medium text-slate-700"
            >
              <option value="zh">中文 (ZH)</option>
              <option value="en">English (EN)</option>
              <option value="ja">日本語 (JA)</option>
            </select>
            <ArrowRight className="w-3.5 h-3.5 text-slate-400" />
            <select
              aria-label="目标语言"
              value={targetLang}
              onChange={(e) => setTargetLang(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-medium text-slate-700"
            >
              <option value="en">English (EN)</option>
              <option value="zh">中文 (ZH)</option>
              <option value="ja">日本語 (JA)</option>
            </select>
          </div>

          <div className="inline-flex rounded-lg border border-slate-200 p-0.5 bg-slate-50 ml-1">
            <button
              onClick={() => setViewMode('transcripts')}
              className={`px-3 py-1 rounded-md text-xs font-medium inline-flex items-center gap-1.5 transition-all ${
                viewMode === 'transcripts'
                  ? 'bg-white text-indigo-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <MessageSquare className="w-3.5 h-3.5" />
              同传对照 ({translatedCount}/{segments.length})
            </button>
            <button
              onClick={() => setViewMode('minutes')}
              className={`px-3 py-1 rounded-md text-xs font-medium inline-flex items-center gap-1.5 transition-all ${
                viewMode === 'minutes'
                  ? 'bg-white text-indigo-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <FileText className="w-3.5 h-3.5" />
              纪要全文双语
            </button>
          </div>

          {viewMode === 'minutes' && !editingMinutesTrans && (
            <button
              type="button"
              onClick={() => setRenderMarkdown((v) => !v)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-600 inline-flex items-center gap-1.5"
            >
              {renderMarkdown ? <Code2 className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
              {renderMarkdown ? '查看源码' : '渲染排版'}
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={onOpenLiveCaption}
            className="h-9 px-3.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-all"
          >
            <Maximize2 className="w-3.5 h-3.5 text-indigo-300" />
            同传大屏
          </button>

          <button
            onClick={() => void handleTranslate()}
            disabled={
              translating ||
              sourceLang === targetLang ||
              (segments.length === 0 && !minutes) ||
              editingSegId !== null ||
              editingMinutesTrans
            }
            className="h-9 px-4 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white text-xs font-medium inline-flex items-center gap-2 shadow-sm transition-all disabled:opacity-50"
          >
            {translating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            AI 双语翻译与润色
          </button>
        </div>
      </div>

      <p className="text-xs text-slate-600">
        {hasTranslation && targetLang !== savedTarget && (
          <span className="block text-amber-800">下方仍为已保存的 {targetLabel} 译文，重新翻译成功后才会更新。</span>
        )}
        {sourceLang === targetLang
          ? '请选择不同的源语言和目标语言。'
          : '机器译文请对照原文核对人名、金额和日期，点击译文右上角「校对译文」可直接人工修订保存。标有「词表参考」的内容只做了词语替换。'}
      </p>

      {/* Transcripts Bilingual Cards */}
      {viewMode === 'transcripts' ? (
        <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
          <div className="grid grid-cols-12 px-4 py-2.5 bg-slate-50 border-b border-slate-200/80 text-xs font-semibold text-slate-600">
            <div className="col-span-6">原文 / 整理文本（{LANG_LABELS[sourceLang] || sourceLang}）</div>
            <div className="col-span-6 pl-4 border-l border-slate-200">
              AI 同传译文与术语润色（{targetLabel}）
            </div>
          </div>

          <div className="divide-y divide-slate-100 max-h-[560px] overflow-y-auto">
            {segments.length === 0 ? (
              <div className="py-14 text-center text-slate-400 text-sm">
                暂无转写内容，请先在「转写与实时输入」中添加发言
              </div>
            ) : (
              segments.map((seg) => {
                const spColor = getSpeakerColor(seg.speaker_name || '未知');
                const isEditing = editingSegId === seg.id;
                return (
                  <div
                    key={seg.id}
                    className="grid grid-cols-1 md:grid-cols-12 hover:bg-slate-50/60 transition-colors"
                  >
                    <div className="md:col-span-6 p-4">
                      <div className="flex items-center gap-2 mb-1.5">
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-mono text-[11px]">
                          <Clock className="w-2.5 h-2.5 text-slate-400" />
                          {formatSeconds(seg.start_time)}
                        </span>
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-medium border ${spColor.bg} ${spColor.text} ${spColor.border}`}
                        >
                          {seg.speaker_name}
                        </span>
                      </div>
                      <p className="text-sm text-slate-800 leading-relaxed">
                        {seg.cleaned_text || seg.text}
                      </p>
                    </div>

                    <div className="md:col-span-6 p-4 md:border-l border-t md:border-t-0 border-slate-100 bg-indigo-50/15">
                      <div className="flex items-center justify-between mb-1.5">
                        <span className="text-[11px] font-medium text-indigo-600">
                          {targetLabel}
                        </span>
                        <div className="flex items-center gap-1">
                          {!isEditing && (
                            <button
                              type="button"
                              onClick={() => {
                                setEditingSegId(seg.id);
                                const baseline = seg.translated_text || '';
                                setSegTransDraft(baseline);
                                setSegTransBaseline(baseline);
                              }}
                              className="text-slate-400 hover:text-indigo-600 px-1.5 py-0.5 rounded inline-flex items-center gap-1 text-[11px]"
                              title="人工校对译文"
                            >
                              <Pencil className="w-3 h-3" />
                              校对译文
                            </button>
                          )}
                          {seg.translated_text && !isEditing && (
                            <button
                              type="button"
                              onClick={() => void copyText(seg.translated_text || '', '译文')}
                              className="text-slate-400 hover:text-indigo-600 p-1 rounded"
                              title="复制译文"
                            >
                              <Copy className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      </div>
                      {isEditing ? (
                        <div className="space-y-2">
                          <textarea
                            rows={2}
                            aria-label="编辑译文"
                            value={segTransDraft}
                            onChange={(e) => setSegTransDraft(e.target.value)}
                            placeholder="输入人工校对后的准确译文..."
                            className="w-full p-2 rounded-lg border border-indigo-300 bg-white text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                          />
                          <div className="flex justify-end gap-1.5">
                            <button
                              type="button"
                              onClick={() => void cancelSegEdit()}
                              className="px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-xs text-slate-600 hover:bg-slate-50 inline-flex items-center gap-1"
                            >
                              <X className="w-3 h-3" /> 取消
                            </button>
                            <button
                              type="button"
                              disabled={savingSegTrans}
                              onClick={() => void handleSaveSegTranslation(seg)}
                              className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1 disabled:opacity-50"
                            >
                              {savingSegTrans ? <Loader2 className="w-3 h-3 animate-spin" /> : <Check className="w-3 h-3" />}
                              保存译文
                            </button>
                          </div>
                        </div>
                      ) : seg.translated_text ? (
                        <p className="text-sm text-slate-700 leading-relaxed">{seg.translated_text}</p>
                      ) : (
                        <p className="text-xs text-slate-400 italic">
                          尚未翻译，点击右上角「AI 双语翻译与润色」生成参考译文，或点击「校对译文」手动录入
                        </p>
                      )}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      ) : (
        /* Minutes Bilingual Side-by-Side */
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft flex flex-col overflow-hidden">
            <div className="px-4 py-3 bg-slate-50 border-b border-slate-200/80 flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-700">
                纪要原文（v{minutes?.current_version ?? 0}）
              </span>
              {minutes?.markdown_content && (
                <button
                  onClick={() => void copyText(minutes.markdown_content, '纪要原文')}
                  className="text-xs text-slate-500 hover:text-indigo-600 inline-flex items-center gap-1"
                >
                  <Copy className="w-3 h-3" /> 复制
                </button>
              )}
            </div>
            <div className="p-4 max-h-[540px] overflow-y-auto">
              {minutes?.markdown_content ? (
                renderMarkdown ? (
                  <MarkdownRenderer content={minutes.markdown_content} />
                ) : (
                  <pre className="whitespace-pre-wrap font-mono text-xs text-slate-800 leading-relaxed">
                    {minutes.markdown_content}
                  </pre>
                )
              ) : (
                <div className="py-12 text-center text-xs text-slate-400">
                  尚未生成会议纪要，请点击顶部「一键运行全流程纪要 Agent」
                </div>
              )}
            </div>
          </div>

          <div className="bg-white rounded-2xl border border-indigo-200/80 shadow-soft flex flex-col overflow-hidden">
            <div className="px-4 py-3 bg-indigo-50/60 border-b border-indigo-100 flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-indigo-800">
                纪要双语译文（{targetLabel}）
              </span>
              <div className="flex items-center gap-2">
                {minutes && !editingMinutesTrans && (
                  <button
                    type="button"
                    onClick={() => {
                      const baseline = minutes.translated_markdown || '';
                      setMinutesTransDraft(baseline);
                      setMinutesTransBaseline(baseline);
                      setMinutesTransBaseVersion(minutes.current_version ?? 0);
                      setEditingMinutesTrans(true);
                    }}
                    className="text-xs text-indigo-700 hover:text-indigo-900 inline-flex items-center gap-1 font-medium"
                  >
                    <Pencil className="w-3 h-3" /> 编辑纪要译文
                  </button>
                )}
                {minutes?.translated_markdown && !editingMinutesTrans && (
                  <button
                    onClick={() => void copyText(minutes.translated_markdown || '', '纪要译文')}
                    className="text-xs text-indigo-600 hover:text-indigo-800 inline-flex items-center gap-1"
                  >
                    <Copy className="w-3 h-3" /> 复制
                  </button>
                )}
              </div>
            </div>
            <div className="p-4 max-h-[540px] overflow-y-auto">
              {editingMinutesTrans ? (
                <div className="space-y-2.5">
                  {hasMinutesTransConflict && (
                    <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-800 flex flex-wrap items-center justify-between gap-2">
                      <span>
                        译文草稿基于 v{minutesTransBaseVersion}，当前纪要已更新至 v{minutes?.current_version ?? 0}。请先载入最新译文。
                      </span>
                      <button
                        type="button"
                        onClick={() => void reloadMinutesTranslation()}
                        className="h-8 px-3 rounded-lg border border-amber-300 bg-white hover:bg-amber-100 font-medium text-amber-800"
                      >
                        放弃译文草稿并载入 v{minutes?.current_version ?? 0}
                      </button>
                    </div>
                  )}
                  <textarea
                    rows={16}
                    aria-label="编辑纪要译文"
                    value={minutesTransDraft}
                    onChange={(e) => setMinutesTransDraft(e.target.value)}
                    placeholder="编辑完整的 Markdown 双语纪要译文..."
                    className="w-full p-3 rounded-xl border border-indigo-300 font-mono text-xs leading-relaxed text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                  />
                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => void cancelMinutesTrans()}
                      className="h-8 px-3 rounded-lg border border-slate-200 bg-white text-xs text-slate-600 hover:bg-slate-50"
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      disabled={savingMinutesTrans || hasMinutesTransConflict}
                      onClick={() => void handleSaveMinutesTranslation()}
                      className="h-8 px-3.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                    >
                      {savingMinutesTrans ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                      保存纪要译文
                    </button>
                  </div>
                </div>
              ) : minutes?.translated_markdown ? (
                renderMarkdown ? (
                  <MarkdownRenderer content={minutes.translated_markdown} />
                ) : (
                  <pre className="whitespace-pre-wrap font-mono text-xs text-slate-800 leading-relaxed">
                    {minutes.translated_markdown}
                  </pre>
                )
              ) : (
                <div className="py-12 text-center text-xs text-slate-400">
                  尚未生成纪要双语译文，点击上方「AI 双语翻译与润色」即可一键翻译纪要全文
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

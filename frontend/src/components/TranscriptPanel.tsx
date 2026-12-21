import React, { useEffect, useMemo, useState } from 'react';
import {
  Search,
  Download,
  Sparkles,
  SpellCheck,
  Pencil,
  Trash2,
  Check,
  X,
  Loader2,
  ArrowRight,
  Clock,
  FileText,
  BarChart3,
  Play,
} from 'lucide-react';
import { api } from '../api/client';
import type { TerminologyDiff, TranscriptSegment, TranscriptStats } from '../types';
import { formatSeconds, getSpeakerColor } from '../utils/format';
import { downloadFromUrl } from '../utils/desktop';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface TranscriptPanelProps {
  meetingId: number;
  segments: TranscriptSegment[];
  hasAudio?: boolean;
  onSeekAudio?: (seconds: number) => void;
  onRefresh: () => Promise<void>;
}

const SOURCE_LABELS: Record<string, string> = {
  audio: '录音转写',
  asr: 'ASR 转写',
  whisper: 'Whisper',
  local_asr: '旧版模拟台词 · 请核对',
  realtime: '实时输入',
  websocket: 'WS 实时',
  web_speech: '语音听写',
  simulate: '模拟同传',
  simulated: '模拟同传',
  import: '批量导入',
  text_import: '批量导入',
  seed: '示例转写',
};

export const TranscriptPanel: React.FC<TranscriptPanelProps> = ({
  meetingId,
  segments,
  hasAudio = false,
  onSeekAudio,
  onRefresh,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const [keyword, setKeyword] = useState('');
  const [speakerFilter, setSpeakerFilter] = useState('all');
  const [showCompare, setShowCompare] = useState(true);
  const [stats, setStats] = useState<TranscriptStats | null>(null);
  const [exportingFmt, setExportingFmt] = useState<string | null>(null);

  const [organizing, setOrganizing] = useState(false);
  const [correcting, setCorrecting] = useState(false);
  const [termDiffs, setTermDiffs] = useState<TerminologyDiff[]>([]);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [editSpeaker, setEditSpeaker] = useState('');
  const [editText, setEditText] = useState('');
  const [editCleaned, setEditCleaned] = useState('');
  const [savingEdit, setSavingEdit] = useState(false);

  const statsSignature = useMemo(
    () =>
      segments
        .map((s) => `${s.id}:${s.speaker_name}:${s.cleaned_text || s.text}:${s.start_time}:${s.end_time}`)
        .join('|'),
    [segments]
  );

  useEffect(() => {
    let cancelled = false;
    api
      .getTranscriptStats(meetingId)
      .then((res) => {
        if (!cancelled) setStats(res);
      })
      .catch(() => {
        if (!cancelled) setStats(null);
      });
    return () => {
      cancelled = true;
    };
  }, [meetingId, statsSignature]);

  const speakers = useMemo(
    () => Array.from(new Set(segments.map((s) => s.speaker_name).filter(Boolean))),
    [segments]
  );

  const filtered = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return segments.filter((seg) => {
      if (speakerFilter !== 'all' && seg.speaker_name !== speakerFilter) return false;
      if (!kw) return true;
      return (
        seg.text.toLowerCase().includes(kw) ||
        (seg.cleaned_text || '').toLowerCase().includes(kw) ||
        seg.speaker_name.toLowerCase().includes(kw)
      );
    });
  }, [segments, keyword, speakerFilter]);

  const hasCleaned = useMemo(() => segments.some((s) => s.cleaned_text && s.cleaned_text !== s.text), [segments]);

  const handleOrganize = async () => {
    setOrganizing(true);
    try {
      const res = await api.organizeTranscript(meetingId);
      await onRefresh();
      setShowCompare(true);
      notify(res.summary || '已完成转写口语整理与标点修复', 'success');
    } catch (err) {
      notify(`转写整理失败：${(err as Error).message}`, 'error');
    } finally {
      setOrganizing(false);
    }
  };

  const handleCorrectTerminology = async () => {
    setCorrecting(true);
    try {
      const res = await api.correctTerminology(meetingId);
      const diffs = res.corrections || res.diffs || [];
      setTermDiffs(diffs);
      await onRefresh();
      setShowCompare(true);
      notify(
        res.summary ||
          (diffs.length > 0
            ? `术语修正完成，共纠正 ${diffs.length} 处专有名词`
            : '术语核查完成，当前转写未发现待纠正的术语误识别'),
        'success'
      );
    } catch (err) {
      notify(`术语修正失败：${(err as Error).message}`, 'error');
    } finally {
      setCorrecting(false);
    }
  };

  const startEdit = (seg: TranscriptSegment) => {
    setEditingId(seg.id);
    setEditSpeaker(seg.speaker_name);
    setEditText(seg.text);
    setEditCleaned(seg.cleaned_text || '');
  };

  const saveEdit = async (seg: TranscriptSegment) => {
    setSavingEdit(true);
    try {
      const text = editText.trim() || seg.text;
      let cleaned = editCleaned.trim() || null;
      if (text !== seg.text && cleaned && cleaned === seg.cleaned_text) {
        const ok = await confirm({
          title: '用新原文替换旧整理句？',
          message: '原转写已修改，整理句还保留着之前的内容。确认后会清除旧整理句，字幕和导出将使用新原文。也可以返回同时修改整理句。',
          confirmText: '使用新原文',
          cancelText: '返回校对',
          tone: 'warning',
        });
        if (!ok) return;
        cleaned = null;
      }
      const updated = await api.updateTranscript(meetingId, seg.id, {
        speaker_name: editSpeaker.trim() || seg.speaker_name,
        text,
        cleaned_text: cleaned,
      });
      setEditingId(null);
      await onRefresh();
      notify(seg.translated_text && !updated.translated_text
        ? '转写已更新，旧译文已清除。请到「双语翻译与同传」重新翻译。'
        : '转写片段已更新', 'success');
    } catch (err) {
      notify(`保存失败：${(err as Error).message}`, 'error');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDelete = async (seg: TranscriptSegment) => {
    const ok = await confirm({
      title: '删除转写片段',
      message: `确定删除 #${seg.seq_no}（${seg.speaker_name}）的转写片段吗？此操作无法撤销。`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteTranscript(meetingId, seg.id);
      await onRefresh();
      notify('已删除该转写片段', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  const handleExport = async (fmt: 'srt' | 'txt' | 'json') => {
    setExportingFmt(fmt);
    try {
      const filename = `meeting_${meetingId}_transcript.${fmt}`;
      const res = await downloadFromUrl(api.getTranscriptExportUrl(meetingId, fmt), filename);
      if (res.cancelled) return;
      if (res.ok) {
        notify(
          res.path ? `已导出 ${fmt.toUpperCase()} 至：${res.path}` : `已导出 ${filename}`,
          'success'
        );
      } else {
        notify(res.error || '导出失败', 'error');
      }
    } finally {
      setExportingFmt(null);
    }
  };

  return (
    <div className="space-y-4">
      {/* Speaker Duration Distribution & Interaction Stats Bar */}
      {stats && stats.speakers && stats.speakers.length > 0 && (
        <div className="bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="font-semibold text-slate-800 flex items-center gap-1.5">
              <BarChart3 className="w-4 h-4 text-indigo-600" />
              发言人时长占比与互动统计
              <span className="text-[11px] font-normal text-slate-400">（点击任意发言人即可一键过滤）</span>
            </div>
            <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-500 font-mono">
              <span>总片段 {stats.total_segments}</span>
              <span>总时长 {formatSeconds(stats.total_duration_sec)}</span>
              <span>总字数 {stats.total_chars}</span>
              <span>平均置信度 {Math.round((stats.avg_confidence || 0) * 100)}%</span>
            </div>
          </div>

          {/* Stacked Proportion Bar */}
          <div className="h-2.5 w-full rounded-full overflow-hidden bg-slate-100 flex">
            {stats.speakers.map((sp) => {
              const color = getSpeakerColor(sp.speaker_name);
              const pct = Math.max(2, Math.round((sp.duration_ratio || 0) * 100));
              const isSelected = speakerFilter === sp.speaker_name;
              return (
                <button
                  key={sp.speaker_name}
                  type="button"
                  onClick={() =>
                    setSpeakerFilter((cur) => (cur === sp.speaker_name ? 'all' : sp.speaker_name))
                  }
                  style={{ width: `${pct}%` }}
                  title={`${sp.speaker_name}: ${pct}% (${formatSeconds(sp.duration_sec)})`}
                  className={`${color.dot} h-full transition-opacity hover:opacity-100 ${
                    speakerFilter !== 'all' && !isSelected ? 'opacity-30' : 'opacity-90'
                  }`}
                />
              );
            })}
          </div>

          {/* Speaker Pill Cards */}
          <div className="flex flex-wrap items-center gap-2">
            {stats.speakers.map((sp) => {
              const color = getSpeakerColor(sp.speaker_name);
              const active = speakerFilter === sp.speaker_name;
              const pct = Math.round((sp.duration_ratio || 0) * 100);
              return (
                <button
                  key={sp.speaker_name}
                  type="button"
                  onClick={() =>
                    setSpeakerFilter((cur) => (cur === sp.speaker_name ? 'all' : sp.speaker_name))
                  }
                  className={`px-2.5 py-1.5 rounded-xl border text-[11px] inline-flex items-center gap-2 transition-all ${
                    active
                      ? `${color.bg} ${color.border} ${color.text} ring-2 ring-indigo-500/20 font-semibold`
                      : 'bg-slate-50/80 border-slate-200/80 text-slate-700 hover:bg-white'
                  }`}
                >
                  <span className={`w-2 h-2 rounded-full shrink-0 ${color.dot}`} />
                  <span className="font-medium">{sp.speaker_name}</span>
                  <span className="font-mono text-slate-500">
                    {pct}% · {sp.segment_count}句 · {formatSeconds(sp.duration_sec)} · {Math.round(sp.words_per_min || 0)}字/分
                  </span>
                </button>
              );
            })}
            {speakerFilter !== 'all' && (
              <button
                type="button"
                onClick={() => setSpeakerFilter('all')}
                className="px-2 py-1 rounded-lg text-[11px] text-indigo-600 hover:bg-indigo-50 font-medium"
              >
                显示全部
              </button>
            )}
          </div>
        </div>
      )}

      {/* Main Transcript Card */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        {/* Toolbar */}
        <div className="p-4 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="检索发言内容或说话人..."
                className="h-8 pl-8 pr-3 w-52 rounded-lg border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
              />
            </div>

            <select
              value={speakerFilter}
              onChange={(e) => setSpeakerFilter(e.target.value)}
              className="h-8 px-2.5 rounded-lg border border-slate-200 bg-white text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
            >
              <option value="all">全部说话人 ({speakers.length})</option>
              {speakers.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>

            {hasCleaned && (
              <button
                onClick={() => setShowCompare((v) => !v)}
                className={`h-8 px-2.5 rounded-lg border text-xs font-medium transition-colors ${
                  showCompare
                    ? 'bg-indigo-50 border-indigo-200 text-indigo-700'
                    : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                {showCompare ? '原句 / 整理对比：开' : '原句 / 整理对比：关'}
              </button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              onClick={handleOrganize}
              disabled={organizing || segments.length === 0}
              className="h-8 px-3 rounded-lg bg-violet-50 hover:bg-violet-100 text-violet-700 border border-violet-200 text-xs font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
            >
              {organizing ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
              转写整理
            </button>

            <button
              onClick={handleCorrectTerminology}
              disabled={correcting || segments.length === 0}
              className="h-8 px-3 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-700 border border-emerald-200 text-xs font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
            >
              {correcting ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <SpellCheck className="w-3.5 h-3.5" />}
              术语修正
            </button>

            <div className="h-4 w-px bg-slate-200 mx-0.5 hidden sm:block" />

            <div className="inline-flex items-center rounded-lg border border-slate-200 overflow-hidden bg-slate-50">
              {(['srt', 'txt', 'json'] as const).map((fmt) => (
                <button
                  key={fmt}
                  type="button"
                  onClick={() => void handleExport(fmt)}
                  disabled={exportingFmt === fmt || segments.length === 0}
                  className="px-2.5 h-8 inline-flex items-center gap-1 text-xs font-medium text-slate-600 hover:bg-white hover:text-indigo-600 border-r last:border-r-0 border-slate-200 transition-colors disabled:opacity-50"
                >
                  {exportingFmt === fmt ? (
                    <Loader2 className="w-3 h-3 animate-spin" />
                  ) : (
                    <Download className="w-3 h-3" />
                  )}
                  {fmt.toUpperCase()}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Terminology Diff Highlight Banner */}
        {termDiffs.length > 0 && (
          <div className="px-4 py-3 bg-emerald-50/70 border-b border-emerald-100">
            <div className="flex items-center justify-between mb-2">
              <div className="text-xs font-semibold text-emerald-900 flex items-center gap-1.5">
                <SpellCheck className="w-3.5 h-3.5 text-emerald-600" />
                术语智能纠偏对比（共修正 {termDiffs.length} 处）
              </div>
              <button
                onClick={() => setTermDiffs([])}
                className="text-xs text-emerald-700 hover:text-emerald-900"
              >
                收起
              </button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              {termDiffs.map((d, i) => {
                const beforeText = d.matched_alias || d.before || d.original || '';
                const afterText = d.source_term || d.term || d.after || d.corrected || '';
                return (
                  <div
                    key={i}
                    className="bg-white rounded-lg px-3 py-2 border border-emerald-200/80 text-xs flex items-center gap-2 flex-wrap"
                  >
                    {d.seq_no != null && (
                      <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-mono text-[10px]">
                        #{d.seq_no}
                      </span>
                    )}
                    <span className="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 line-through">
                      {beforeText}
                    </span>
                    <ArrowRight className="w-3 h-3 text-slate-400 shrink-0" />
                    <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 font-semibold">
                      {afterText}
                    </span>
                    {d.target_term && (
                      <span className="text-[11px] text-slate-500">({d.target_term})</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Transcript Timeline List */}
        <div className="divide-y divide-slate-100 max-h-[520px] overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="py-16 text-center text-slate-400">
              <FileText className="w-9 h-9 mx-auto mb-2 text-slate-300" />
              <p className="text-sm font-medium text-slate-600">暂无匹配的转写片段</p>
              <p className="text-xs mt-1">可上传会议录音、批量导入文本稿，或点击“一键模拟实时同传流”</p>
            </div>
          ) : (
            filtered.map((seg) => {
              const spColor = getSpeakerColor(seg.speaker_name || '未知');
              const isEditing = editingId === seg.id;
              const hasDiff = Boolean(seg.cleaned_text && seg.cleaned_text.trim() !== seg.text.trim());

              return (
                <div
                  key={seg.id}
                  className="px-4 py-3 hover:bg-slate-50/70 transition-colors group"
                >
                  <div className="flex items-start gap-3">
                    {/* Timestamp & Seq */}
                    <div className="shrink-0 pt-0.5 flex flex-col items-end gap-1 w-20">
                      {onSeekAudio ? (
                        <button
                          type="button"
                          onClick={() => onSeekAudio(seg.start_time)}
                          title={
                            hasAudio
                              ? `点击跳转到 ${formatSeconds(seg.start_time)} 播放录音`
                              : '上传录音后可点击时间戳联动播放'
                          }
                          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-mono text-[11px] font-medium transition-colors ${
                            hasAudio
                              ? 'bg-indigo-50 text-indigo-700 hover:bg-indigo-600 hover:text-white cursor-pointer'
                              : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                          }`}
                        >
                          {hasAudio ? (
                            <Play className="w-2.5 h-2.5 fill-current" />
                          ) : (
                            <Clock className="w-2.5 h-2.5 text-slate-400" />
                          )}
                          {formatSeconds(seg.start_time)}
                        </button>
                      ) : (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 font-mono text-[11px] font-medium">
                          <Clock className="w-2.5 h-2.5 text-slate-400" />
                          {formatSeconds(seg.start_time)}
                        </span>
                      )}
                      <span className="text-[10px] text-slate-400 font-mono">
                        #{seg.seq_no} · {formatSeconds(seg.end_time)}
                      </span>
                    </div>

                    {/* Main Body */}
                    <div className="flex-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2 mb-1">
                        <span
                          className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium border ${spColor.bg} ${spColor.text} ${spColor.border}`}
                        >
                          <span className={`w-1.5 h-1.5 rounded-full ${spColor.dot}`} />
                          {seg.speaker_name}
                        </span>
                        {seg.source && (
                          <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-500 text-[10px]">
                            {SOURCE_LABELS[seg.source] || seg.source}
                          </span>
                        )}
                        {seg.source === 'whisper' && seg.confidence != null && seg.confidence > 0 && (
                          <span className="text-[10px] text-slate-400 font-mono">
                            识别评分 {Math.round(seg.confidence * 100)}%
                          </span>
                        )}
                      </div>

                      {isEditing ? (
                        <div className="space-y-2 mt-2 bg-slate-50 p-3 rounded-xl border border-indigo-200">
                          <div className="flex items-center gap-2">
                            <label className="text-xs text-slate-500 w-14 shrink-0">说话人</label>
                            <input
                              type="text"
                              value={editSpeaker}
                              onChange={(e) => setEditSpeaker(e.target.value)}
                              className="h-8 px-2.5 rounded-lg border border-slate-200 bg-white text-xs flex-1"
                            />
                          </div>
                          <div className="flex items-start gap-2">
                            <label className="text-xs text-slate-500 w-14 shrink-0 pt-1.5">原转写</label>
                            <textarea
                              rows={2}
                              aria-label="原转写"
                              value={editText}
                              onChange={(e) => setEditText(e.target.value)}
                              className="p-2 rounded-lg border border-slate-200 bg-white text-xs flex-1"
                            />
                          </div>
                          <div className="flex items-start gap-2">
                            <label className="text-xs text-slate-500 w-14 shrink-0 pt-1.5">整理句</label>
                            <textarea
                              rows={2}
                              aria-label="整理句"
                              value={editCleaned}
                              onChange={(e) => setEditCleaned(e.target.value)}
                              placeholder="留空则使用原文"
                              className="p-2 rounded-lg border border-slate-200 bg-white text-xs flex-1"
                            />
                          </div>
                          <div className="flex justify-end gap-2">
                            <button
                              onClick={() => setEditingId(null)}
                              className="px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-xs text-slate-600 hover:bg-slate-50 inline-flex items-center gap-1"
                            >
                              <X className="w-3 h-3" /> 取消
                            </button>
                            <button
                              onClick={() => saveEdit(seg)}
                              disabled={savingEdit}
                              className="px-2.5 py-1 rounded-lg bg-indigo-600 text-white text-xs hover:bg-indigo-700 inline-flex items-center gap-1"
                            >
                              {savingEdit ? <Loader2 className="w-3 h-3 animate-spin" /> : <Check className="w-3 h-3" />}
                              保存校对
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="space-y-1.5">
                          {showCompare && hasDiff ? (
                            <div className="grid grid-cols-1 xl:grid-cols-2 gap-2 mt-1">
                              <div className="rounded-lg bg-slate-50 px-3 py-2 border border-slate-200/70">
                                <div className="text-[10px] font-medium text-slate-400 mb-0.5">原始转写</div>
                                <p className="text-xs text-slate-600 leading-relaxed">{seg.text}</p>
                              </div>
                              <div className="rounded-lg bg-indigo-50/40 px-3 py-2 border border-indigo-200/60">
                                <div className="text-[10px] font-medium text-indigo-600 mb-0.5">整理 / 术语修正后</div>
                                <p className="text-xs text-slate-800 leading-relaxed font-medium">
                                  {seg.cleaned_text}
                                </p>
                              </div>
                            </div>
                          ) : (
                            <p className="text-sm text-slate-800 leading-relaxed">
                              {seg.cleaned_text || seg.text}
                            </p>
                          )}
                        </div>
                      )}
                    </div>

                    {/* Row Actions */}
                    {!isEditing && (
                      <div className="shrink-0 flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
                        <button
                          onClick={() => startEdit(seg)}
                          className="p-1.5 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-indigo-50"
                          title="行内校对编辑"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => void handleDelete(seg)}
                          className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                          title="删除片段"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
};

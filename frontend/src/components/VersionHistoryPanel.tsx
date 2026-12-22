import React, { useEffect, useMemo, useState } from 'react';
import {
  History,
  GitCompare,
  RotateCcw,
  Eye,
  Clock,
  User,
  FileText,
  Loader2,
  CheckCircle2,
  AlertTriangle,
  ListChecks,
} from 'lucide-react';
import { api } from '../api/client';
import type { MinutesDocument, MinutesVersion, MinutesVersionDiff } from '../types';
import { formatDateTime } from '../utils/format';
import { MarkdownRenderer } from './MarkdownRenderer';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface VersionHistoryPanelProps {
  meetingId: number;
  minutes: MinutesDocument | null;
  versions: MinutesVersion[];
  writingDisabled?: boolean;
  onRefresh: (updated: MinutesDocument, full?: boolean) => Promise<void>;
  onWriteError?: (message: string, error: unknown) => void | Promise<void>;
}

interface ParsedSection {
  title?: string;
  timestamp?: string;
  summary?: string;
  points?: string[];
}

interface ParsedDecision {
  decision?: string;
  owner?: string;
}

interface ParsedRisk {
  risk?: string;
  severity?: string;
  mitigation?: string;
}

function safeParseArray<T>(raw?: unknown): T[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw as T[];
  if (typeof raw !== 'string') return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

export const VersionHistoryPanel: React.FC<VersionHistoryPanelProps> = ({
  meetingId,
  minutes,
  versions,
  writingDisabled = false,
  onRefresh,
  onWriteError,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();

  const sortedVersions = useMemo(
    () => [...versions].sort((a, b) => b.version_number - a.version_number),
    [versions]
  );

  const [selectedVerNo, setSelectedVerNo] = useState<number | null>(null);
  const [rightMode, setRightMode] = useState<'preview' | 'diff'>('preview');
  const [previewFormat, setPreviewFormat] = useState<'structured' | 'markdown'>('structured');
  const [diffV1, setDiffV1] = useState<number>(1);
  const [diffV2, setDiffV2] = useState<number>(1);
  const [diffResult, setDiffResult] = useState<MinutesVersionDiff | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [rollingBack, setRollingBack] = useState<number | null>(null);

  useEffect(() => {
    if (sortedVersions.length === 0) {
      setSelectedVerNo(null);
      return;
    }
    setSelectedVerNo((prev) =>
      prev !== null && sortedVersions.some((v) => v.version_number === prev)
        ? prev
        : sortedVersions[0].version_number
    );
    const asc = [...sortedVersions].reverse();
    if (asc.length >= 2) {
      setDiffV1(asc[asc.length - 2].version_number);
      setDiffV2(asc[asc.length - 1].version_number);
    } else {
      setDiffV1(asc[0].version_number);
      setDiffV2(asc[0].version_number);
    }
  }, [sortedVersions]);

  const selectedVersion = useMemo(
    () => sortedVersions.find((v) => v.version_number === selectedVerNo) || sortedVersions[0] || null,
    [sortedVersions, selectedVerNo]
  );

  const handleCompare = async (v1: number, v2: number) => {
    if (v1 === v2) {
      notify('请选择两个不同的版本号进行对比', 'info');
      return;
    }
    setDiffV1(v1);
    setDiffV2(v2);
    setRightMode('diff');
    setDiffLoading(true);
    try {
      const res = await api.diffMinutesVersions(meetingId, v1, v2);
      setDiffResult(res);
    } catch (err) {
      notify(`获取版本差异失败：${(err as Error).message}`, 'error');
    } finally {
      setDiffLoading(false);
    }
  };

  const handleRollback = async (targetVer: number) => {
    const ok = await confirm({
      title: `回滚到历史版本 v${targetVer}？`,
      message: `系统将保留当前版本记录，并基于 v${targetVer} 快照生成一个新的生效版本。确认继续吗？`,
      confirmText: `确认回滚到 v${targetVer}`,
      tone: 'warning',
    });
    if (!ok) return;
    setRollingBack(targetVer);
    try {
      const updated = await api.rollbackMinutesVersion(
        meetingId,
        targetVer,
        undefined,
        minutes?.current_version
      );
      notify(`已回滚至 v${targetVer}，生成当前生效版本 v${updated.current_version}`, 'success');
      await onRefresh(updated);
      setSelectedVerNo(updated.current_version);
      setRightMode('preview');
    } catch (err) {
      if (onWriteError) {
        await onWriteError(`回滚失败：${(err as Error).message}`, err);
      } else {
        notify(`回滚失败：${(err as Error).message}`, 'error');
      }
    } finally {
      setRollingBack(null);
    }
  };

  if (sortedVersions.length === 0) {
    return (
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft p-12 text-center">
        <History className="w-10 h-10 text-slate-300 mx-auto mb-3" />
        <h3 className="text-sm font-semibold text-slate-800">暂无纪要历史版本</h3>
        <p className="text-xs text-slate-500 mt-1">
          请先在「纪要编辑」中生成或保存一份会议纪要，每次保存都会自动留下不可变版本快照。
        </p>
      </div>
    );
  }

  const parsedSections = safeParseArray<ParsedSection>(selectedVersion?.sections_json);
  const parsedDecisions = safeParseArray<ParsedDecision>(selectedVersion?.decisions_json);
  const parsedRisks = safeParseArray<ParsedRisk>(selectedVersion?.risks_json);

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
      {/* Left: Version Timeline & Compare Selector */}
      <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        <div className="px-4 py-3.5 border-b border-slate-100 flex items-center justify-between">
          <div className="text-xs font-semibold text-slate-900 flex items-center gap-1.5">
            <History className="w-4 h-4 text-indigo-600" />
            纪要版本时间线 ({sortedVersions.length})
          </div>
          {minutes && (
            <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-mono text-[11px] font-semibold">
              当前 v{minutes.current_version}
            </span>
          )}
        </div>

        {sortedVersions.length >= 2 && (
          <div className="p-3 bg-slate-50/90 border-b border-slate-100 space-y-2">
            <div className="text-[11px] font-medium text-slate-600">任意双版本 Diff 对比</div>
            <div className="flex items-center gap-2 text-xs">
              <select
                aria-label="对比源版本"
                value={diffV1}
                onChange={(e) => setDiffV1(Number(e.target.value))}
                className="h-8 px-2 rounded-lg border border-slate-200 bg-white font-mono text-xs flex-1"
              >
                {sortedVersions.map((v) => (
                  <option key={v.id} value={v.version_number}>
                    v{v.version_number}
                  </option>
                ))}
              </select>
              <span className="text-slate-400">vs</span>
              <select
                aria-label="对比目标版本"
                value={diffV2}
                onChange={(e) => setDiffV2(Number(e.target.value))}
                className="h-8 px-2 rounded-lg border border-slate-200 bg-white font-mono text-xs flex-1"
              >
                {sortedVersions.map((v) => (
                  <option key={v.id} value={v.version_number}>
                    v{v.version_number}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => void handleCompare(diffV1, diffV2)}
                disabled={diffLoading}
                className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1 shrink-0 disabled:opacity-50"
              >
                {diffLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <GitCompare className="w-3.5 h-3.5" />}
                对比
              </button>
            </div>
          </div>
        )}

        <div className="divide-y divide-slate-100 max-h-[640px] overflow-y-auto">
          {sortedVersions.map((ver) => {
            const isCurrent = minutes?.current_version === ver.version_number;
            const isSelected = selectedVersion?.version_number === ver.version_number;
            return (
              <div
                key={ver.id}
                onClick={() => {
                  setSelectedVerNo(ver.version_number);
                  setRightMode('preview');
                }}
                className={`p-3.5 cursor-pointer transition-colors ${
                  isSelected ? 'bg-indigo-50/70 border-l-2 border-l-indigo-600' : 'hover:bg-slate-50/80'
                }`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`px-2 py-0.5 rounded-md font-mono text-[11px] font-semibold ${
                        isCurrent ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-700'
                      }`}
                    >
                      v{ver.version_number}
                    </span>
                    {isCurrent && (
                      <span className="text-[10px] font-semibold text-indigo-700 bg-indigo-100 px-1.5 py-0.5 rounded">
                        当前生效
                      </span>
                    )}
                  </div>
                  <span className="text-[11px] text-slate-400 inline-flex items-center gap-1">
                    <Clock className="w-3 h-3" />
                    {formatDateTime(ver.created_at).slice(5)}
                  </span>
                </div>

                <p className="text-xs text-slate-800 font-medium leading-snug">
                  {ver.change_note || '版本快照'}
                </p>

                <div className="flex items-center justify-between gap-2 mt-2">
                  <span className="text-[11px] text-slate-500 inline-flex items-center gap-1">
                    <User className="w-3 h-3 text-slate-400" />
                    {ver.created_by || 'AI Agent'}
                  </span>
                  <div className="flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedVerNo(ver.version_number);
                        setRightMode('preview');
                      }}
                      className="px-2 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] text-slate-700 inline-flex items-center gap-1"
                    >
                      <Eye className="w-3 h-3" /> 快照
                    </button>
                    {minutes && !isCurrent && (
                      <button
                        type="button"
                        onClick={() => void handleCompare(ver.version_number, minutes.current_version)}
                        className="px-2 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] text-slate-700 inline-flex items-center gap-1"
                      >
                        <GitCompare className="w-3 h-3" /> 对比当前
                      </button>
                    )}
                    {!isCurrent && (
                      <button
                        type="button"
                        disabled={writingDisabled || rollingBack !== null}
                        onClick={() => void handleRollback(ver.version_number)}
                        className="px-2 py-1 rounded-md border border-amber-200 bg-amber-50 hover:bg-amber-100 text-[11px] text-amber-800 font-medium inline-flex items-center gap-1 disabled:opacity-50"
                      >
                        {rollingBack === ver.version_number ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <RotateCcw className="w-3 h-3" />
                        )}
                        回滚
                      </button>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Right: Full Snapshot Preview OR Unified Diff */}
      <div className="lg:col-span-8 bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setRightMode('preview')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
                rightMode === 'preview'
                  ? 'bg-indigo-600 text-white'
                  : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
              }`}
            >
              <Eye className="w-3.5 h-3.5" />
              完整快照预览 {selectedVersion ? `(v${selectedVersion.version_number})` : ''}
            </button>
            <button
              type="button"
              onClick={() => {
                setRightMode('diff');
                if (!diffResult && sortedVersions.length >= 2 && diffV1 !== diffV2) {
                  void handleCompare(diffV1, diffV2);
                }
              }}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
                rightMode === 'diff'
                  ? 'bg-indigo-600 text-white'
                  : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
              }`}
            >
              <GitCompare className="w-3.5 h-3.5" />
              逐行差异对比
            </button>
          </div>

          {rightMode === 'preview' && selectedVersion && (
            <div className="flex items-center gap-2">
              <div className="inline-flex rounded-lg border border-slate-200 p-0.5 bg-slate-50 text-[11px]">
                <button
                  type="button"
                  onClick={() => setPreviewFormat('structured')}
                  className={`px-2.5 py-1 rounded-md font-medium ${
                    previewFormat === 'structured' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  结构化视图
                </button>
                <button
                  type="button"
                  onClick={() => setPreviewFormat('markdown')}
                  className={`px-2.5 py-1 rounded-md font-medium ${
                    previewFormat === 'markdown' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  Markdown 全文
                </button>
              </div>
              {minutes && selectedVersion.version_number !== minutes.current_version && (
                <button
                  type="button"
                  disabled={writingDisabled || rollingBack !== null}
                  onClick={() => void handleRollback(selectedVersion.version_number)}
                  className="h-8 px-3 rounded-lg bg-amber-50 hover:bg-amber-100 border border-amber-200 text-amber-800 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  恢复此版本
                </button>
              )}
            </div>
          )}
        </div>

        <div className="p-5">
          {rightMode === 'preview' && selectedVersion ? (
            <div className="space-y-4">
              <div className="rounded-xl bg-slate-50 border border-slate-200/80 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="space-y-0.5">
                  <div className="font-semibold text-slate-900 flex items-center gap-2">
                    <FileText className="w-4 h-4 text-indigo-600" />
                    {selectedVersion.title}
                  </div>
                  <div className="text-[11px] text-slate-500">
                    修订说明：{selectedVersion.change_note || '版本快照'} · 修改人：{selectedVersion.created_by || 'AI Agent'} · 时间：{formatDateTime(selectedVersion.created_at)}
                  </div>
                </div>
                <span className="px-2.5 py-1 rounded-lg bg-indigo-100 text-indigo-700 font-mono font-semibold text-xs">
                  v{selectedVersion.version_number}
                </span>
              </div>

              {previewFormat === 'markdown' ? (
                <div className="prose prose-sm max-w-none rounded-xl border border-slate-200/80 p-5 bg-white">
                  <MarkdownRenderer content={selectedVersion.markdown_content || '_该版本暂无 Markdown 正文_'} />
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="rounded-xl border border-slate-200/80 p-4">
                    <div className="text-xs font-semibold text-slate-800 mb-1.5">执行摘要</div>
                    <p className="text-xs text-slate-700 leading-relaxed whitespace-pre-wrap">
                      {selectedVersion.summary || '暂无摘要'}
                    </p>
                  </div>

                  {parsedSections.length > 0 && (
                    <div className="rounded-xl border border-slate-200/80 p-4 space-y-3">
                      <div className="text-xs font-semibold text-slate-800 flex items-center gap-1.5">
                        <ListChecks className="w-3.5 h-3.5 text-indigo-600" />
                        核心议题与章节要点 ({parsedSections.length})
                      </div>
                      {parsedSections.map((sec, idx) => (
                        <div key={idx} className="rounded-lg bg-slate-50/80 border border-slate-100 p-3 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-slate-900">{sec.title || `章节 ${idx + 1}`}</span>
                            {sec.timestamp && (
                              <span className="text-[11px] font-mono text-slate-400">{sec.timestamp}</span>
                            )}
                          </div>
                          {sec.summary && <p className="text-xs text-slate-600">{sec.summary}</p>}
                          {sec.points && sec.points.length > 0 && (
                            <ul className="list-disc pl-4 space-y-0.5 text-xs text-slate-700">
                              {sec.points.map((pt, pIdx) => (
                                <li key={pIdx}>{pt}</li>
                              ))}
                            </ul>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/30 p-4 space-y-2">
                      <div className="text-xs font-semibold text-emerald-800 flex items-center gap-1.5">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        关键决议 ({parsedDecisions.length})
                      </div>
                      {parsedDecisions.length === 0 ? (
                        <p className="text-xs text-slate-400">该版本无明确决议记录</p>
                      ) : (
                        <ul className="space-y-1.5 text-xs text-slate-700">
                          {parsedDecisions.map((d, i) => (
                            <li key={i} className="leading-snug">
                              {i + 1}. {d.decision || String(d)}
                              {d.owner ? <span className="text-emerald-700 ml-1">（{d.owner}）</span> : null}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>

                    <div className="rounded-xl border border-amber-200/80 bg-amber-50/30 p-4 space-y-2">
                      <div className="text-xs font-semibold text-amber-800 flex items-center gap-1.5">
                        <AlertTriangle className="w-3.5 h-3.5" />
                        风险点与阻塞 ({parsedRisks.length})
                      </div>
                      {parsedRisks.length === 0 ? (
                        <p className="text-xs text-slate-400">该版本无风险点记录</p>
                      ) : (
                        <ul className="space-y-1.5 text-xs text-slate-700">
                          {parsedRisks.map((r, i) => (
                            <li key={i} className="leading-snug">
                              • {r.risk || String(r)}
                              {r.mitigation ? <div className="text-[11px] text-slate-500 pl-3">缓解：{r.mitigation}</div> : null}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {diffLoading ? (
                <div className="py-12 text-center text-xs text-slate-500 flex items-center justify-center gap-2">
                  <Loader2 className="w-4 h-4 animate-spin text-indigo-600" />
                  正在计算 v{diffV1} 与 v{diffV2} 差异...
                </div>
              ) : diffResult ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs bg-slate-50 border border-slate-200/80 rounded-xl px-4 py-2.5">
                    <span className="font-semibold text-slate-800">
                      版本差异：v{diffResult.v1} → v{diffResult.v2}
                    </span>
                    <div className="flex items-center gap-3 font-mono text-[11px]">
                      <span className="text-emerald-700 bg-emerald-50 px-2 py-0.5 rounded">
                        +{diffResult.added_lines} 新增行
                      </span>
                      <span className="text-rose-700 bg-rose-50 px-2 py-0.5 rounded">
                        -{diffResult.removed_lines} 删除行
                      </span>
                    </div>
                  </div>
                  <div className="rounded-xl border border-slate-200 bg-slate-950 text-slate-100 font-mono text-xs overflow-x-auto max-h-[540px] overflow-y-auto p-4 leading-relaxed">
                    {(diffResult.unified_diff || '两个版本内容完全一致。').split('\n').map((line, i) => {
                      let cls = 'text-slate-300';
                      if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) {
                        cls = 'text-sky-400 font-semibold';
                      } else if (line.startsWith('+')) {
                        cls = 'text-emerald-300 bg-emerald-950/60';
                      } else if (line.startsWith('-')) {
                        cls = 'text-rose-300 bg-rose-950/60';
                      }
                      return (
                        <div key={i} className={`px-2 py-0.5 whitespace-pre-wrap break-words ${cls}`}>
                          {line || ' '}
                        </div>
                      );
                    })}
                  </div>
                </>
              ) : (
                <div className="py-12 text-center text-xs text-slate-400">
                  在左侧选择两个不同版本号并点击「对比」查看逐行差异。
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

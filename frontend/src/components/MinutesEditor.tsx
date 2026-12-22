import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  Sparkles,
  Loader2,
  Save,
  Download,
  History,
  GitCompare,
  RotateCcw,
  CheckCircle2,
  AlertTriangle,
  FileText,
  Edit3,
  Eye,
  Mail,
  Cpu,
  Clock,
  ShieldAlert,
  Printer,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Columns2,
  Archive,
  Plus,
  Trash2,
  LayoutGrid,
  X,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  AgentRunLog,
  MeetingTemplate,
  MinutesDecision,
  MinutesDocument,
  MinutesRisk,
  MinutesSection,
  MinutesVersion,
  MinutesVersionDiff,
  QACitation,
  ToolTrace,
} from '../types';
import {
  formatDateTime,
  MINUTES_STATUS_META,
  parseMinutesList,
  parseMinutesSections,
  parseToolTraces,
  RAG_SOURCE_META,
} from '../utils/format';
import { downloadFromUrl, saveTextFile } from '../utils/desktop';
import { MarkdownRenderer } from './MarkdownRenderer';
import { Modal } from './Modal';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

interface MinutesEditorProps {
  meetingId: number;
  meetingTitle: string;
  defaultTemplateId?: number | null;
  templates: MeetingTemplate[];
  minutes: MinutesDocument | null;
  versions: MinutesVersion[];
  runs: AgentRunLog[];
  liveTraces: ToolTrace[];
  ragCitations: QACitation[];
  onRefresh: (updated: MinutesDocument) => Promise<void>;
  onWriteError: (message: string, error: unknown) => Promise<void>;
  onOpenEmailModal: () => void;
  onGenerateComplete?: (traces: ToolTrace[], citations?: QACitation[]) => void;
  onDirtyChange?: (dirty: boolean, discardIfUnchanged?: () => void) => void;
  writingDisabled?: boolean;
  onWritingChange?: (writing: boolean) => void;
}

interface MinutesDraft {
  baseVersion: number;
  title: string;
  summary: string;
  markdown: string;
  status: string;
  changeNote: string;
}

const TOOL_LABELS: Record<string, string> = {
  organize_transcript: '转写口语整理',
  correct_terminology: '专业术语纠偏',
  retrieve_knowledge: '混合 RAG 知识检索',
  generate_minutes: '结构化纪要生成',
  extract_action_items: '行动待办抽取',
  translate_and_polish: '双语翻译润色',
  meeting_sql_agent: 'SQL 数据查询',
};

interface EditableSection {
  title: string;
  timestamp: string;
  summary: string;
  pointsText: string;
}

interface EditableDecision {
  decision: string;
  owner: string;
  timestamp: string;
}

interface EditableRisk {
  risk: string;
  severity: string;
  mitigation: string;
}

function buildMarkdownFromStructured(
  title: string,
  summary: string,
  sections: MinutesSection[],
  decisions: MinutesDecision[],
  risks: MinutesRisk[]
): string {
  const lines: string[] = [`# ${title}`, '', '## 执行摘要', summary || '暂无摘要。', ''];
  if (sections.length > 0) {
    lines.push('## 核心议题与章节要点');
    sections.forEach((sec) => {
      const ts = sec.timestamp ? ` \`(${sec.timestamp})\`` : '';
      lines.push(`### ${sec.title || '议题'}${ts}`);
      if (sec.summary) lines.push(`> ${sec.summary}`);
      (sec.points || []).forEach((pt) => {
        if (pt.trim()) lines.push(`- ${pt.trim()}`);
      });
      lines.push('');
    });
  }
  lines.push('## 关键决议事项');
  if (decisions.length > 0) {
    decisions.forEach((d, idx) => {
      const meta = [d.owner ? `确认人：${d.owner}` : '', d.timestamp ? `时间：${d.timestamp}` : '']
        .filter(Boolean)
        .join('，');
      lines.push(`${idx + 1}. ${d.decision || ''}${meta ? `（${meta}）` : ''}`);
    });
  } else {
    lines.push('- 文字稿中未识别到明确决议。');
  }
  lines.push('');
  lines.push('## 风险点与阻塞项');
  if (risks.length > 0) {
    risks.forEach((r) => {
      const sev = (r.severity || 'medium').toUpperCase();
      const mit = r.mitigation ? ` | 建议措施：${r.mitigation}` : '';
      lines.push(`- **[${sev}]** ${r.risk || ''}${mit}`);
    });
  } else {
    lines.push('- 文字稿中未识别到明确风险。');
  }
  lines.push('');
  return `${lines.join('\n').trim()}\n`;
}

export const MinutesEditor: React.FC<MinutesEditorProps> = ({
  meetingId,
  meetingTitle,
  defaultTemplateId,
  templates,
  minutes,
  versions,
  runs,
  liveTraces,
  ragCitations,
  onRefresh,
  onWriteError,
  onOpenEmailModal,
  onGenerateComplete,
  onDirtyChange,
  writingDisabled,
  onWritingChange,
}) => {
  const { notify: showToast } = useToast();
  const mounted = useRef(false);
  const notify: typeof showToast = (...args) => {
    if (mounted.current) showToast(...args);
  };
  const confirm = useConfirm();
  const reportIframeRef = useRef<HTMLIFrameElement | null>(null);

  const [selectedTemplateId, setSelectedTemplateId] = useState<string>(
    defaultTemplateId ? String(defaultTemplateId) : ''
  );
  const [generating, setGenerating] = useState(false);
  const [mode, setMode] = useState<'structured' | 'markdown'>('structured');
  const [mdPane, setMdPane] = useState<'edit' | 'split' | 'preview'>('split');
  const [exportingMd, setExportingMd] = useState(false);

  // In-app HTML Print Report Preview Modal
  const [reportModalOpen, setReportModalOpen] = useState(false);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportHtml, setReportHtml] = useState('');
  const [savingHtml, setSavingHtml] = useState(false);

  // Collapsible RAG Citations
  const [showRagRefs, setShowRagRefs] = useState(false);
  const [fetchedRefs, setFetchedRefs] = useState<QACitation[]>([]);
  const [loadingRefs, setLoadingRefs] = useState(false);

  // Edit state
  const [draft, setDraft] = useState<MinutesDraft | null>(null);
  const [editorName, setEditorName] = useState('产品经理');
  const [saving, setSaving] = useState(false);
  const [archiving, setArchiving] = useState(false);

  // Visual Structured Card Editor state
  const [structuredEditing, setStructuredEditing] = useState(false);
  const [cardTitle, setCardTitle] = useState('');
  const [cardSummary, setCardSummary] = useState('');
  const [cardStatus, setCardStatus] = useState('draft');
  const [cardSections, setCardSections] = useState<EditableSection[]>([]);
  const [cardDecisions, setCardDecisions] = useState<EditableDecision[]>([]);
  const [cardRisks, setCardRisks] = useState<EditableRisk[]>([]);
  const [cardChangeNote, setCardChangeNote] = useState('');
  const [cardBaseline, setCardBaseline] = useState('');
  const [cardBaseVersion, setCardBaseVersion] = useState(0);

  // Version Diff & Rollback
  const [diffV1, setDiffV1] = useState<number>(1);
  const [diffV2, setDiffV2] = useState<number>(2);
  const [diffModalOpen, setDiffModalOpen] = useState(false);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffResult, setDiffResult] = useState<MinutesVersionDiff | null>(null);
  const [rollingBack, setRollingBack] = useState<number | null>(null);

  const writePending = writingDisabled || generating || saving || rollingBack !== null;
  const saved: MinutesDraft = {
    baseVersion: minutes?.current_version ?? 0,
    title: minutes?.title || `${meetingTitle} - 会议纪要`,
    summary: minutes?.summary || '',
    markdown: minutes?.markdown_content || '',
    status: minutes?.status || 'draft',
    changeNote: '',
  };
  const fields = draft ?? saved;
  const {
    title: editTitle, summary: editSummary, markdown: editMarkdown, status: editStatus, changeNote,
  } = fields;
  const updateDraft = (change: Partial<MinutesDraft>) =>
    setDraft((current) => ({ ...(current ?? saved), ...change }));
  const markdownDirty = Boolean(
    mode === 'markdown' && draft && (
      !minutes || editTitle !== saved.title || editSummary !== saved.summary ||
      editMarkdown !== saved.markdown || editStatus !== saved.status || changeNote !== ''
    )
  );
  const cardSnapshot = structuredEditing
    ? JSON.stringify([cardTitle, cardSummary, cardStatus, cardSections, cardDecisions, cardRisks, cardChangeNote])
    : '';
  const cardDirty = structuredEditing && cardSnapshot !== cardBaseline;
  const isDirty = markdownDirty || cardDirty;
  const hasVersionConflict = markdownDirty && fields.baseVersion !== saved.baseVersion;
  const hasCardVersionConflict = structuredEditing && cardBaseVersion !== saved.baseVersion;

  useEffect(() => {
    setSelectedTemplateId(defaultTemplateId ? String(defaultTemplateId) : '');
  }, [defaultTemplateId]);

  useEffect(() => {
    if (!markdownDirty && !writePending) setDraft(null);
  }, [markdownDirty, writePending]);

  // A pristine card editor can silently follow the latest saved version. A
  // dirty one stays open and shows the conflict banner instead of overwriting.
  useEffect(() => {
    if (structuredEditing && !cardDirty && cardBaseVersion !== saved.baseVersion) {
      setStructuredEditing(false);
    }
  }, [cardBaseVersion, cardDirty, saved.baseVersion, structuredEditing]);

  // A confirmed replacement only covers the draft visible when the request began.
  const discardIfUnchanged = useCallback(() => {
    setDraft((current) => (current === draft ? null : current));
    if (structuredEditing) setStructuredEditing(false);
  }, [draft, structuredEditing]);

  const loadLatest = async () => {
    const ok = await confirm({
      title: `放弃草稿并载入 v${saved.baseVersion}？`,
      message: '当前未保存的修改和修订说明将丢失。',
      confirmText: '放弃并载入',
      cancelText: '继续编辑',
      tone: 'warning',
    });
    if (ok && mounted.current) discardIfUnchanged();
  };

  // Navigation and the unload guard must see the new draft state as soon
  // as the saved version or the conflict banner becomes visible.
  useLayoutEffect(() => {
    onDirtyChange?.(isDirty, isDirty ? discardIfUnchanged : undefined);
  }, [discardIfUnchanged, isDirty, onDirtyChange]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      onDirtyChange?.(false);
    };
  }, [onDirtyChange]);

  useEffect(() => {
    if (versions.length >= 2) {
      const sorted = [...versions].sort((a, b) => a.version_number - b.version_number);
      setDiffV1(sorted[sorted.length - 2].version_number);
      setDiffV2(sorted[sorted.length - 1].version_number);
    } else if (versions.length === 1) {
      setDiffV1(versions[0].version_number);
      setDiffV2(versions[0].version_number);
    }
  }, [versions]);

  const sections = useMemo(
    () => parseMinutesSections(minutes?.sections ?? minutes?.sections_json),
    [minutes]
  );
  const decisions = useMemo(
    () => parseMinutesList(minutes?.decisions ?? minutes?.decisions_json),
    [minutes]
  );
  const risks = useMemo(
    () => parseMinutesList(minutes?.risks ?? minutes?.risks_json),
    [minutes]
  );

  const displayedTraces = useMemo(() => {
    if (liveTraces.length > 0) return liveTraces;
    const minutesRun =
      runs.find((r) => r.task_type?.includes('minutes') || r.task_type === 'generate_minutes') || runs[0];
    if (!minutesRun) return [];
    return parseToolTraces(minutesRun.tool_traces ?? minutesRun.tool_traces_json);
  }, [liveTraces, runs]);

  const effectiveCitations = ragCitations.length > 0 ? ragCitations : fetchedRefs;

  const toggleRagRefs = async () => {
    const next = !showRagRefs;
    setShowRagRefs(next);
    if (next && effectiveCitations.length === 0) {
      setLoadingRefs(true);
      try {
        const q = `${meetingTitle} ${minutes?.summary || ''}`.trim();
        const res = await api.searchKnowledge({ query: q.slice(0, 120), top_k: 6 });
        setFetchedRefs(
          (res.results || []).map((r) => ({
            source_type: r.source_type,
            title: r.title,
            snippet: r.snippet,
            score: r.score,
          }))
        );
      } catch {
        // ignore
      } finally {
        setLoadingRefs(false);
      }
    }
  };

  const switchMode = async (nextMode: 'structured' | 'markdown') => {
    if (nextMode === mode) return;
    if (nextMode === 'structured' && markdownDirty) {
      const ok = await confirm({
        title: '放弃未保存的纪要编辑？',
        message: '当前 Markdown 编辑器中有尚未保存的修订内容，切换回结构化视图将放弃这些更改。',
        confirmText: '放弃修改',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
      setDraft(null);
    }
    if (nextMode === 'markdown' && cardDirty) {
      const ok = await confirm({
        title: '放弃未保存的卡片修改？',
        message: '当前结构化卡片编辑器中有尚未保存的修订内容，切换到 Markdown 编辑器将放弃这些更改。',
        confirmText: '放弃修改',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
      setStructuredEditing(false);
    }
    setMode(nextMode);
  };

  const handleGenerate = async () => {
    if (isDirty) {
      const ok = await confirm({
        title: '重新生成纪要将覆盖当前草稿',
        message: '您有尚未保存的人工编辑内容，重新运行纪要 Agent 将生成全新版本。确定继续吗？',
        confirmText: '确认重新生成',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
    }
    onWritingChange?.(true);
    setGenerating(true);
    try {
      const res = await api.generateMinutes(meetingId, {
        template_id: selectedTemplateId ? Number(selectedTemplateId) : undefined,
        expected_version: minutes?.current_version ?? 0,
      });
      discardIfUnchanged();
      onGenerateComplete?.(res.tool_traces || [], res.rag_citations || []);
      await onRefresh(res.minutes);
      notify(`全流程纪要 Agent 运行成功，已生成版本 v${res.minutes?.current_version ?? ''}`, 'success');
    } catch (err) {
      await onWriteError('生成纪要失败', err);
    } finally {
      onWritingChange?.(false);
      setGenerating(false);
    }
  };

  const handleSaveNewVersion = async () => {
    if (!editMarkdown.trim() && !editSummary.trim()) {
      notify('纪要内容不能为空', 'error');
      return;
    }
    // Only advance the expected version after the user accepts this exact snapshot.
    // A later server edit still produces a 409 and requires a new decision.
    let expectedVersion = fields.baseVersion;
    if (hasVersionConflict) {
      const ok = await confirm({
        title: minutes ? `将草稿另存为 v${saved.baseVersion + 1}？` : '用草稿重新创建纪要？',
        message: minutes
          ? `草稿基于 v${fields.baseVersion}。保存后，草稿中的标题、摘要、正文和审核状态将成为当前版本，v${saved.baseVersion} 保留在历史记录中。两版内容不会自动合并。`
          : '原纪要已不存在。保存后将使用当前草稿创建新纪要。',
        confirmText: '确认保存草稿',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
      expectedVersion = saved.baseVersion;
    }
    onWritingChange?.(true);
    setSaving(true);
    try {
      const updated = await api.updateMeetingMinutes(meetingId, {
        title: editTitle.trim() || `${meetingTitle} - 会议纪要`,
        summary: editSummary,
        markdown_content: editMarkdown,
        expected_version: expectedVersion,
        draft_base_version: hasVersionConflict && minutes ? fields.baseVersion : undefined,
        status: editStatus,
        change_note: changeNote.trim() || '人工校对与内容补充',
        created_by: editorName.trim() || '人工编辑',
      });
      setDraft((current) => {
        if (!current || current === draft) return null;
        return {
          ...current,
          baseVersion: updated.current_version,
          title: current.title === editTitle ? updated.title : current.title,
          summary: current.summary === editSummary ? updated.summary : current.summary,
          markdown: current.markdown === editMarkdown ? updated.markdown_content : current.markdown,
          changeNote: current.changeNote === changeNote ? '' : current.changeNote,
        };
      });
      await onRefresh(updated);
      notify(`已保存为新版本 v${updated.current_version}`, 'success');
    } catch (err) {
      await onWriteError('保存新版本失败', err);
    } finally {
      onWritingChange?.(false);
      setSaving(false);
    }
  };

  const handleArchiveToKnowledge = async () => {
    if (!minutes) return;
    setArchiving(true);
    try {
      const kbDoc = await api.archiveMinutesToKnowledge(meetingId);
      const latest = await api.getMeetingMinutes(meetingId);
      if (latest) await onRefresh(latest);
      notify(`纪要已发布并归档至知识库「历史纪要」（文档：${kbDoc.title}）`, 'success');
    } catch (err) {
      notify(`归档至知识库失败：${(err as Error).message}`, 'error');
    } finally {
      setArchiving(false);
    }
  };

  const openStructuredCardEditor = () => {
    if (!minutes) return;
    const nextTitle = minutes.title || `${meetingTitle} - 会议纪要`;
    const nextSummary = minutes.summary || '';
    const nextStatus = minutes.status || 'draft';
    const nextSections = sections.map((s) => ({
      title: s.title || '',
      timestamp: s.timestamp || '',
      summary: s.summary || '',
      pointsText: (s.points || []).join('\n'),
    }));
    const nextDecisions = decisions.map((item) => {
        if (typeof item === 'string') {
          return { decision: item, owner: '', timestamp: '' };
        }
        const d = item as MinutesDecision;
        return {
          decision: d.decision || d.content || d.title || '',
          owner: d.owner || '',
          timestamp: d.timestamp || '',
        };
      });
    const nextRisks = risks.map((item) => {
        if (typeof item === 'string') {
          return { risk: item, severity: 'medium', mitigation: '' };
        }
        const r = item as MinutesRisk;
        return {
          risk: r.risk || r.content || r.title || '',
          severity: (r.severity || 'medium').toLowerCase(),
          mitigation: r.mitigation || '',
        };
      });
    setCardTitle(nextTitle);
    setCardSummary(nextSummary);
    setCardStatus(nextStatus);
    setCardSections(nextSections);
    setCardDecisions(nextDecisions);
    setCardRisks(nextRisks);
    setCardChangeNote('');
    setCardBaseline(JSON.stringify([nextTitle, nextSummary, nextStatus, nextSections, nextDecisions, nextRisks, '']));
    setCardBaseVersion(minutes.current_version ?? 0);
    setStructuredEditing(true);
  };

  const cancelStructuredEditing = async () => {
    if (cardDirty) {
      const ok = await confirm({
        title: '放弃未保存的卡片修改？',
        message: '当前结构化卡片中有尚未保存的修订内容，关闭后将恢复为已保存版本。',
        confirmText: '放弃修改',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
    }
    setStructuredEditing(false);
  };

  const reloadStructuredCards = async () => {
    if (hasCardVersionConflict) {
      const ok = await confirm({
        title: `放弃卡片草稿并载入 v${saved.baseVersion}？`,
        message: '卡片草稿基于旧版本，载入最新版本会丢弃当前未保存的卡片修改。',
        confirmText: '放弃并载入',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
    }
    openStructuredCardEditor();
  };

  const handleSaveStructuredCards = async () => {
    if (!minutes) return;
    if (hasCardVersionConflict) {
      notify('纪要已在其他位置更新，当前卡片修改基于旧版本。请先载入最新版本后再编辑保存。', 'error');
      return;
    }
    const nextTitle = cardTitle.trim() || `${meetingTitle} - 会议纪要`;
    const nextSummary = cardSummary.trim();
    const normSections: MinutesSection[] = cardSections
      .map((s) => ({
        title: s.title.trim(),
        timestamp: s.timestamp.trim() || undefined,
        summary: s.summary.trim() || undefined,
        points: s.pointsText
          .split('\n')
          .map((l) => l.trim())
          .filter(Boolean),
      }))
      .filter((s) => s.title || (s.points && s.points.length > 0) || s.summary);

    const normDecisions: MinutesDecision[] = cardDecisions
      .map((d) => ({
        decision: d.decision.trim(),
        owner: d.owner.trim() || undefined,
        timestamp: d.timestamp.trim() || undefined,
      }))
      .filter((d) => d.decision);

    const normRisks: MinutesRisk[] = cardRisks
      .map((r) => ({
        risk: r.risk.trim(),
        severity: r.severity || 'medium',
        mitigation: r.mitigation.trim() || undefined,
      }))
      .filter((r) => r.risk);

    const syncedMarkdown = buildMarkdownFromStructured(
      nextTitle,
      nextSummary,
      normSections,
      normDecisions,
      normRisks
    );

    onWritingChange?.(true);
    setSaving(true);
    try {
      const updated = await api.updateMeetingMinutes(meetingId, {
        title: nextTitle,
        summary: nextSummary,
        sections_json: normSections,
        decisions_json: normDecisions,
        risks_json: normRisks,
        markdown_content: syncedMarkdown,
        status: cardStatus,
        expected_version: cardBaseVersion,
        change_note: cardChangeNote.trim() || '可视化结构化卡片修订并同步 Markdown',
        created_by: editorName.trim() || '人工编辑',
      });
      setStructuredEditing(false);
      await onRefresh(updated);
      notify(`结构化纪要已保存为新版本 v${updated.current_version}（Markdown 已双向同步）`, 'success');
    } catch (err) {
      await onWriteError('保存结构化纪要失败', err);
    } finally {
      onWritingChange?.(false);
      setSaving(false);
    }
  };

  const handleExportMd = async () => {
    if (!minutes) return;
    setExportingMd(true);
    try {
      const filename = `meeting_${meetingId}_minutes_v${minutes.current_version}.md`;
      const res = await downloadFromUrl(api.getMinutesExportUrl(meetingId, 'md'), filename);
      if (res.cancelled) return;
      if (res.ok) {
        notify(res.path ? `Markdown 纪要已保存至：${res.path}` : `已导出 ${filename}`, 'success');
      } else {
        notify(res.error || '导出 Markdown 失败', 'error');
      }
    } finally {
      setExportingMd(false);
    }
  };

  const handleOpenHtmlReport = async () => {
    if (!minutes) return;
    setReportModalOpen(true);
    setReportLoading(true);
    setReportHtml('');
    try {
      const html = await api.fetchMinutesHtmlReport(meetingId);
      setReportHtml(html);
    } catch (err) {
      notify(`加载打印版报告失败：${(err as Error).message}`, 'error');
      setReportModalOpen(false);
    } finally {
      setReportLoading(false);
    }
  };

  const handlePrintReport = () => {
    const win = reportIframeRef.current?.contentWindow;
    if (!win) {
      notify('报告尚未加载完成，请稍后重试', 'info');
      return;
    }
    try {
      win.focus();
      win.print();
    } catch {
      notify('当前窗口暂无法直接唤起打印，请点击“另存为 HTML”后用系统浏览器打印', 'info');
    }
  };

  const handleSaveHtmlReport = async () => {
    if (!reportHtml || !minutes) return;
    setSavingHtml(true);
    try {
      const filename = `meeting_${meetingId}_minutes_v${minutes.current_version}.html`;
      const res = await saveTextFile(filename, reportHtml, 'text/html;charset=utf-8');
      if (res.cancelled) return;
      if (res.ok) {
        notify(res.path ? `HTML 报告已保存至：${res.path}` : `已导出 ${filename}`, 'success');
      } else {
        notify(res.error || '保存 HTML 报告失败', 'error');
      }
    } finally {
      setSavingHtml(false);
    }
  };

  const handleCompare = async (v1 = diffV1, v2 = diffV2) => {
    if (v1 === v2) {
      notify('请选择两个不同的版本号进行对比', 'info');
      return;
    }
    setDiffV1(v1);
    setDiffV2(v2);
    setDiffModalOpen(true);
    setDiffLoading(true);
    try {
      const res = await api.diffMinutesVersions(meetingId, v1, v2);
      setDiffResult(res);
    } catch (err) {
      notify(`版本对比失败：${(err as Error).message}`, 'error');
      setDiffModalOpen(false);
    } finally {
      setDiffLoading(false);
    }
  };

  const handleRollback = async (versionNumber: number) => {
    if (isDirty) {
      const ok = await confirm({
        title: `回滚至 v${versionNumber} 将覆盖当前草稿`,
        message: '回滚成功后将替换未保存的纪要修改，确定继续吗？',
        confirmText: '确认回滚',
        cancelText: '继续编辑',
        tone: 'warning',
      });
      if (!ok || !mounted.current) return;
    }
    onWritingChange?.(true);
    setRollingBack(versionNumber);
    try {
      const updated = await api.rollbackMinutesVersion(
        meetingId,
        versionNumber,
        `从版本面板一键回滚至 v${versionNumber}`,
        minutes?.current_version ?? 0
      );
      discardIfUnchanged();
      await onRefresh(updated);
      notify(`已回滚至 v${versionNumber}（当前最新版本 v${updated.current_version}）`, 'success');
    } catch (err) {
      await onWriteError('回滚失败', err);
    } finally {
      onWritingChange?.(false);
      setRollingBack(null);
    }
  };

  const statusMeta = MINUTES_STATUS_META[minutes?.status || 'draft'] || MINUTES_STATUS_META.draft;

  return (
    <div className="space-y-4">
      {/* Top Action & Template Bar */}
      <div className="bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={selectedTemplateId}
            onChange={(e) => setSelectedTemplateId(e.target.value)}
            className="h-9 px-3 rounded-xl border border-slate-200 bg-slate-50 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          >
            <option value="">自动匹配场景模板</option>
            {templates.map((t) => (
              <option key={t.id} value={t.id}>
                模板：{t.name}
              </option>
            ))}
          </select>

          <button
            onClick={() => void handleGenerate()}
            disabled={writePending}
            className="h-9 px-4 rounded-xl bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-all disabled:opacity-50"
          >
            {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
            {minutes ? '重新运行纪要 Agent' : '一键生成结构化纪要'}
          </button>

          {minutes && (
            <span className={`px-2.5 py-1 rounded-full text-[11px] font-medium border ${statusMeta.badge}`}>
              v{minutes.current_version} · {statusMeta.label}
            </span>
          )}

          {isDirty && (
            <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-50 text-amber-700 border border-amber-200">
              有未保存修改
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-xl border border-slate-200 p-0.5 bg-slate-50">
            <button
              onClick={() => void switchMode('structured')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition-all ${
                mode === 'structured'
                  ? 'bg-white text-indigo-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Eye className="w-3.5 h-3.5" />
              结构化视图
            </button>
            <button
              onClick={() => void switchMode('markdown')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 transition-all ${
                mode === 'markdown'
                  ? 'bg-white text-indigo-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Edit3 className="w-3.5 h-3.5" />
              Markdown 编辑
            </button>
          </div>

          {minutes && (
            <>
              <button
                type="button"
                onClick={() => void handleExportMd()}
                disabled={exportingMd || writePending || isDirty}
                title={isDirty ? '请先保存修改，再导出本版正文' : '导出已保存的纪要'}
                className="h-9 px-3 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
              >
                {exportingMd ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
                导出 MD
              </button>

              <button
                type="button"
                onClick={() => void handleOpenHtmlReport()}
                disabled={writePending || isDirty}
                title={isDirty ? '请先保存修改，再预览打印版' : '预览已保存的纪要'}
                className="disabled:opacity-50 h-9 px-3 rounded-xl border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 text-xs font-medium inline-flex items-center gap-1.5"
              >
                <Printer className="w-3.5 h-3.5" /> 打印版 HTML 报告
              </button>

              <button
                type="button"
                onClick={() => void handleArchiveToKnowledge()}
                disabled={writePending || isDirty || archiving}
                title="发布当前纪要并沉淀到知识库「历史纪要」用于跨会议 RAG 检索"
                className="disabled:opacity-50 h-9 px-3 rounded-xl border border-violet-200 bg-violet-50 hover:bg-violet-100 text-violet-700 text-xs font-medium inline-flex items-center gap-1.5"
              >
                {archiving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Archive className="w-3.5 h-3.5" />}
                归档至知识库
              </button>
            </>
          )}

          <button
            onClick={onOpenEmailModal}
            className="h-9 px-3 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5"
          >
            <Mail className="w-3.5 h-3.5" /> 邮件草稿
          </button>
        </div>
      </div>

      {/* Agent Tool Call Trace Pipeline + Collapsible RAG Citations */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        {displayedTraces.length > 0 && (
          <div className="p-4">
            <div className="flex items-center justify-between mb-3">
              <div className="text-xs font-semibold text-slate-800 flex items-center gap-1.5">
                <Cpu className="w-4 h-4 text-indigo-600" />
                Agent 工具调用轨迹（Tool Execution Pipeline）
              </div>
              <span className="text-[11px] text-slate-400">共执行 {displayedTraces.length} 个工具步骤</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5">
              {displayedTraces.map((tr, idx) => (
                <div
                  key={idx}
                  className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-2.5 flex flex-col justify-between gap-1.5"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="text-[11px] font-semibold text-slate-800 truncate">
                      {idx + 1}. {tr.label || TOOL_LABELS[tr.tool] || tr.tool}
                    </span>
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                  </div>
                  <p className="text-[11px] text-slate-600 line-clamp-2 leading-snug">
                    {tr.summary || '执行完成'}
                  </p>
                  <div className="flex items-center justify-between text-[10px] text-slate-400 font-mono">
                    <span>{tr.tool}</span>
                    {tr.duration_ms != null && <span>{tr.duration_ms}ms</span>}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Collapsible RAG Citations Drawer Bar */}
        <div className={`${displayedTraces.length > 0 ? 'border-t border-slate-100' : ''}`}>
          <button
            type="button"
            onClick={() => void toggleRagRefs()}
            className="w-full px-4 py-2.5 bg-slate-50/60 hover:bg-slate-50 flex items-center justify-between text-xs text-slate-700 font-medium transition-colors"
          >
            <span className="inline-flex items-center gap-1.5">
              <BookOpen className="w-3.5 h-3.5 text-violet-600" />
              查看 RAG 知识库引用来源
              {effectiveCitations.length > 0 && (
                <span className="px-1.5 py-0.5 rounded-full bg-violet-100 text-violet-700 font-mono text-[10px]">
                  {effectiveCitations.length}
                </span>
              )}
            </span>
            {showRagRefs ? <ChevronUp className="w-4 h-4 text-slate-400" /> : <ChevronDown className="w-4 h-4 text-slate-400" />}
          </button>

          {showRagRefs && (
            <div className="p-4 border-t border-slate-100 bg-white">
              {loadingRefs ? (
                <div className="py-4 flex items-center justify-center gap-2 text-xs text-slate-400">
                  <Loader2 className="w-3.5 h-3.5 animate-spin" /> 正在拉取相关知识库引用...
                </div>
              ) : effectiveCitations.length === 0 ? (
                <div className="py-4 text-center text-xs text-slate-400">
                  暂无关联 RAG 引用，点击「重新运行纪要 Agent」将自动检索并记录知识库参考来源
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
                  {effectiveCitations.map((cit, idx) => {
                    const meta = cit.source_type ? RAG_SOURCE_META[cit.source_type] : null;
                    return (
                      <div
                        key={idx}
                        className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-3 space-y-1.5 text-xs"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 min-w-0">
                            {meta && (
                              <span className={`px-1.5 py-0.5 rounded text-[10px] border shrink-0 ${meta.badge}`}>
                                {meta.label}
                              </span>
                            )}
                            <span className="font-semibold text-slate-800 truncate">
                              {cit.title || `知识片段 #${idx + 1}`}
                            </span>
                          </div>
                          {cit.score != null && (
                            <span className="font-mono text-[10px] text-indigo-600 shrink-0">
                              {Number(cit.score).toFixed(2)}
                            </span>
                          )}
                        </div>
                        {cit.snippet && (
                          <p className="text-[11px] text-slate-600 line-clamp-3 leading-relaxed">
                            {cit.snippet}
                          </p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Main Split: Minutes Content (8 cols) + Version History Panel (4 cols) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
        <div className="lg:col-span-8 bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
          {!minutes && !isDirty ? (
            <div className="py-20 px-6 text-center">
              <FileText className="w-11 h-11 text-slate-300 mx-auto mb-3" />
              <h4 className="text-sm font-semibold text-slate-800">尚未生成会议纪要</h4>
              <p className="text-xs text-slate-500 mt-1 mb-4 max-w-md mx-auto">
                点击「一键生成结构化纪要」，Agent 将自动完成转写整理、术语纠偏、混合 RAG 资料检索、结构化纪要撰写与待办抽取。
              </p>
              <button
                onClick={() => void handleGenerate()}
                disabled={writePending}
                className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5"
              >
                {generating ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                立即运行纪要 Agent
              </button>
            </div>
          ) : mode === 'structured' && minutes && structuredEditing ? (
            /* Visual Structured Card Editor with Bidirectional Markdown Sync */
            <div className="p-5 space-y-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-slate-100">
                <div>
                  <h3 className="text-sm font-bold text-slate-900 flex items-center gap-1.5">
                    <LayoutGrid className="w-4 h-4 text-indigo-600" />
                    结构化纪要卡片编辑（保存时自动双向同步 Markdown）
                  </h3>
                  <p className="text-[11px] text-slate-500 mt-0.5">
                    增删改章节议题、决议事项与风险阻塞项，保存后自动生成新版本 v{minutes.current_version + 1}
                  </p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void cancelStructuredEditing()}
                    className="h-8 px-3 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-600 inline-flex items-center gap-1"
                  >
                    <X className="w-3.5 h-3.5" /> 取消
                  </button>
                  <button
                    type="button"
                    disabled={writePending || hasCardVersionConflict}
                    onClick={() => void handleSaveStructuredCards()}
                    className="h-8 px-3.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                  >
                    {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                    保存结构化新版本 (v{minutes.current_version + 1})
                  </button>
                </div>
              </div>

              {hasCardVersionConflict && (
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800 flex flex-wrap items-center justify-between gap-2">
                  <span>
                    卡片草稿基于 v{cardBaseVersion}，当前纪要已更新至 v{saved.baseVersion}。请先载入最新版本，避免覆盖他人的修改。
                  </span>
                  <button
                    type="button"
                    onClick={() => void reloadStructuredCards()}
                    className="h-8 px-3 rounded-lg border border-amber-300 bg-white hover:bg-amber-100 font-medium text-amber-800"
                  >
                    放弃卡片修改并载入 v{saved.baseVersion}
                  </button>
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="sm:col-span-2">
                  <label className="block font-medium text-slate-700 mb-1">纪要标题</label>
                  <input
                    type="text"
                    aria-label="结构化纪要标题"
                    value={cardTitle}
                    onChange={(e) => setCardTitle(e.target.value)}
                    className="w-full h-9 px-3 rounded-lg border border-slate-200"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">文档状态</label>
                  <select
                    aria-label="结构化纪要状态"
                    value={cardStatus}
                    onChange={(e) => setCardStatus(e.target.value)}
                    className="w-full h-9 px-3 rounded-lg border border-slate-200 bg-white"
                  >
                    <option value="draft">草稿 (Draft)</option>
                    <option value="reviewed">已审校 (Reviewed)</option>
                    <option value="published">已发布 (Published)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block font-medium text-slate-700 mb-1">执行摘要</label>
                <textarea
                  rows={3}
                  aria-label="结构化执行摘要"
                  value={cardSummary}
                  onChange={(e) => setCardSummary(e.target.value)}
                  className="w-full p-2.5 rounded-lg border border-slate-200"
                />
              </div>

              {/* Editable Sections */}
              <div className="space-y-2.5">
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-slate-700">章节议题 ({cardSections.length})</span>
                  <button
                    type="button"
                    onClick={() =>
                      setCardSections((prev) => [
                        ...prev,
                        { title: `议题 ${prev.length + 1}`, timestamp: '', summary: '', pointsText: '' },
                      ])
                    }
                    className="px-2.5 py-1 rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 font-medium inline-flex items-center gap-1"
                  >
                    <Plus className="w-3 h-3" /> 添加章节
                  </button>
                </div>
                {cardSections.map((sec, idx) => (
                  <div key={idx} className="rounded-xl border border-slate-200 p-3 bg-slate-50/50 space-y-2">
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        placeholder="章节标题"
                        value={sec.title}
                        onChange={(e) =>
                          setCardSections((prev) =>
                            prev.map((item, i) => (i === idx ? { ...item, title: e.target.value } : item))
                          )
                        }
                        className="flex-1 h-8 px-2.5 rounded-lg border border-slate-200 bg-white font-medium"
                      />
                      <input
                        type="text"
                        placeholder="时间范围如 00:00-05:00"
                        value={sec.timestamp}
                        onChange={(e) =>
                          setCardSections((prev) =>
                            prev.map((item, i) => (i === idx ? { ...item, timestamp: e.target.value } : item))
                          )
                        }
                        className="w-36 h-8 px-2.5 rounded-lg border border-slate-200 bg-white font-mono"
                      />
                      <button
                        type="button"
                        onClick={() => setCardSections((prev) => prev.filter((_, i) => i !== idx))}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                        title="删除章节"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                    <input
                      type="text"
                      placeholder="章节核心小结（可选）"
                      value={sec.summary}
                      onChange={(e) =>
                        setCardSections((prev) =>
                          prev.map((item, i) => (i === idx ? { ...item, summary: e.target.value } : item))
                        )
                      }
                      className="w-full h-8 px-2.5 rounded-lg border border-slate-200 bg-white"
                    />
                    <textarea
                      rows={3}
                      placeholder="每行输入一条议题要点..."
                      value={sec.pointsText}
                      onChange={(e) =>
                        setCardSections((prev) =>
                          prev.map((item, i) => (i === idx ? { ...item, pointsText: e.target.value } : item))
                        )
                      }
                      className="w-full p-2 rounded-lg border border-slate-200 bg-white"
                    />
                  </div>
                ))}
              </div>

              {/* Editable Decisions & Risks */}
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="rounded-xl border border-emerald-200 bg-emerald-50/30 p-3 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-emerald-800">核心决议 ({cardDecisions.length})</span>
                    <button
                      type="button"
                      onClick={() =>
                        setCardDecisions((prev) => [...prev, { decision: '', owner: '', timestamp: '' }])
                      }
                      className="px-2 py-0.5 rounded bg-emerald-100 hover:bg-emerald-200 text-emerald-800 font-medium inline-flex items-center gap-1"
                    >
                      <Plus className="w-3 h-3" /> 添加决议
                    </button>
                  </div>
                  {cardDecisions.map((d, idx) => (
                    <div key={idx} className="bg-white rounded-lg p-2 border border-emerald-200/70 space-y-1.5">
                      <div className="flex items-start gap-1.5">
                        <input
                          type="text"
                          placeholder="输入决议内容..."
                          value={d.decision}
                          onChange={(e) =>
                            setCardDecisions((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, decision: e.target.value } : item))
                            )
                          }
                          className="flex-1 h-7 px-2 rounded border border-slate-200"
                        />
                        <button
                          type="button"
                          onClick={() => setCardDecisions((prev) => prev.filter((_, i) => i !== idx))}
                          className="p-1 text-slate-400 hover:text-rose-600"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          placeholder="确认人"
                          value={d.owner}
                          onChange={(e) =>
                            setCardDecisions((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, owner: e.target.value } : item))
                            )
                          }
                          className="flex-1 h-7 px-2 rounded border border-slate-200 text-[11px]"
                        />
                        <input
                          type="text"
                          placeholder="时间点"
                          value={d.timestamp}
                          onChange={(e) =>
                            setCardDecisions((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, timestamp: e.target.value } : item))
                            )
                          }
                          className="w-24 h-7 px-2 rounded border border-slate-200 font-mono text-[11px]"
                        />
                      </div>
                    </div>
                  ))}
                </div>

                <div className="rounded-xl border border-amber-200 bg-amber-50/30 p-3 space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-amber-800">风险阻塞项 ({cardRisks.length})</span>
                    <button
                      type="button"
                      onClick={() =>
                        setCardRisks((prev) => [...prev, { risk: '', severity: 'medium', mitigation: '' }])
                      }
                      className="px-2 py-0.5 rounded bg-amber-100 hover:bg-amber-200 text-amber-800 font-medium inline-flex items-center gap-1"
                    >
                      <Plus className="w-3 h-3" /> 添加风险
                    </button>
                  </div>
                  {cardRisks.map((r, idx) => (
                    <div key={idx} className="bg-white rounded-lg p-2 border border-amber-200/70 space-y-1.5">
                      <div className="flex items-start gap-1.5">
                        <input
                          type="text"
                          placeholder="输入风险点描述..."
                          value={r.risk}
                          onChange={(e) =>
                            setCardRisks((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, risk: e.target.value } : item))
                            )
                          }
                          className="flex-1 h-7 px-2 rounded border border-slate-200"
                        />
                        <select
                          value={r.severity}
                          onChange={(e) =>
                            setCardRisks((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, severity: e.target.value } : item))
                            )
                          }
                          className="h-7 px-1.5 rounded border border-slate-200 bg-white text-[11px]"
                        >
                          <option value="high">高</option>
                          <option value="medium">中</option>
                          <option value="low">低</option>
                        </select>
                        <button
                          type="button"
                          onClick={() => setCardRisks((prev) => prev.filter((_, i) => i !== idx))}
                          className="p-1 text-slate-400 hover:text-rose-600"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                      <input
                        type="text"
                        placeholder="缓解建议 / 应对措施（可选）"
                        value={r.mitigation}
                        onChange={(e) =>
                          setCardRisks((prev) =>
                            prev.map((item, i) => (i === idx ? { ...item, mitigation: e.target.value } : item))
                          )
                        }
                        className="w-full h-7 px-2 rounded border border-slate-200 text-[11px]"
                      />
                    </div>
                  ))}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-slate-100">
                <input
                  type="text"
                  value={cardChangeNote}
                  onChange={(e) => setCardChangeNote(e.target.value)}
                  placeholder="填写本次结构化修订说明（可选）"
                  className="flex-1 min-w-[200px] h-9 px-3 rounded-lg border border-slate-200"
                />
                <input
                  type="text"
                  value={editorName}
                  onChange={(e) => setEditorName(e.target.value)}
                  placeholder="修订人"
                  className="w-28 h-9 px-3 rounded-lg border border-slate-200"
                />
              </div>
            </div>
          ) : mode === 'structured' && minutes ? (
            <div className="p-5 space-y-5">
              <div className="border-b border-slate-100 pb-3 flex flex-wrap items-start justify-between gap-4">
                <div>
                  <h3 className="text-lg font-bold text-slate-900">{minutes.title}</h3>
                  <p className="text-xs text-slate-400 mt-1">
                    更新于 {formatDateTime(minutes.updated_at)} · 当前版本 v{minutes.current_version}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={openStructuredCardEditor}
                    className="px-3 py-1.5 rounded-lg bg-indigo-50 hover:bg-indigo-100 text-indigo-700 border border-indigo-200/80 text-xs font-medium inline-flex items-center gap-1"
                  >
                    <LayoutGrid className="w-3.5 h-3.5" /> 可视化编辑卡片
                  </button>
                  <button
                    onClick={() => setMode('markdown')}
                    className="px-3 py-1.5 rounded-lg bg-slate-100 hover:bg-indigo-50 text-slate-700 hover:text-indigo-700 text-xs font-medium inline-flex items-center gap-1"
                  >
                    <Edit3 className="w-3.5 h-3.5" /> 人工编辑并保存新版本
                  </button>
                </div>
              </div>

              {/* Executive Summary */}
              {!(minutes.prefer_markdown && minutes.markdown_has_summary) && (
                <div className="rounded-xl bg-indigo-50/50 border border-indigo-100 p-4">
                  <div className="text-xs font-semibold text-indigo-800 mb-1.5">执行摘要 (Executive Summary)</div>
                  <p className="text-sm text-slate-800 leading-relaxed whitespace-pre-wrap">
                    {minutes.summary || '暂无摘要'}
                  </p>
                </div>
              )}

              {minutes.prefer_markdown ? (
                <div className="text-sm text-slate-800 break-words">
                  <MarkdownRenderer content={minutes.markdown_content} />
                </div>
              ) : (
                <>
                  {/* Structured Sections */}
                  {sections.length > 0 && (
                    <div>
                      <h4 className="text-xs font-semibold text-slate-500 uppercase tracking-wider mb-2.5">
                        章节议题与核心要点 ({sections.length})
                      </h4>
                      <div className="space-y-3">
                        {sections.map((sec, idx) => (
                          <div key={idx} className="rounded-xl border border-slate-200/80 p-4 bg-white">
                            <div className="flex items-center justify-between gap-2 mb-2">
                              <h5 className="text-sm font-semibold text-slate-900">
                                {idx + 1}. {sec.title}
                              </h5>
                              {sec.timestamp && (
                                <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-500 font-mono text-[11px]">
                                  {sec.timestamp}
                                </span>
                              )}
                            </div>
                            {sec.summary && (
                              <p className="text-xs text-slate-600 mb-2 leading-relaxed">{sec.summary}</p>
                            )}
                            {sec.points && sec.points.length > 0 && (
                              <ul className="space-y-1.5">
                                {sec.points.map((pt, j) => (
                                  <li key={j} className="text-xs text-slate-700 flex items-start gap-2 leading-relaxed">
                                    <span className="w-1.5 h-1.5 rounded-full bg-indigo-400 shrink-0 mt-1.5" />
                                    <span>{pt}</span>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Decisions & Risks Grid */}
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="rounded-xl border border-emerald-200/80 bg-emerald-50/30 p-4">
                      <div className="text-xs font-semibold text-emerald-800 flex items-center gap-1.5 mb-2.5">
                        <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                        核心决议事项 ({decisions.length})
                      </div>
                      {decisions.length === 0 ? (
                        <p className="text-xs text-slate-400">暂无明确决议记录</p>
                      ) : (
                        <ul className="space-y-2">
                          {decisions.map((d, i) => {
                            const text =
                              typeof d === 'string'
                                ? d
                                : (d as { decision?: string; content?: string; title?: string }).decision ||
                                  (d as { content?: string }).content ||
                                  (d as { title?: string }).title ||
                                  JSON.stringify(d);
                            return (
                              <li key={i} className="text-xs text-slate-800 flex items-start gap-2 leading-relaxed">
                                <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-700 font-mono text-[10px] shrink-0">
                                  D{i + 1}
                                </span>
                                <span>{text}</span>
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>

                    <div className="rounded-xl border border-amber-200/80 bg-amber-50/30 p-4">
                      <div className="text-xs font-semibold text-amber-800 flex items-center gap-1.5 mb-2.5">
                        <ShieldAlert className="w-4 h-4 text-amber-600" />
                        风险点与阻塞项 ({risks.length})
                      </div>
                      {risks.length === 0 ? (
                        <p className="text-xs text-slate-400">暂无识别风险项</p>
                      ) : (
                        <ul className="space-y-2">
                          {risks.map((r, i) => {
                            const text =
                              typeof r === 'string'
                                ? r
                                : (r as { risk?: string; content?: string; title?: string }).risk ||
                                  (r as { content?: string }).content ||
                                  (r as { title?: string }).title ||
                                  JSON.stringify(r);
                            return (
                              <li key={i} className="text-xs text-slate-800 flex items-start gap-2 leading-relaxed">
                                <AlertTriangle className="w-3.5 h-3.5 text-amber-500 shrink-0 mt-0.5" />
                                <span>{text}</span>
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>
                  </div>
                </>
              )}
            </div>
          ) : (
            /* Markdown Editor + Live Split / Preview Mode */
            <div className="p-5 space-y-3.5 text-xs">
              {hasVersionConflict && (
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-amber-900 space-y-2">
                  {minutes ? (
                    <>
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p role="alert">
                          草稿基于 v{fields.baseVersion}，当前纪要已更新至 v{saved.baseVersion}。请核对后再保存。
                        </p>
                        <button
                          type="button"
                          onClick={() => void loadLatest()}
                          disabled={writePending}
                          className="rounded-lg border border-amber-300 bg-white px-3 py-1.5 hover:bg-amber-100 disabled:opacity-50"
                        >
                          载入 v{saved.baseVersion}
                        </button>
                      </div>
                      <details key={saved.baseVersion}>
                        <summary className="cursor-pointer font-medium">查看 v{saved.baseVersion} 内容</summary>
                        <div className="mt-2 max-h-64 space-y-2 overflow-auto rounded-lg bg-white p-3 text-slate-800 whitespace-pre-wrap break-words">
                          <p className="font-medium">{saved.title} · {statusMeta.label}</p>
                          <p>{saved.summary || '暂无摘要'}</p>
                          <p className="border-t border-slate-200 pt-2 font-mono">{saved.markdown}</p>
                        </div>
                      </details>
                    </>
                  ) : (
                    <p role="alert">未找到原纪要。草稿仍可编辑，确认保存后将创建新纪要。</p>
                  )}
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="sm:col-span-2">
                  <label className="block font-medium text-slate-700 mb-1">纪要标题</label>
                  <input
                    type="text"
                    value={editTitle}
                    onChange={(e) => updateDraft({ title: e.target.value })}
                    className="w-full h-9 px-3 rounded-lg border border-slate-200 text-sm font-medium focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">审核状态</label>
                  <select
                    value={editStatus}
                    onChange={(e) => updateDraft({ status: e.target.value })}
                    className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
                  >
                    <option value="draft">草稿 (draft)</option>
                    <option value="reviewed">已审校 (reviewed)</option>
                    <option value="published">已发布 (published)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block font-medium text-slate-700 mb-1">执行摘要</label>
                <textarea
                  rows={2}
                  value={editSummary}
                  onChange={(e) => updateDraft({ summary: e.target.value })}
                  className="w-full p-2.5 rounded-xl border border-slate-200 leading-relaxed focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                />
              </div>

              <div>
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                  <label className="font-medium text-slate-700">完整 Markdown 纪要正文</label>
                  <div className="inline-flex items-center rounded-lg border border-slate-200 p-0.5 bg-slate-50 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setMdPane('edit')}
                      className={`px-2 py-0.5 rounded-md font-medium inline-flex items-center gap-1 transition-colors ${
                        mdPane === 'edit' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-500 hover:text-slate-800'
                      }`}
                    >
                      <Edit3 className="w-3 h-3" /> 仅编辑
                    </button>
                    <button
                      type="button"
                      onClick={() => setMdPane('split')}
                      className={`px-2 py-0.5 rounded-md font-medium inline-flex items-center gap-1 transition-colors ${
                        mdPane === 'split' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-500 hover:text-slate-800'
                      }`}
                    >
                      <Columns2 className="w-3 h-3" /> 分栏预览
                    </button>
                    <button
                      type="button"
                      onClick={() => setMdPane('preview')}
                      className={`px-2 py-0.5 rounded-md font-medium inline-flex items-center gap-1 transition-colors ${
                        mdPane === 'preview' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-500 hover:text-slate-800'
                      }`}
                    >
                      <Eye className="w-3 h-3" /> 渲染预览
                    </button>
                  </div>
                </div>

                <div className={mdPane === 'split' ? 'grid grid-cols-1 xl:grid-cols-2 gap-3' : ''}>
                  {mdPane !== 'preview' && (
                    <textarea
                      rows={16}
                      value={editMarkdown}
                      onChange={(e) => updateDraft({ markdown: e.target.value })}
                      className="w-full p-3 rounded-xl border border-slate-200 font-mono text-xs leading-relaxed text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                    />
                  )}
                  {mdPane !== 'edit' && (
                    <div className="rounded-xl border border-slate-200 bg-slate-50/40 p-4 max-h-[388px] overflow-y-auto">
                      {editMarkdown.trim() ? (
                        <MarkdownRenderer content={editMarkdown} />
                      ) : (
                        <div className="py-12 text-center text-slate-400 text-xs">暂无正文内容可预览</div>
                      )}
                    </div>
                  )}
                </div>
              </div>

              <div className="rounded-xl bg-slate-50 border border-slate-200/80 p-3 flex flex-wrap items-center gap-2.5">
                <input
                  type="text"
                  value={editorName}
                  onChange={(e) => setEditorName(e.target.value)}
                  placeholder="修改人"
                  className="h-9 w-28 px-2.5 rounded-lg border border-slate-200 bg-white"
                />
                <input
                  type="text"
                  value={changeNote}
                  onChange={(e) => updateDraft({ changeNote: e.target.value })}
                  placeholder="填写本次修订变更说明（例如：补充灰度上线截止日期与风险对策）"
                  className="h-9 flex-1 min-w-[200px] px-3 rounded-lg border border-slate-200 bg-white focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
                />
                <button
                  onClick={() => void handleSaveNewVersion()}
                  disabled={writePending}
                  className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                >
                  {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                  保存为新版本 (v{saved.baseVersion + 1})
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Right Column: History Versions & Diff */}
        <div className="lg:col-span-4 bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
          <div className="px-4 py-3.5 border-b border-slate-100 flex items-center justify-between">
            <div className="text-xs font-semibold text-slate-900 flex items-center gap-1.5">
              <History className="w-4 h-4 text-indigo-600" />
              历史版本与 Diff ({versions.length})
            </div>
          </div>

          {versions.length >= 2 && (
            <div className="p-3 bg-slate-50/80 border-b border-slate-100 flex items-center gap-2 text-xs">
              <select
                value={diffV1}
                onChange={(e) => setDiffV1(Number(e.target.value))}
                className="h-8 px-2 rounded-lg border border-slate-200 bg-white font-mono text-xs flex-1"
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.version_number}>
                    v{v.version_number}
                  </option>
                ))}
              </select>
              <span className="text-slate-400">对比</span>
              <select
                value={diffV2}
                onChange={(e) => setDiffV2(Number(e.target.value))}
                className="h-8 px-2 rounded-lg border border-slate-200 bg-white font-mono text-xs flex-1"
              >
                {versions.map((v) => (
                  <option key={v.id} value={v.version_number}>
                    v{v.version_number}
                  </option>
                ))}
              </select>
              <button
                onClick={() => void handleCompare(diffV1, diffV2)}
                className="h-8 px-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1 shrink-0"
              >
                <GitCompare className="w-3.5 h-3.5" />
                查看 Diff
              </button>
            </div>
          )}

          <div className="divide-y divide-slate-100 max-h-[520px] overflow-y-auto">
            {versions.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">暂无版本记录</div>
            ) : (
              [...versions]
                .sort((a, b) => b.version_number - a.version_number)
                .map((ver) => {
                  const isCurrent = minutes?.current_version === ver.version_number;
                  return (
                    <div key={ver.id} className="p-3.5 hover:bg-slate-50/70 transition-colors">
                      <div className="flex items-center justify-between gap-2 mb-1">
                        <div className="flex items-center gap-1.5">
                          <span
                            className={`px-2 py-0.5 rounded-md font-mono text-[11px] font-semibold ${
                              isCurrent
                                ? 'bg-indigo-600 text-white'
                                : 'bg-slate-100 text-slate-700'
                            }`}
                          >
                            v{ver.version_number}
                          </span>
                          {isCurrent && (
                            <span className="text-[10px] font-medium text-indigo-600">当前生效</span>
                          )}
                        </div>
                        <span className="text-[11px] text-slate-400 flex items-center gap-1">
                          <Clock className="w-3 h-3" />
                          {formatDateTime(ver.created_at).slice(5)}
                        </span>
                      </div>

                      <p className="text-xs text-slate-800 font-medium leading-snug">
                        {ver.change_note || '版本快照'}
                      </p>
                      <div className="flex items-center justify-between mt-2">
                        <span className="text-[11px] text-slate-500">
                          修改人：{ver.created_by || 'AI Agent'}
                        </span>
                        <div className="flex items-center gap-1.5">
                          {minutes && ver.version_number !== minutes.current_version && (
                            <button
                              onClick={() => void handleCompare(ver.version_number, minutes.current_version)}
                              className="px-2 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] text-slate-600 inline-flex items-center gap-1"
                            >
                              <GitCompare className="w-3 h-3" /> 对比当前
                            </button>
                          )}
                          {!isCurrent && (
                            <button
                              onClick={() => void handleRollback(ver.version_number)}
                              disabled={writePending}
                              className="px-2 py-1 rounded-md border border-amber-200 bg-amber-50 hover:bg-amber-100 text-[11px] text-amber-800 font-medium inline-flex items-center gap-1 disabled:opacity-50"
                            >
                              {rollingBack === ver.version_number ? (
                                <Loader2 className="w-3 h-3 animate-spin" />
                              ) : (
                                <RotateCcw className="w-3 h-3" />
                              )}
                              回滚到此版本
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })
            )}
          </div>
        </div>
      </div>

      {/* In-App HTML Print Report Preview Modal */}
      <Modal
        open={reportModalOpen}
        onClose={() => setReportModalOpen(false)}
        size="xl"
        title="打印版 HTML 会议纪要报告预览"
        subtitle={
          minutes
            ? `${minutes.title} · 版本 v${minutes.current_version} · 支持应用内直接打印、另存为 PDF 或导出独立 HTML 文件`
            : undefined
        }
        footer={
          <>
            <button
              type="button"
              onClick={() => setReportModalOpen(false)}
              className="px-4 py-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-600"
            >
              关闭
            </button>
            <button
              type="button"
              onClick={() => void handleSaveHtmlReport()}
              disabled={reportLoading || !reportHtml || savingHtml}
              className="px-4 py-2 rounded-xl border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {savingHtml ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />}
              另存为 HTML
            </button>
            <button
              type="button"
              onClick={handlePrintReport}
              disabled={reportLoading || !reportHtml}
              className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
            >
              <Printer className="w-3.5 h-3.5" />
              打印报告 / 另存 PDF
            </button>
          </>
        }
      >
        {reportLoading ? (
          <div className="py-20 flex items-center justify-center gap-2 text-slate-500 text-sm">
            <Loader2 className="w-5 h-5 animate-spin text-indigo-600" />
            正在生成排版报告预览...
          </div>
        ) : (
          <iframe
            ref={reportIframeRef}
            srcDoc={reportHtml}
            title="会议纪要打印版预览"
            className="w-full h-[66vh] rounded-xl border border-slate-200 bg-white"
          />
        )}
      </Modal>

      {/* Diff Modal */}
      <Modal
        open={diffModalOpen}
        onClose={() => setDiffModalOpen(false)}
        size="xl"
        title={`纪要版本差异对比：v${diffV1} → v${diffV2}`}
        subtitle="绿色行表示新增内容，红色行表示删除内容"
      >
        {diffLoading ? (
          <div className="py-12 flex items-center justify-center gap-2 text-slate-500 text-sm">
            <Loader2 className="w-4 h-4 animate-spin" /> 正在计算版本 Diff...
          </div>
        ) : diffResult ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {diffResult.added_lines != null && (
                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 font-mono">
                  +{diffResult.added_lines} 新增行
                </span>
              )}
              {diffResult.removed_lines != null && (
                <span className="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 border border-rose-200 font-mono">
                  -{diffResult.removed_lines} 删除行
                </span>
              )}
              {diffResult.title_changed && (
                <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200">
                  标题已变更
                </span>
              )}
              {diffResult.summary_changed && (
                <span className="px-2 py-0.5 rounded-full bg-violet-50 text-violet-700 border border-violet-200">
                  摘要已变更
                </span>
              )}
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-950 text-slate-100 p-4 overflow-x-auto max-h-[60vh] font-mono text-xs leading-relaxed">
              {diffResult.unified_diff ? (
                diffResult.unified_diff.split('\n').map((line, i) => {
                  let cls = 'text-slate-300';
                  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')) {
                    cls = 'text-sky-400 font-semibold';
                  } else if (line.startsWith('+')) {
                    cls = 'bg-emerald-950/80 text-emerald-300';
                  } else if (line.startsWith('-')) {
                    cls = 'bg-rose-950/80 text-rose-300';
                  }
                  return (
                    <div key={i} className={`px-2 py-0.5 whitespace-pre-wrap ${cls}`}>
                      {line || ' '}
                    </div>
                  );
                })
              ) : (
                <div className="text-slate-400 text-center py-6">两个版本正文内容完全一致</div>
              )}
            </div>
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

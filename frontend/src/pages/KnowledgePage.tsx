import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  RefreshCw,
  Upload,
  Plus,
  Pencil,
  Trash2,
  BookOpen,
  FileText,
  Sparkles,
  Tag,
  LayoutTemplate,
  Loader2,
  History,
  CheckCircle2,
  Wand2,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Layers,
  Hash,
  Check,
  Archive,
  Download,
  Eye,
} from 'lucide-react';
import { api } from '../api/client';
import type {
  GlossarySuggestion,
  GlossaryTerm,
  KnowledgeDocument,
  KnowledgeDocumentChunksResponse,
  KnowledgeStats,
  Meeting,
  MeetingTemplate,
  MinutesDocument,
  Organization,
  RagSearchResult,
} from '../types';
import { formatDateTime, RAG_SOURCE_META, safeJsonParse, SCENE_META } from '../utils/format';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';
import type { WorkbenchTab } from './WorkbenchPage';

type KnowledgeTab = 'project_doc' | 'historical_minutes' | 'glossary' | 'templates';

interface KnowledgePageProps {
  onOpenMeeting?: (meetingId: number, tab?: WorkbenchTab) => void;
}

const ALL_RAG_SOURCES = [
  { id: 'project_doc', label: '项目资料' },
  { id: 'historical_minutes', label: '历史纪要' },
  { id: 'glossary', label: '专业术语表' },
  { id: 'participant', label: '参会人信息' },
  { id: 'template', label: '会议模板' },
];

export const KnowledgePage: React.FC<KnowledgePageProps> = ({ onOpenMeeting }) => {
  const { notify } = useToast();
  const confirm = useConfirm();
  const uploadInputRef = useRef<HTMLInputElement | null>(null);
  const glossaryCsvInputRef = useRef<HTMLInputElement | null>(null);
  const [importingGlossaryCsv, setImportingGlossaryCsv] = useState(false);
  const [chunksModalOpen, setChunksModalOpen] = useState(false);
  const [chunksLoading, setChunksLoading] = useState(false);
  const [chunksPreview, setChunksPreview] = useState<KnowledgeDocumentChunksResponse | null>(null);

  const [activeTab, setActiveTab] = useState<KnowledgeTab>('project_doc');
  const [loading, setLoading] = useState(true);
  const [docs, setDocs] = useState<KnowledgeDocument[]>([]);
  const [glossary, setGlossary] = useState<GlossaryTerm[]>([]);
  const [templates, setTemplates] = useState<MeetingTemplate[]>([]);
  const [orgs, setOrgs] = useState<Organization[]>([]);
  const [meetings, setMeetings] = useState<Meeting[]>([]);
  const [publishedMinutes, setPublishedMinutes] = useState<MinutesDocument[]>([]);
  const [archivingMeetingId, setArchivingMeetingId] = useState<number | null>(null);
  const [stats, setStats] = useState<KnowledgeStats | null>(null);

  // RAG Hybrid Search Debugger
  const [ragQuery, setRagQuery] = useState('RAG 混合检索与术语纠偏方案');
  const [selectedSources, setSelectedSources] = useState<string[]>(ALL_RAG_SOURCES.map((s) => s.id));
  const [topK, setTopK] = useState(6);
  const [searching, setSearching] = useState(false);
  const [reindexing, setReindexing] = useState(false);
  const [ragResults, setRagResults] = useState<RagSearchResult[] | null>(null);
  const [expandedHitIdx, setExpandedHitIdx] = useState<number | null>(null);

  // Smart Glossary Mining Panel
  const [miningOpen, setMiningOpen] = useState(false);
  const [miningMeetingId, setMiningMeetingId] = useState<string>('');
  const [miningLoading, setMiningLoading] = useState(false);
  const [suggestions, setSuggestions] = useState<GlossarySuggestion[] | null>(null);
  const [adoptedTerms, setAdoptedTerms] = useState<Set<string>>(new Set());
  const [adoptingTerm, setAdoptingTerm] = useState<string | null>(null);

  // Sub-tab search filter
  const [filterText, setFilterText] = useState('');
  const [uploadingFile, setUploadingFile] = useState(false);

  // Document Modal
  const [docModalOpen, setDocModalOpen] = useState(false);
  const [editingDoc, setEditingDoc] = useState<KnowledgeDocument | null>(null);
  const [docForm, setDocForm] = useState({
    title: '',
    category: 'project_doc',
    content: '',
    tags: '',
    organization_id: '',
  });

  // Glossary Modal
  const [glossModalOpen, setGlossModalOpen] = useState(false);
  const [editingGloss, setEditingGloss] = useState<GlossaryTerm | null>(null);
  const [glossForm, setGlossForm] = useState({
    source_term: '',
    target_term: '',
    aliases: '',
    category: '技术架构',
    description: '',
    organization_id: '',
  });

  // Template Modal
  const [tplModalOpen, setTplModalOpen] = useState(false);
  const [editingTpl, setEditingTpl] = useState<MeetingTemplate | null>(null);
  const [tplForm, setTplForm] = useState({
    name: '',
    scene_type: 'meeting',
    description: '',
    sections_schema: '["会议背景", "核心议题讨论", "决议事项", "风险与阻塞", "行动待办"]',
    prompt_instructions: '',
    is_default: false,
  });

  const [saving, setSaving] = useState(false);

  const loadAll = async () => {
    setLoading(true);
    try {
      const [dList, gList, tList, oList, mList, pubMins, st] = await Promise.all([
        api.listKnowledgeDocs().catch(() => []),
        api.listGlossary().catch(() => []),
        api.listTemplates().catch(() => []),
        api.listOrganizations().catch(() => []),
        api.listMeetings().catch(() => []),
        api.listAdminMinutes({ status: 'published' }).catch(() => []),
        api.getKnowledgeStats().catch(() => null),
      ]);
      setDocs(dList);
      setGlossary(gList);
      setTemplates(tList);
      setOrgs(oList);
      setMeetings(mList);
      setPublishedMinutes(pubMins);
      if (mList.length > 0 && !miningMeetingId) {
        setMiningMeetingId(String(mList[0].id));
      }
      setStats(st);
    } catch (err) {
      notify(`加载知识库失败：${(err as Error).message}`, 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const toggleSource = (id: string) => {
    setSelectedSources((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const handleRagSearch = async (queryOverride?: string) => {
    const q = (queryOverride ?? ragQuery).trim();
    if (!q) return;
    if (queryOverride) setRagQuery(queryOverride);
    setSearching(true);
    setExpandedHitIdx(null);
    try {
      const res = await api.searchKnowledge({
        query: q,
        categories: selectedSources.length > 0 ? selectedSources : undefined,
        top_k: topK,
      });
      setRagResults(res.results || []);
      notify(`混合 RAG 检索完成，命中 ${(res.results || []).length} 条相关知识`, 'success');
    } catch (err) {
      notify(`检索失败：${(err as Error).message}`, 'error');
    } finally {
      setSearching(false);
    }
  };

  const handleReindex = async () => {
    setReindexing(true);
    try {
      const st = await api.reindexKnowledge();
      setStats(st);
      notify('知识库向量与 BM25 混合索引已重建', 'success');
    } catch (err) {
      notify(`重建索引失败：${(err as Error).message}`, 'error');
    } finally {
      setReindexing(false);
    }
  };

  const handleScanGlossary = async () => {
    if (!miningMeetingId) {
      notify('请先选择要扫描的会议', 'info');
      return;
    }
    setMiningLoading(true);
    setAdoptedTerms(new Set());
    try {
      const res = await api.suggestGlossary({ meeting_id: Number(miningMeetingId), limit: 12 });
      setSuggestions(res.suggestions || []);
      notify(
        `已完成 ${res.analyzed_chars} 字转写分析，挖掘出 ${(res.suggestions || []).length} 个候选专业术语`,
        'success'
      );
    } catch (err) {
      notify(`术语挖掘失败：${(err as Error).message}`, 'error');
    } finally {
      setMiningLoading(false);
    }
  };

  const handleAdoptSuggestion = async (item: GlossarySuggestion) => {
    setAdoptingTerm(item.source_term);
    try {
      await api.createGlossary({
        source_term: item.source_term,
        target_term: item.suggested_target_term || item.source_term,
        category: item.category || '专业术语',
        aliases: item.suggested_aliases || '',
        description: item.sample_context ? `上下文示例：${item.sample_context}` : '由智能术语挖掘一键收录',
        organization_id: orgs[0]?.id ?? null,
      });
      setAdoptedTerms((prev) => new Set(prev).add(item.source_term));
      await loadAll();
      notify(`已一键收录术语「${item.source_term}」并更新索引`, 'success');
    } catch (err) {
      notify(`收录失败：${(err as Error).message}`, 'error');
    } finally {
      setAdoptingTerm(null);
    }
  };

  const handleFileUpload = async (file: File) => {
    setUploadingFile(true);
    try {
      await api.uploadKnowledgeDoc(file, {
        category: activeTab === 'historical_minutes' ? 'historical_minutes' : 'project_doc',
        organization_id: orgs[0]?.id,
      });
      await loadAll();
      notify(`文件「${file.name}」已切片入库并更新索引`, 'success');
    } catch (err) {
      notify(`文件上传入库失败：${(err as Error).message}`, 'error');
    } finally {
      setUploadingFile(false);
    }
  };

  const handleGlossaryCsvImport = async (file: File) => {
    setImportingGlossaryCsv(true);
    try {
      const res = await api.importGlossaryCsv(file, orgs[0]?.id);
      await loadAll();
      notify(`CSV 导入完成：新增 ${res.created} 条、更新 ${res.updated} 条（跳过 ${res.skipped} 条）`, 'success');
    } catch (err) {
      notify(`导入术语 CSV 失败：${(err as Error).message}`, 'error');
    } finally {
      setImportingGlossaryCsv(false);
    }
  };

  const openChunksModal = async (doc: KnowledgeDocument) => {
    setChunksModalOpen(true);
    setChunksLoading(true);
    setChunksPreview(null);
    try {
      const data = await api.getKnowledgeDocChunks(doc.id);
      setChunksPreview(data);
    } catch (err) {
      notify(`读取文档切片失败：${(err as Error).message}`, 'error');
      setChunksModalOpen(false);
    } finally {
      setChunksLoading(false);
    }
  };

  // Document CRUD
  const openDocModal = (doc?: KnowledgeDocument) => {
    if (doc) {
      setEditingDoc(doc);
      setDocForm({
        title: doc.title,
        category: doc.category || 'project_doc',
        content: doc.content,
        tags: doc.tags || '',
        organization_id: doc.organization_id ? String(doc.organization_id) : '',
      });
    } else {
      setEditingDoc(null);
      setDocForm({
        title: '',
        category: activeTab === 'historical_minutes' ? 'historical_minutes' : 'project_doc',
        content: '',
        tags: '',
        organization_id: orgs[0] ? String(orgs[0].id) : '',
      });
    }
    setDocModalOpen(true);
  };

  const saveDoc = async () => {
    if (!docForm.title.trim() || !docForm.content.trim()) {
      notify('请填写标题和文档内容', 'error');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        title: docForm.title.trim(),
        category: docForm.category,
        content: docForm.content.trim(),
        tags: docForm.tags.trim() || undefined,
        organization_id: docForm.organization_id ? Number(docForm.organization_id) : null,
      };
      if (editingDoc) {
        await api.updateKnowledgeDoc(editingDoc.id, payload);
        notify('知识文档已更新', 'success');
      } else {
        await api.createKnowledgeDoc(payload);
        notify('知识文档已入库', 'success');
      }
      setDocModalOpen(false);
      await loadAll();
    } catch (err) {
      notify(`保存失败：${(err as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const deleteDoc = async (doc: KnowledgeDocument) => {
    const ok = await confirm({
      title: '删除知识文档',
      message: `确定删除知识文档「${doc.title}」吗？删除后将自动同步更新混合 RAG 索引。`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteKnowledgeDoc(doc.id);
      await loadAll();
      notify('已删除知识文档', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  // Glossary CRUD
  const openGlossModal = (term?: GlossaryTerm) => {
    if (term) {
      setEditingGloss(term);
      setGlossForm({
        source_term: term.source_term,
        target_term: term.target_term,
        aliases: term.aliases || '',
        category: term.category || '',
        description: term.description || '',
        organization_id: term.organization_id ? String(term.organization_id) : '',
      });
    } else {
      setEditingGloss(null);
      setGlossForm({
        source_term: '',
        target_term: '',
        aliases: '',
        category: '技术架构',
        description: '',
        organization_id: orgs[0] ? String(orgs[0].id) : '',
      });
    }
    setGlossModalOpen(true);
  };

  const saveGloss = async () => {
    if (!glossForm.source_term.trim() || !glossForm.target_term.trim()) {
      notify('请填写原词和目标译词', 'error');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        source_term: glossForm.source_term.trim(),
        target_term: glossForm.target_term.trim(),
        aliases: glossForm.aliases.trim() || undefined,
        category: glossForm.category.trim() || undefined,
        description: glossForm.description.trim() || undefined,
        organization_id: glossForm.organization_id ? Number(glossForm.organization_id) : null,
      };
      if (editingGloss) {
        await api.updateGlossary(editingGloss.id, payload);
        notify('术语词条已更新', 'success');
      } else {
        await api.createGlossary(payload);
        notify('术语词条已添加', 'success');
      }
      setGlossModalOpen(false);
      await loadAll();
    } catch (err) {
      notify(`保存失败：${(err as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const deleteGloss = async (g: GlossaryTerm) => {
    const ok = await confirm({
      title: '删除术语词条',
      message: `确定从术语表中删除「${g.source_term} → ${g.target_term}」吗？`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteGlossary(g.id);
      await loadAll();
      notify('已删除术语词条', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  // Template CRUD
  const openTplModal = (tpl?: MeetingTemplate) => {
    if (tpl) {
      setEditingTpl(tpl);
      setTplForm({
        name: tpl.name,
        scene_type: tpl.scene_type || 'meeting',
        description: tpl.description || '',
        sections_schema:
          typeof tpl.sections_schema === 'string'
            ? tpl.sections_schema
            : JSON.stringify(tpl.sections_schema || []),
        prompt_instructions: tpl.prompt_instructions || '',
        is_default: Boolean(tpl.is_default),
      });
    } else {
      setEditingTpl(null);
      setTplForm({
        name: '',
        scene_type: 'meeting',
        description: '',
        sections_schema: '["会议背景", "核心议题", "决议事项", "风险与阻塞", "行动待办"]',
        prompt_instructions: '输出结构严谨、语言精炼，明确标出每个待办的负责人与时间节点。',
        is_default: false,
      });
    }
    setTplModalOpen(true);
  };

  const saveTpl = async () => {
    if (!tplForm.name.trim()) {
      notify('请填写模板名称', 'error');
      return;
    }
    setSaving(true);
    try {
      const payload = {
        name: tplForm.name.trim(),
        scene_type: tplForm.scene_type,
        description: tplForm.description.trim() || undefined,
        sections_schema: tplForm.sections_schema.trim(),
        prompt_instructions: tplForm.prompt_instructions.trim() || undefined,
        is_default: tplForm.is_default,
      };
      if (editingTpl) {
        await api.updateTemplate(editingTpl.id, payload);
        notify('会议模板已更新', 'success');
      } else {
        await api.createTemplate(payload);
        notify('会议模板已创建', 'success');
      }
      setTplModalOpen(false);
      await loadAll();
    } catch (err) {
      notify(`保存失败：${(err as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const deleteTpl = async (tpl: MeetingTemplate) => {
    const ok = await confirm({
      title: '删除会议模板',
      message: `确定删除会议纪要模板「${tpl.name}」吗？`,
      confirmText: '确认删除',
      tone: 'danger',
    });
    if (!ok) return;
    try {
      await api.deleteTemplate(tpl.id);
      await loadAll();
      notify('已删除会议模板', 'info');
    } catch (err) {
      notify(`删除失败：${(err as Error).message}`, 'error');
    }
  };

  const projectDocs = useMemo(
    () =>
      docs.filter(
        (d) =>
          d.category !== 'historical_minutes' &&
          (!filterText.trim() ||
            d.title.toLowerCase().includes(filterText.toLowerCase()) ||
            d.content.toLowerCase().includes(filterText.toLowerCase()))
      ),
    [docs, filterText]
  );

  const historicalDocs = useMemo(
    () =>
      docs.filter(
        (d) =>
          d.category === 'historical_minutes' &&
          (!filterText.trim() ||
            d.title.toLowerCase().includes(filterText.toLowerCase()) ||
            d.content.toLowerCase().includes(filterText.toLowerCase()))
      ),
    [docs, filterText]
  );

  const archivedMeetingIds = useMemo(
    () =>
      new Set(
        docs
          .filter((d) => d.category === 'historical_minutes' && d.meeting_id)
          .map((d) => d.meeting_id!)
      ),
    [docs]
  );

  const unarchivedPublishedMinutes = useMemo(
    () =>
      publishedMinutes.filter(
        (m) =>
          !archivedMeetingIds.has(m.meeting_id) &&
          (!filterText.trim() ||
            m.title.toLowerCase().includes(filterText.toLowerCase()) ||
            (m.summary || '').toLowerCase().includes(filterText.toLowerCase()) ||
            (m.markdown_content || '').toLowerCase().includes(filterText.toLowerCase()))
      ),
    [publishedMinutes, archivedMeetingIds, filterText]
  );

  const handleArchivePublishedMinutes = async (meetingId: number) => {
    setArchivingMeetingId(meetingId);
    try {
      await api.archiveMinutesToKnowledge(meetingId);
      notify('已将该会议纪要固化为知识库文档', 'success');
      await loadAll();
    } catch (err) {
      notify(`固化失败：${(err as Error).message}`, 'error');
    } finally {
      setArchivingMeetingId(null);
    }
  };

  const filteredGlossary = useMemo(
    () =>
      glossary.filter(
        (g) =>
          !filterText.trim() ||
          g.source_term.toLowerCase().includes(filterText.toLowerCase()) ||
          g.target_term.toLowerCase().includes(filterText.toLowerCase()) ||
          (g.aliases || '').toLowerCase().includes(filterText.toLowerCase())
      ),
    [glossary, filterText]
  );

  const filteredTemplates = useMemo(
    () =>
      templates.filter(
        (t) =>
          !filterText.trim() ||
          t.name.toLowerCase().includes(filterText.toLowerCase()) ||
          (t.description || '').toLowerCase().includes(filterText.toLowerCase())
      ),
    [templates, filterText]
  );

  return (
    <div className="p-6 max-w-[1440px] w-full mx-auto space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-900 flex items-center gap-2">
            会议知识库中心
            <span className="px-2 py-0.5 rounded-full bg-violet-50 text-violet-700 border border-violet-200 text-[11px] font-medium">
              {stats?.scoring_mode?.includes('embedding')
                ? `Hybrid RAG · ${stats.embedding_provider === 'gemini' ? 'Gemini' : 'OpenAI'} (${stats.embedding_model || 'gemini-embedding-001'})${stats.rerank_enabled ? ' + Rerank' : ''}`
                : 'Hybrid RAG (BM25 + TF-IDF · 支持接入 Gemini 向量)'}
            </span>
          </h1>
          <p className="text-xs text-slate-500 mt-1">
            统一管理项目资料、历史纪要、专业术语表、参会人信息与会议模板 5 大知识源，支持智能术语挖掘与精准溯源
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setMiningOpen((v) => !v)}
            className={`h-9 px-3.5 rounded-xl border text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
              miningOpen
                ? 'bg-violet-600 border-violet-600 text-white shadow-sm'
                : 'bg-violet-50 hover:bg-violet-100 border-violet-200 text-violet-700'
            }`}
          >
            <Wand2 className="w-3.5 h-3.5" />
            智能术语挖掘
          </button>
          <button
            onClick={handleReindex}
            disabled={reindexing}
            className="h-9 px-3.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${reindexing ? 'animate-spin text-indigo-600' : ''}`} />
            重建索引
          </button>
        </div>
      </div>

      {/* Knowledge Insights & Hot Tags Strip */}
      {stats && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-5 grid grid-cols-3 gap-3">
            <div className="bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft">
              <div className="text-[11px] text-slate-500 flex items-center gap-1">
                <Layers className="w-3.5 h-3.5 text-indigo-500" /> 索引切片数
              </div>
              <div className="text-xl font-bold font-mono text-slate-900 mt-1">
                {stats.total_chunks ?? stats.total_documents ?? 0}
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">覆盖 5 大知识源</div>
            </div>
            <div className="bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft">
              <div className="text-[11px] text-slate-500 flex items-center gap-1">
                <FileText className="w-3.5 h-3.5 text-violet-500" /> 向量化覆盖
              </div>
              <div className="text-xl font-bold font-mono text-slate-900 mt-1">
                {stats.vector_coverage_pct != null ? `${Math.round(stats.vector_coverage_pct)}%` : `${Math.round(stats.avg_chunk_length ?? 0)}字`}
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                {stats.vectorized_chunks != null
                  ? `${stats.vectorized_chunks}/${stats.total_chunks ?? 0} 块已向量化 · 均长 ${Math.round(stats.avg_chunk_length ?? 0)} 字`
                  : 'Overlap 智能切片'}
              </div>
            </div>
            <div className="bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft">
              <div className="text-[11px] text-slate-500 flex items-center gap-1">
                <Tag className="w-3.5 h-3.5 text-emerald-500" /> 术语 / 模板
              </div>
              <div className="text-xl font-bold font-mono text-slate-900 mt-1">
                {glossary.length}
                <span className="text-xs font-normal text-slate-400"> / {templates.length}</span>
              </div>
              <div className="text-[10px] text-slate-400 mt-0.5">
                {(stats.glossary_by_category || []).length} 个专业分类
              </div>
            </div>
          </div>

          <div className="lg:col-span-7 bg-white rounded-2xl border border-slate-200/80 p-3.5 shadow-soft flex flex-col justify-center">
            <div className="text-[11px] font-semibold text-slate-600 flex items-center gap-1.5 mb-2">
              <Hash className="w-3.5 h-3.5 text-indigo-500" />
              热门知识标签云（点击标签即刻触发混合 RAG 检索）
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(stats.hot_tags || []).length > 0 ? (
                stats.hot_tags!.slice(0, 12).map((ht) => (
                  <button
                    key={ht.tag}
                    onClick={() => handleRagSearch(ht.tag)}
                    className="px-2.5 py-1 rounded-full bg-slate-50 hover:bg-indigo-50 border border-slate-200 hover:border-indigo-300 text-[11px] text-slate-700 hover:text-indigo-700 font-medium inline-flex items-center gap-1 transition-colors"
                  >
                    <span>#{ht.tag}</span>
                    <span className="text-[10px] font-mono text-slate-400">{ht.count}</span>
                  </button>
                ))
              ) : (
                <span className="text-xs text-slate-400">暂无标签统计</span>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Smart Glossary Mining Panel */}
      {miningOpen && (
        <section className="bg-gradient-to-br from-violet-50/70 to-indigo-50/50 rounded-2xl border border-violet-200/80 p-5 shadow-soft space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2.5">
              <div className="w-8 h-8 rounded-xl bg-violet-600 text-white flex items-center justify-center">
                <Wand2 className="w-4 h-4" />
              </div>
              <div>
                <h2 className="text-sm font-bold text-slate-900">智能术语挖掘与一键收录</h2>
                <p className="text-[11px] text-slate-600">
                  自动扫描会议转写中的技术缩写、英文专词与领域高频词，排除已有词条后推荐一键入库
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <select
                value={miningMeetingId}
                onChange={(e) => setMiningMeetingId(e.target.value)}
                className="h-9 px-3 rounded-xl border border-violet-200 bg-white text-xs text-slate-700 max-w-xs"
              >
                {meetings.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.title}
                  </option>
                ))}
              </select>
              <button
                onClick={handleScanGlossary}
                disabled={miningLoading || !miningMeetingId}
                className="h-9 px-4 rounded-xl bg-violet-600 hover:bg-violet-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
              >
                {miningLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                扫描候选术语
              </button>
            </div>
          </div>

          {suggestions !== null && (
            suggestions.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-500 bg-white/70 rounded-xl border border-violet-100">
                该会议转写中的所有高频专业术语均已收录至术语表！
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                {suggestions.map((sug) => {
                  const adopted = adoptedTerms.has(sug.source_term);
                  const busy = adoptingTerm === sug.source_term;
                  return (
                    <div
                      key={sug.source_term}
                      className="bg-white rounded-xl border border-violet-200/70 p-3.5 flex flex-col justify-between gap-2.5 shadow-sm"
                    >
                      <div className="space-y-1.5">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <span className="text-sm font-bold text-slate-900">{sug.source_term}</span>
                            <span className="mx-1.5 text-slate-300">→</span>
                            <span className="text-xs font-medium text-indigo-700">
                              {sug.suggested_target_term || '待补充译词'}
                            </span>
                          </div>
                          <span className="px-1.5 py-0.5 rounded bg-violet-50 text-violet-700 font-mono text-[10px] shrink-0">
                            频次 {sug.frequency}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                          <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
                            {sug.category || '专业术语'}
                          </span>
                          {sug.suggested_aliases && (
                            <span className="text-slate-400 truncate">别名：{sug.suggested_aliases}</span>
                          )}
                        </div>
                        {sug.sample_context && (
                          <p className="text-[11px] text-slate-500 line-clamp-2 bg-slate-50 rounded-lg p-2 border border-slate-100">
                            “{sug.sample_context}”
                          </p>
                        )}
                      </div>

                      <button
                        onClick={() => handleAdoptSuggestion(sug)}
                        disabled={adopted || busy}
                        className={`w-full h-8 rounded-lg text-xs font-medium inline-flex items-center justify-center gap-1.5 transition-colors ${
                          adopted
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200 cursor-default'
                            : 'bg-indigo-600 hover:bg-indigo-700 text-white'
                        }`}
                      >
                        {busy ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : adopted ? (
                          <>
                            <Check className="w-3.5 h-3.5" /> 已收录至术语表
                          </>
                        ) : (
                          <>
                            <Plus className="w-3.5 h-3.5" /> 一键收录
                          </>
                        )}
                      </button>
                    </div>
                  );
                })}
              </div>
            )
          )}
        </section>
      )}

      {/* Top Hybrid RAG Search Debugger */}
      <section className="bg-white rounded-2xl border border-indigo-200/70 shadow-card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="w-8 h-8 rounded-xl bg-gradient-to-br from-indigo-600 to-violet-600 text-white flex items-center justify-center">
              <Sparkles className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-slate-900">RAG 混合检索调试台</h2>
              <p className="text-[11px] text-slate-500">支持展开完整内容预览，并可一键跳转到关联的历史会议工作台</p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <span className="text-slate-500">Top-K：</span>
            <select
              value={topK}
              onChange={(e) => setTopK(Number(e.target.value))}
              className="h-8 px-2 rounded-lg border border-slate-200 bg-slate-50 font-mono text-xs"
            >
              <option value={5}>5</option>
              <option value={6}>6</option>
              <option value={10}>10</option>
              <option value={15}>15</option>
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[260px]">
            <Search className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={ragQuery}
              onChange={(e) => setRagQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleRagSearch()}
              placeholder="输入自然语言问题或关键词，例如：WebRTC 音频延迟优化、医学影像分割、SQL 安全..."
              className="w-full h-10 pl-10 pr-4 rounded-xl border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
            />
          </div>
          <button
            onClick={() => handleRagSearch()}
            disabled={searching || !ragQuery.trim()}
            className="h-10 px-5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-2 shadow-sm disabled:opacity-50"
          >
            {searching ? <Loader2 className="w-4 h-4 animate-spin" /> : <Search className="w-4 h-4" />}
            执行混合检索
          </button>
        </div>

        {/* 5 Knowledge Sources Selector */}
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-slate-500 font-medium">知识源范围：</span>
          {ALL_RAG_SOURCES.map((src) => {
            const checked = selectedSources.includes(src.id);
            return (
              <button
                key={src.id}
                onClick={() => toggleSource(src.id)}
                className={`px-3 py-1 rounded-full text-xs font-medium border inline-flex items-center gap-1.5 transition-all ${
                  checked
                    ? 'bg-indigo-50 border-indigo-300 text-indigo-700'
                    : 'bg-slate-50 border-slate-200 text-slate-400 hover:text-slate-600'
                }`}
              >
                <CheckCircle2 className={`w-3 h-3 ${checked ? 'text-indigo-600' : 'text-slate-300'}`} />
                {src.label}
              </button>
            );
          })}
        </div>

        {/* RAG Search Results */}
        {ragResults !== null && (
          <div className="pt-2 border-t border-slate-100 space-y-2.5">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>
                共命中 <strong className="text-indigo-700">{ragResults.length}</strong> 条最相关片段
              </span>
              <button
                onClick={() => setRagResults(null)}
                className="text-slate-400 hover:text-slate-700"
              >
                收起结果
              </button>
            </div>
            {ragResults.length === 0 ? (
              <div className="py-6 text-center text-xs text-slate-400">
                未匹配到相关知识片段，建议放宽知识源勾选或更换关键词
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {ragResults.map((hit, idx) => {
                  const meta = RAG_SOURCE_META[hit.source_type] || RAG_SOURCE_META.reference;
                  const pct = Math.min(100, Math.round(hit.score > 1 ? hit.score * 10 : hit.score * 100));
                  const isExpanded = expandedHitIdx === idx;
                  const fullPreview =
                    hit.full_content_preview ||
                    (hit.metadata?.full_content_preview as string | undefined) ||
                    hit.snippet;
                  const linkedMeetingId = hit.metadata?.meeting_id ? Number(hit.metadata.meeting_id) : null;

                  return (
                    <div
                      key={`${hit.source_type}-${hit.source_id}-${idx}`}
                      className="rounded-xl border border-slate-200/80 bg-slate-50/50 p-3.5 space-y-2 hover:border-indigo-200 transition-colors"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className="font-mono text-[11px] font-bold text-slate-400">#{idx + 1}</span>
                          <span className={`px-2 py-0.5 rounded-full text-[10px] font-medium border shrink-0 ${meta.badge}`}>
                            {meta.label}
                          </span>
                          <span className="text-xs font-semibold text-slate-900 truncate">{hit.title}</span>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <div className="w-12 h-1.5 rounded-full bg-slate-200 overflow-hidden">
                            <div
                              className="h-full bg-indigo-500 rounded-full"
                              style={{ width: `${Math.max(12, pct)}%` }}
                            />
                          </div>
                          <span className="font-mono text-[11px] font-semibold text-indigo-700">
                            {Number(hit.score).toFixed(3)}
                          </span>
                        </div>
                      </div>

                      <p
                        className={`text-xs text-slate-600 leading-relaxed whitespace-pre-wrap ${
                          isExpanded ? '' : 'line-clamp-3'
                        }`}
                      >
                        {isExpanded ? fullPreview : hit.snippet}
                      </p>

                      {((hit.highlights && hit.highlights.length > 0) ||
                        (hit.matched_terms && hit.matched_terms.length > 0)) && (
                        <div className="flex flex-wrap items-center gap-1 pt-0.5">
                          <span className="text-[10px] text-slate-400">命中词：</span>
                          {(hit.highlights || hit.matched_terms || []).slice(0, 6).map((kw, ki) => (
                            <span
                              key={ki}
                              className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200/70 text-[10px] font-medium"
                            >
                              {kw}
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="pt-1.5 border-t border-slate-200/60 flex items-center justify-between text-[11px]">
                        <button
                          type="button"
                          onClick={() => setExpandedHitIdx(isExpanded ? null : idx)}
                          className="text-indigo-600 hover:text-indigo-800 font-medium inline-flex items-center gap-1"
                        >
                          {isExpanded ? (
                            <>
                              <ChevronUp className="w-3 h-3" /> 收起完整预览
                            </>
                          ) : (
                            <>
                              <ChevronDown className="w-3 h-3" /> 展开完整预览
                            </>
                          )}
                        </button>

                        {linkedMeetingId && onOpenMeeting && (
                          <button
                            type="button"
                            onClick={() => onOpenMeeting(linkedMeetingId, 'minutes')}
                            className="px-2 py-0.5 rounded-md bg-violet-50 hover:bg-violet-100 text-violet-700 font-medium inline-flex items-center gap-1"
                          >
                            前往关联会议 <ExternalLink className="w-3 h-3" />
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </section>

      {/* Maintenance Tabs */}
      <section className="bg-white rounded-2xl border border-slate-200/80 shadow-soft overflow-hidden">
        <div className="px-4 pt-3 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-1 overflow-x-auto">
            {[
              { id: 'project_doc' as KnowledgeTab, label: '项目资料', count: projectDocs.length, icon: FileText },
              {
                id: 'historical_minutes' as KnowledgeTab,
                label: '历史纪要',
                count: historicalDocs.length + unarchivedPublishedMinutes.length,
                icon: History,
              },
              { id: 'glossary' as KnowledgeTab, label: '专业术语表', count: glossary.length, icon: Tag },
              { id: 'templates' as KnowledgeTab, label: '会议模板', count: templates.length, icon: LayoutTemplate },
            ].map((t) => {
              const Icon = t.icon;
              const active = activeTab === t.id;
              return (
                <button
                  key={t.id}
                  onClick={() => {
                    setActiveTab(t.id);
                    setFilterText('');
                  }}
                  className={`px-3.5 py-2.5 text-xs font-medium inline-flex items-center gap-1.5 border-b-2 transition-colors whitespace-nowrap ${
                    active
                      ? 'border-indigo-600 text-indigo-700'
                      : 'border-transparent text-slate-500 hover:text-slate-800'
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" />
                  {t.label}
                  <span className="px-1.5 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[10px] font-mono">
                    {t.count}
                  </span>
                </button>
              );
            })}
          </div>

          <div className="flex items-center gap-2 pb-2.5">
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={filterText}
                onChange={(e) => setFilterText(e.target.value)}
                placeholder="筛选当前列表..."
                className="h-8 pl-8 pr-3 w-48 rounded-lg border border-slate-200 text-xs"
              />
            </div>

            {(activeTab === 'project_doc' || activeTab === 'historical_minutes') && (
              <>
                <input
                  ref={uploadInputRef}
                  type="file"
                  accept=".txt,.md,.json,.csv,.pdf,.docx,.xlsx,.pptx"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) handleFileUpload(f);
                    e.target.value = '';
                  }}
                />
                <button
                  onClick={() => uploadInputRef.current?.click()}
                  disabled={uploadingFile}
                  title="支持 TXT / MD / PDF / DOCX / XLSX / PPTX / CSV / JSON"
                  className="h-8 px-3 rounded-lg border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                >
                  {uploadingFile ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                  上传文件入库
                </button>
                <button
                  onClick={() => openDocModal()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增资料
                </button>
              </>
            )}

            {activeTab === 'glossary' && (
              <>
                <input
                  ref={glossaryCsvInputRef}
                  type="file"
                  accept=".csv,text/csv"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) void handleGlossaryCsvImport(f);
                    e.target.value = '';
                  }}
                />
                <button
                  type="button"
                  onClick={() => glossaryCsvInputRef.current?.click()}
                  disabled={importingGlossaryCsv}
                  title="CSV 列：source_term, target_term, aliases, category, description"
                  className="h-8 px-3 rounded-lg border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                >
                  {importingGlossaryCsv ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                  CSV 批量导入
                </button>
                <button
                  onClick={() => openGlossModal()}
                  className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
                >
                  <Plus className="w-3.5 h-3.5" /> 新增术语
                </button>
              </>
            )}

            {activeTab === 'templates' && (
              <button
                onClick={() => openTplModal()}
                className="h-8 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1"
              >
                <Plus className="w-3.5 h-3.5" /> 新增模板
              </button>
            )}
          </div>
        </div>

        {/* Tab Body */}
        {loading ? (
          <div className="py-16 flex items-center justify-center gap-2 text-slate-500 text-sm">
            <Loader2 className="w-4 h-4 animate-spin" /> 加载中...
          </div>
        ) : activeTab === 'project_doc' || activeTab === 'historical_minutes' ? (
          <div className="divide-y divide-slate-100">
            {(activeTab === 'project_doc'
              ? projectDocs.length === 0
              : historicalDocs.length === 0 && unarchivedPublishedMinutes.length === 0) ? (
              <div className="py-14 text-center text-slate-400 text-xs">
                <BookOpen className="w-8 h-8 mx-auto mb-2 text-slate-300" />
                暂无该分类文档，点击右上角新增或上传文件入库
              </div>
            ) : (
              <>
                {(activeTab === 'project_doc' ? projectDocs : historicalDocs).map((doc) => (
                  <div key={doc.id} className="p-4 hover:bg-slate-50/70 transition-colors flex items-start justify-between gap-4">
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <h4 className="text-sm font-semibold text-slate-900">{doc.title}</h4>
                        {doc.source_filename && (
                          <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 font-mono text-[10px]">
                            {doc.source_filename}
                          </span>
                        )}
                        {doc.tags &&
                          doc.tags
                            .split(/[,，]/)
                            .map((tg) => tg.trim())
                            .filter(Boolean)
                            .map((tg, idx) => (
                              <span
                                key={`${tg}-${idx}`}
                                className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px]"
                              >
                                #{tg}
                              </span>
                            ))}
                      </div>
                      <p className="text-xs text-slate-600 leading-relaxed line-clamp-2 whitespace-pre-wrap">
                        {doc.content}
                      </p>
                      <div className="text-[11px] text-slate-400 flex items-center gap-3">
                        <span>更新于 {formatDateTime(doc.updated_at || doc.created_at)}</span>
                        {doc.meeting_id && onOpenMeeting && (
                          <button
                            onClick={() => onOpenMeeting(doc.meeting_id!, 'minutes')}
                            className="text-indigo-600 hover:underline inline-flex items-center gap-1"
                          >
                            查看关联会议 <ExternalLink className="w-3 h-3" />
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => void openChunksModal(doc)}
                        title="查看文档切片与向量化状态"
                        className="p-1.5 rounded-lg text-slate-400 hover:text-violet-600 hover:bg-violet-50"
                      >
                        <Eye className="w-3.5 h-3.5" />
                      </button>
                      {doc.has_attachment && (
                        <a
                          href={api.getKnowledgeDocDownloadUrl(doc.id)}
                          download={doc.source_filename || undefined}
                          title="下载原始上传文件"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-emerald-600 hover:bg-emerald-50"
                        >
                          <Download className="w-3.5 h-3.5" />
                        </a>
                      )}
                      <button
                        onClick={() => openDocModal(doc)}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-indigo-50"
                      >
                        <Pencil className="w-3.5 h-3.5" />
                      </button>
                      <button
                        onClick={() => deleteDoc(doc)}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))}

                {activeTab === 'historical_minutes' &&
                  unarchivedPublishedMinutes.map((mdoc) => (
                    <div
                      key={`published-minutes-${mdoc.id}`}
                      className="p-4 hover:bg-emerald-50/30 transition-colors flex items-start justify-between gap-4"
                    >
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <h4 className="text-sm font-semibold text-slate-900">{mdoc.title}</h4>
                          <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-medium">
                            已发布会议纪要 · 已纳入 RAG 索引
                          </span>
                          <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 font-mono text-[10px]">
                            v{mdoc.current_version}
                          </span>
                        </div>
                        <p className="text-xs text-slate-600 leading-relaxed line-clamp-2 whitespace-pre-wrap">
                          {mdoc.summary || mdoc.markdown_content}
                        </p>
                        <div className="text-[11px] text-slate-400 flex items-center gap-3">
                          <span>更新于 {formatDateTime(mdoc.updated_at || mdoc.created_at)}</span>
                          {onOpenMeeting && (
                            <button
                              onClick={() => onOpenMeeting(mdoc.meeting_id, 'minutes')}
                              className="text-indigo-600 hover:underline inline-flex items-center gap-1"
                            >
                              查看关联会议 <ExternalLink className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          onClick={() => void handleArchivePublishedMinutes(mdoc.meeting_id)}
                          disabled={archivingMeetingId === mdoc.meeting_id}
                          className="h-8 px-2.5 rounded-lg border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
                        >
                          {archivingMeetingId === mdoc.meeting_id ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <Archive className="w-3.5 h-3.5" />
                          )}
                          固化为知识库文档
                        </button>
                      </div>
                    </div>
                  ))}
              </>
            )}
          </div>
        ) : activeTab === 'glossary' ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold text-slate-500 uppercase">
                  <th className="py-2.5 px-4">标准原词</th>
                  <th className="py-2.5 px-4">对应译词</th>
                  <th className="py-2.5 px-4">常见 ASR 误识别别名</th>
                  <th className="py-2.5 px-4">分类</th>
                  <th className="py-2.5 px-4">术语释义</th>
                  <th className="py-2.5 px-4 text-right w-24">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {filteredGlossary.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-14 text-center text-slate-400">
                      <Tag className="w-8 h-8 mx-auto mb-2 text-slate-300" />
                      <p className="text-sm font-medium text-slate-600">暂无匹配的专业术语词条</p>
                      <p className="text-xs mt-1">可调整搜索关键词，或使用顶部「智能术语挖掘」与「新增术语」添加</p>
                    </td>
                  </tr>
                ) : (
                  filteredGlossary.map((g) => (
                    <tr key={g.id} className="hover:bg-slate-50/70">
                      <td className="py-3 px-4 font-semibold text-slate-900">{g.source_term}</td>
                      <td className="py-3 px-4 text-indigo-700 font-medium">{g.target_term}</td>
                      <td className="py-3 px-4">
                        {g.aliases ? (
                          <div className="flex flex-wrap gap-1">
                            {g.aliases
                              .split(/[,，]/)
                              .map((a) => a.trim())
                              .filter(Boolean)
                              .map((a, idx) => (
                                <span
                                  key={`${a}-${idx}`}
                                  className="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-100 text-[10px]"
                                >
                                  {a}
                                </span>
                              ))}
                          </div>
                        ) : (
                          <span className="text-slate-300">—</span>
                        )}
                      </td>
                      <td className="py-3 px-4">
                        <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[11px]">
                          {g.category || '通用'}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-slate-600 max-w-xs truncate">{g.description || '—'}</td>
                      <td className="py-3 px-4 text-right">
                        <div className="inline-flex items-center gap-1">
                          <button
                            onClick={() => openGlossModal(g)}
                            className="p-1.5 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-indigo-50"
                          >
                            <Pencil className="w-3.5 h-3.5" />
                          </button>
                          <button
                            onClick={() => deleteGloss(g)}
                            className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        ) : filteredTemplates.length === 0 ? (
          <div className="py-14 text-center text-slate-400 text-xs">
            <LayoutTemplate className="w-8 h-8 mx-auto mb-2 text-slate-300" />
            <p className="text-sm font-medium text-slate-600">暂无匹配的会议纪要模板</p>
            <p className="mt-1">可清空筛选关键词，或点击右上角「新增模板」创建自定义模板</p>
          </div>
        ) : (
          <div className="p-4 grid grid-cols-1 md:grid-cols-2 gap-4">
            {filteredTemplates.map((tpl) => {
              const scene = SCENE_META[tpl.scene_type] || SCENE_META.meeting;
              const schemaText =
                typeof tpl.sections_schema === 'string'
                  ? tpl.sections_schema
                  : JSON.stringify(tpl.sections_schema || []);
              return (
                <div
                  key={tpl.id}
                  className="rounded-xl border border-slate-200/80 p-4 bg-white hover:border-indigo-200 transition-colors flex flex-col justify-between gap-3"
                >
                  <div className="space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-2 flex-wrap">
                        <h4 className="text-sm font-bold text-slate-900">{tpl.name}</h4>
                        <span className={`px-2 py-0.5 rounded-full text-[10px] border ${scene.bg} ${scene.color} ${scene.border}`}>
                          {scene.label}
                        </span>
                        {tpl.is_default && (
                          <span className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700 text-[10px] font-medium">
                            默认模板
                          </span>
                        )}
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          onClick={() => openTplModal(tpl)}
                          className="p-1.5 rounded-lg text-slate-400 hover:text-indigo-600 hover:bg-indigo-50"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          onClick={() => deleteTpl(tpl)}
                          className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>
                    {tpl.description && <p className="text-xs text-slate-500">{tpl.description}</p>}
                    <div className="rounded-lg bg-slate-50 p-2.5 border border-slate-100 text-[11px]">
                      <div className="text-slate-400 font-medium mb-1.5">章节结构 Schema</div>
                      {(() => {
                        const parsed = safeJsonParse<unknown[]>(tpl.sections_schema, []);
                        if (Array.isArray(parsed) && parsed.length > 0) {
                          return (
                            <div className="flex flex-wrap gap-1.5">
                              {parsed.map((item, idx) => {
                                const title =
                                  typeof item === 'string'
                                    ? item
                                    : String(
                                        (item as Record<string, unknown>).title ||
                                          (item as Record<string, unknown>).name ||
                                          `章节${idx + 1}`
                                      );
                                return (
                                  <span
                                    key={idx}
                                    className="px-2 py-0.5 rounded-md bg-white border border-slate-200 text-slate-700 font-medium"
                                  >
                                    {idx + 1}. {title}
                                  </span>
                                );
                              })}
                            </div>
                          );
                        }
                        return <div className="font-mono text-slate-700 break-all">{schemaText}</div>;
                      })()}
                    </div>
                    {tpl.prompt_instructions && (
                      <div className="text-xs text-slate-600 bg-indigo-50/40 rounded-lg p-2.5 border border-indigo-100/80">
                        <span className="font-medium text-indigo-700">提示词指令：</span>
                        {tpl.prompt_instructions}
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Document Modal */}
      <Modal
        open={docModalOpen}
        onClose={() => setDocModalOpen(false)}
        size="lg"
        title={editingDoc ? '编辑知识文档' : '新增知识文档'}
        footer={
          <>
            <button onClick={() => setDocModalOpen(false)} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">
              取消
            </button>
            <button
              onClick={saveDoc}
              disabled={saving}
              className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium inline-flex items-center gap-1.5"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} 保存
            </button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">文档标题 *</label>
              <input
                type="text"
                value={docForm.title}
                onChange={(e) => setDocForm({ ...docForm, title: e.target.value })}
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">文档分类</label>
              <select
                value={docForm.category}
                onChange={(e) => setDocForm({ ...docForm, category: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="project_doc">项目资料 (project_doc)</option>
                <option value="historical_minutes">历史纪要 (historical_minutes)</option>
                <option value="reference">参考规范 (reference)</option>
              </select>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">标签（逗号分隔）</label>
              <input
                type="text"
                value={docForm.tags}
                onChange={(e) => setDocForm({ ...docForm, tags: e.target.value })}
                placeholder="例如：架构, RAG, Q4规划"
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">所属组织</label>
              <select
                value={docForm.organization_id}
                onChange={(e) => setDocForm({ ...docForm, organization_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">全局共享</option>
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">文档正文 *</label>
            <textarea
              rows={9}
              value={docForm.content}
              onChange={(e) => setDocForm({ ...docForm, content: e.target.value })}
              placeholder="输入项目设计文档、历史会议纪要或参考规范内容..."
              className="w-full p-3 rounded-xl border border-slate-200 leading-relaxed"
            />
          </div>
        </div>
      </Modal>

      {/* Glossary Modal */}
      <Modal
        open={glossModalOpen}
        onClose={() => setGlossModalOpen(false)}
        title={editingGloss ? '编辑术语词条' : '新增专业术语'}
        footer={
          <>
            <button onClick={() => setGlossModalOpen(false)} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">
              取消
            </button>
            <button
              onClick={saveGloss}
              disabled={saving}
              className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium inline-flex items-center gap-1.5"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} 保存
            </button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">标准原词 *</label>
              <input
                type="text"
                value={glossForm.source_term}
                onChange={(e) => setGlossForm({ ...glossForm, source_term: e.target.value })}
                placeholder="例如：RAG"
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">目标译词 *</label>
              <input
                type="text"
                value={glossForm.target_term}
                onChange={(e) => setGlossForm({ ...glossForm, target_term: e.target.value })}
                placeholder="例如：检索增强生成"
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">常见 ASR 误识别别名（逗号分隔）</label>
            <input
              type="text"
              value={glossForm.aliases}
              onChange={(e) => setGlossForm({ ...glossForm, aliases: e.target.value })}
              placeholder="例如：拉格, 阿瑞吉, R A G"
              className="w-full h-9 px-3 rounded-lg border border-slate-200"
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">术语分类</label>
              <input
                type="text"
                value={glossForm.category}
                onChange={(e) => setGlossForm({ ...glossForm, category: e.target.value })}
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">所属组织</label>
              <select
                value={glossForm.organization_id}
                onChange={(e) => setGlossForm({ ...glossForm, organization_id: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="">全局通用</option>
                {orgs.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.name}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">释义说明</label>
            <textarea
              rows={3}
              value={glossForm.description}
              onChange={(e) => setGlossForm({ ...glossForm, description: e.target.value })}
              className="w-full p-2.5 rounded-lg border border-slate-200"
            />
          </div>
        </div>
      </Modal>

      {/* Template Modal */}
      <Modal
        open={tplModalOpen}
        onClose={() => setTplModalOpen(false)}
        size="lg"
        title={editingTpl ? '编辑会议纪要模板' : '新增会议纪要模板'}
        footer={
          <>
            <button onClick={() => setTplModalOpen(false)} className="px-4 py-2 rounded-xl border border-slate-200 text-xs">
              取消
            </button>
            <button
              onClick={saveTpl}
              disabled={saving}
              className="px-4 py-2 rounded-xl bg-indigo-600 text-white text-xs font-medium inline-flex items-center gap-1.5"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} 保存
            </button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block font-medium text-slate-700 mb-1">模板名称 *</label>
              <input
                type="text"
                value={tplForm.name}
                onChange={(e) => setTplForm({ ...tplForm, name: e.target.value })}
                className="w-full h-9 px-3 rounded-lg border border-slate-200"
              />
            </div>
            <div>
              <label className="block font-medium text-slate-700 mb-1">适用场景</label>
              <select
                value={tplForm.scene_type}
                onChange={(e) => setTplForm({ ...tplForm, scene_type: e.target.value })}
                className="w-full h-9 px-2.5 rounded-lg border border-slate-200 bg-white"
              >
                <option value="meeting">项目会议</option>
                <option value="classroom">课程培训</option>
                <option value="interview">客户访谈</option>
              </select>
            </div>
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">模板简介</label>
            <input
              type="text"
              value={tplForm.description}
              onChange={(e) => setTplForm({ ...tplForm, description: e.target.value })}
              className="w-full h-9 px-3 rounded-lg border border-slate-200"
            />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">章节结构（JSON 数组）</label>
            <textarea
              rows={3}
              value={tplForm.sections_schema}
              onChange={(e) => setTplForm({ ...tplForm, sections_schema: e.target.value })}
              className="w-full p-2.5 rounded-lg border border-slate-200 font-mono"
            />
          </div>
          <div>
            <label className="block font-medium text-slate-700 mb-1">Agent 提示词指令</label>
            <textarea
              rows={4}
              value={tplForm.prompt_instructions}
              onChange={(e) => setTplForm({ ...tplForm, prompt_instructions: e.target.value })}
              className="w-full p-2.5 rounded-lg border border-slate-200"
            />
          </div>
          <label className="inline-flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={tplForm.is_default}
              onChange={(e) => setTplForm({ ...tplForm, is_default: e.target.checked })}
              className="rounded border-slate-300 text-indigo-600"
            />
            设为该场景默认模板
          </label>
        </div>
      </Modal>

      {/* Document Chunks & Vector Preview Modal */}
      <Modal
        open={chunksModalOpen}
        onClose={() => setChunksModalOpen(false)}
        size="lg"
        title={chunksPreview ? `文档切片与向量状态 · ${chunksPreview.title}` : '文档切片与向量状态'}
        subtitle={
          chunksPreview
            ? `共 ${chunksPreview.total_chunks} 个切片 · 已向量化 ${chunksPreview.vectorized_chunks}/${chunksPreview.total_chunks} · 引擎：${chunksPreview.embedding_provider} (${chunksPreview.embedding_model})`
            : undefined
        }
      >
        {chunksLoading ? (
          <div className="py-12 flex items-center justify-center gap-2 text-slate-500 text-xs">
            <Loader2 className="w-4 h-4 animate-spin" /> 正在加载文档切片...
          </div>
        ) : chunksPreview ? (
          <div className="space-y-2.5 max-h-[60vh] overflow-y-auto pr-1 text-xs">
            {chunksPreview.chunks.map((ch) => (
              <div key={ch.chunk_id} className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3 space-y-1.5">
                <div className="flex items-center justify-between gap-2 text-[11px]">
                  <span className="font-mono font-semibold text-indigo-700">Chunk #{ch.index + 1}</span>
                  <div className="flex items-center gap-2">
                    <span className="text-slate-500 font-mono">{ch.length} 字</span>
                    {ch.has_embedding ? (
                      <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-mono">
                        已向量化 · {ch.embedding_dim}d
                      </span>
                    ) : (
                      <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-500 border border-slate-200 text-[10px]">
                        仅词法索引（配置 Gemini Key 后重建即可向量化）
                      </span>
                    )}
                  </div>
                </div>
                <p className="text-slate-700 leading-relaxed whitespace-pre-wrap">{ch.text}</p>
              </div>
            ))}
          </div>
        ) : null}
      </Modal>
    </div>
  );
};

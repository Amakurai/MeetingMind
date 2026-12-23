import React, { useEffect, useRef, useState } from 'react';
import {
  Save,
  Loader2,
  RefreshCw,
  PlugZap,
  RotateCcw,
  CheckCircle2,
  AlertCircle,
  FolderOpen,
  HardDriveDownload,
  HardDrive,
  Database,
  Cpu,
  Mic,
  Sparkles,
  Mail,
} from 'lucide-react';
import { api } from '../api/client';
import type { HealthInfo, SystemSettings, TestConnectionResult } from '../types';
import {
  backupDatabase,
  formatBytes,
  getDesktopAppInfo,
  openDataDirectory,
  type DesktopAppInfo,
} from '../utils/desktop';
import { useToast } from '../components/Toast';
import { useConfirm } from '../components/ConfirmDialog';

function KeyInput({
  label,
  stored,
  value,
  onChange,
}: {
  label: string;
  stored?: boolean;
  value?: string;
  onChange: (value?: string) => void;
}) {
  const clearing = stored && value === '';
  return (
    <div>
      <div className="flex justify-between items-center mb-1">
        <label htmlFor={label} className="font-medium text-slate-700">
          {label}
        </label>
        {stored && (
          <button
            type="button"
            className="text-xs text-indigo-600 hover:underline"
            onClick={() => onChange(clearing ? undefined : '')}
          >
            {clearing ? '撤销清除' : '清除已保存的密钥'}
          </button>
        )}
      </div>
      <input
        id={label}
        type="password"
        autoComplete="new-password"
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value || undefined)}
        placeholder={clearing ? '保存后将清除密钥' : stored ? '已配置，留空保留原密钥' : '未配置'}
        className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
      />
    </div>
  );
}

interface SettingsPageProps {
  onHealthChanged?: () => void;
  embedded?: boolean;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({
  onHealthChanged,
  embedded = false,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [healthInfo, setHealthInfo] = useState<HealthInfo | null>(null);
  const [desktopInfo, setDesktopInfo] = useState<DesktopAppInfo | null>(null);
  const [backingUp, setBackingUp] = useState(false);

  const savedSettings = useRef<SystemSettings | null>(null);
  const [settings, setSettings] = useState<SystemSettings>({
    llm_base_url: 'https://api.deepseek.com/v1',
    llm_model: 'deepseek-flash',
    asr_mode: 'local',
  });

  const [testingTarget, setTestingTarget] = useState<'llm' | 'embedding' | 'asr' | null>(null);
  const [connResult, setConnResult] = useState<TestConnectionResult | null>(null);
  const [resettingDemo, setResettingDemo] = useState(false);

  const loadSettings = async () => {
    setLoading(true);
    try {
      const [hlth, st] = await Promise.all([
        api.health().catch(() => null),
        api.getSettings().catch(() => null),
      ]);
      setHealthInfo(hlth);
      if (st) {
        savedSettings.current = st;
        setSettings(st);
      } else {
        notify('未能读取系统设置，请刷新后重试', 'error');
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadSettings();
  }, []);

  useEffect(() => {
    const syncDesktopInfo = () => {
      void getDesktopAppInfo().then((info) => {
        if (info) setDesktopInfo(info);
      });
    };
    syncDesktopInfo();
    window.addEventListener('pywebviewready', syncDesktopInfo);
    return () => window.removeEventListener('pywebviewready', syncDesktopInfo);
  }, []);

  const saveSettings = async () => {
    setSaving(true);
    try {
      const saved = savedSettings.current;
      if (!saved) {
        notify('设置尚未加载，请刷新后重试', 'error');
        return;
      }
      const changes = Object.fromEntries(
        Object.entries(settings).filter(([key, value]) => value !== saved[key as keyof SystemSettings])
      );
      const updated = await api.updateSettings(changes);
      savedSettings.current = updated;
      setSettings(updated);
      const latestHealth = await api.health().catch(() => null);
      if (latestHealth) setHealthInfo(latestHealth);
      onHealthChanged?.();
      notify('系统配置已保存并立即生效', 'success');
    } catch (e) {
      notify(`保存失败：${(e as Error).message}`, 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleTestConnection = async (target: 'llm' | 'embedding' | 'asr' = 'llm') => {
    setTestingTarget(target);
    try {
      const res = await api.testConnection({
        target,
        llm_base_url: settings.llm_base_url || undefined,
        llm_api_key: settings.llm_api_key,
        llm_model: settings.llm_model || undefined,
        embedding_provider: settings.embedding_provider || undefined,
        embedding_base_url: settings.embedding_base_url || undefined,
        embedding_api_key: settings.embedding_api_key,
        embedding_model: settings.embedding_model || undefined,
        asr_mode: settings.asr_mode || undefined,
        asr_app_id: settings.asr_app_id || undefined,
        asr_base_url: settings.asr_base_url || undefined,
        asr_api_key: settings.asr_api_key,
        asr_model: settings.asr_model || undefined,
      });
      setConnResult(res);
      notify(
        res.ok ? `连通性检测通过（${res.latency_ms}ms）` : `连通性异常：${res.message}`,
        res.ok ? 'success' : 'error'
      );
    } catch (err) {
      notify(`测试连通性失败：${(err as Error).message}`, 'error');
    } finally {
      setTestingTarget(null);
    }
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

  const handleResetDemo = async () => {
    const ok = await confirm({
      title: '恢复初始预置样例数据',
      message:
        '将永久删除现有会议、录音、纪要、待办、知识库和已保存的系统设置，并重新初始化系统预置样例数据。数据库备份不包含录音。确定继续吗？',
      confirmText: '清空当前数据并初始化',
      tone: 'danger',
    });
    if (!ok) return;
    setResettingDemo(true);
    try {
      await api.resetDemoData();
      await loadSettings();
      onHealthChanged?.();
      notify('系统预置样例数据已重新初始化', 'success');
    } catch (err) {
      notify(`初始化样例数据失败：${(err as Error).message}`, 'error');
    } finally {
      setResettingDemo(false);
    }
  };

  const asrLabel =
    settings.asr_mode === 'doubao_asr'
      ? settings.has_asr_api_key
        ? '豆包语音 2.0 (已就绪)'
        : '豆包语音 2.0 (待填 Key)'
      : settings.asr_mode === 'openai_whisper'
        ? settings.has_asr_api_key || settings.has_llm_api_key
          ? '云端 Whisper (已配置)'
          : '云端 Whisper (待填 Key)'
        : settings.has_offline_model
          ? '内置离线 Whisper'
          : '本地录音分段';

  const scrollToSection = (sectionId: string) => {
    const el =
      document.getElementById(sectionId) ||
      document.querySelector(`[data-section="${sectionId}"]`);
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  };

  const statusCards = [
    {
      label: '对话与纪要模型 (LLM)',
      value: settings.has_llm_api_key ? settings.llm_model || '已配置' : '本地离线引擎',
      sub: settings.has_llm_api_key ? '外部大模型已就绪' : '点击直达填写 API Key',
      ok: Boolean(settings.has_llm_api_key),
      icon: Cpu,
      targetId: 'settings-sec-llm',
    },
    {
      label: '语音识别引擎 (ASR)',
      value: asrLabel,
      sub: `播报音色：${settings.tts_voice || 'zh-CN-XiaoxiaoNeural'}`,
      ok: Boolean(
        (settings.asr_mode === 'doubao_asr' && settings.has_asr_api_key) ||
          (settings.asr_mode === 'openai_whisper' && (settings.has_asr_api_key || settings.has_llm_api_key)) ||
          settings.has_offline_model
      ),
      icon: Mic,
      targetId: 'settings-sec-asr',
    },
    {
      label: 'RAG 向量检索',
      value: settings.has_embedding_api_key ? settings.embedding_model || '云端向量' : 'BM25 + TF-IDF',
      sub: settings.has_embedding_api_key ? '稠密向量 RRF 混合召回' : '点击配置 Gemini 向量增强召回',
      ok: Boolean(settings.has_embedding_api_key),
      icon: Sparkles,
      targetId: 'settings-sec-rag',
    },
    {
      label: '存储与邮件直发',
      value: healthInfo?.db_dialect === 'mysql' ? 'MySQL 8.0' : 'SQLite 本地库',
      sub: settings.has_smtp_configured ? 'SMTP 邮件直发已就绪' : '点击配置 SMTP 或导出 .eml',
      ok: true,
      icon: Mail,
      targetId: 'settings-sec-ops',
    },
  ];

  const body = (
    <div className="space-y-5">
      {/* Live Engine Readiness Strip (clickable quick-jump cards) */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        {statusCards.map((c) => {
          const Icon = c.icon;
          return (
            <button
              type="button"
              key={c.label}
              onClick={() => scrollToSection(c.targetId)}
              title={`点击跳转至「${c.label}」配置区`}
              className="text-left bg-white rounded-2xl border border-slate-200/80 hover:border-indigo-300 hover:bg-indigo-50/30 p-3.5 shadow-soft flex items-start justify-between gap-3 transition-colors"
            >
              <div className="min-w-0">
                <div className="text-[11px] text-slate-500 font-medium">{c.label}</div>
                <div className="text-sm font-bold text-slate-900 mt-1 truncate font-mono">{c.value}</div>
                <div className="text-[11px] text-slate-400 mt-0.5 truncate">{c.sub}</div>
              </div>
              <div
                className={`w-8 h-8 rounded-xl flex items-center justify-center shrink-0 ${
                  c.ok ? 'bg-emerald-50 text-emerald-600' : 'bg-amber-50 text-amber-600'
                }`}
              >
                <Icon className="w-4 h-4" />
              </div>
            </button>
          );
        })}
      </div>

      {/* Main Settings Layout */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-soft p-6 grid grid-cols-1 lg:grid-cols-12 gap-6 text-xs">
        <div id="settings-sec-llm" className="lg:col-span-7 space-y-5">
          <div>
            <h3 className="text-sm font-bold text-slate-900">大模型、向量模型与语音转写引擎配置</h3>
            <p className="text-slate-500 mt-1">
              对话模型（LLM）、向量检索模型（Embedding）与语音识别引擎（ASR）分别独立配置；未配置外部 API 时自动运行本地离线规则与 BM25+TF-IDF 混合检索引擎。
            </p>
            <div className="mt-2.5 flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-medium text-slate-500">快捷预设：</span>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    llm_base_url: 'https://api.deepseek.com/v1',
                    llm_model: 'deepseek-flash',
                  });
                  notify('已填入 DeepSeek V4.1 Flash (deepseek-flash) 预设，请补充 API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-indigo-200 bg-indigo-50/70 hover:bg-indigo-100 text-indigo-700 font-medium text-[11px]"
              >
                DeepSeek V4.1 Flash (LLM)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    llm_base_url: 'https://api.deepseek.com/v1',
                    llm_model: 'deepseek-v4-pro',
                  });
                  notify('已填入 DeepSeek V4 Pro (deepseek-v4-pro) 深度推理预设，请补充 API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-indigo-200 bg-indigo-50/40 hover:bg-indigo-100 text-indigo-700 font-medium text-[11px]"
              >
                DeepSeek V4 Pro (推理)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    llm_base_url: 'https://api.openai.com/v1',
                    llm_model: 'gpt-4o-mini',
                  });
                  notify('已填入 OpenAI (LLM) 预设，请补充 API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 font-medium text-[11px]"
              >
                OpenAI (LLM)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    embedding_provider: 'gemini',
                    embedding_base_url: 'https://generativelanguage.googleapis.com/v1beta',
                    embedding_model: 'gemini-embedding-001',
                  });
                  notify('已填入 Google Gemini 向量预设 (gemini-embedding-001)，请填写 Gemini API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-violet-200 bg-violet-50/70 hover:bg-violet-100 text-violet-700 font-medium text-[11px]"
              >
                Google Gemini 向量 (RAG)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    asr_mode: 'doubao_asr',
                    asr_base_url: 'https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash',
                    asr_model: 'volc.seedasr.auc',
                  });
                  notify('已填入豆包语音 2.0 (volc.seedasr.auc) 预设，请补充 API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-emerald-200 bg-emerald-50/70 hover:bg-emerald-100 text-emerald-700 font-medium text-[11px]"
              >
                豆包语音 2.0 Flash (ASR)
              </button>
              <button
                type="button"
                onClick={() => {
                  setSettings({
                    ...settings,
                    asr_mode: 'openai_whisper',
                    asr_base_url: 'https://api.openai.com/v1',
                    asr_model: 'whisper-1',
                  });
                  notify('已填入 OpenAI Whisper (ASR) 预设，请补充 API Key 后保存', 'info');
                }}
                className="px-2.5 py-1 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 font-medium text-[11px]"
              >
                OpenAI Whisper (ASR)
              </button>
            </div>
          </div>

          <div className="space-y-3.5">
            <div>
              <label className="block font-medium text-slate-700 mb-1">LLM Base URL</label>
              <input
                type="text"
                value={settings.llm_base_url}
                onChange={(e) => setSettings({ ...settings, llm_base_url: e.target.value })}
                placeholder="https://api.openai.com/v1"
                className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
              />
            </div>

            <KeyInput
              label="LLM API Key"
              stored={settings.has_llm_api_key}
              value={settings.llm_api_key}
              onChange={(value) => setSettings({ ...settings, llm_api_key: value })}
            />

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
              <div>
                <label className="block font-medium text-slate-700 mb-1">默认模型 (LLM Model)</label>
                <input
                  type="text"
                  value={settings.llm_model}
                  onChange={(e) => setSettings({ ...settings, llm_model: e.target.value })}
                  placeholder="deepseek-flash / deepseek-v4-pro / gpt-4o-mini"
                  className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                />
              </div>
              <div>
                <label htmlFor="asr-mode" className="block font-medium text-slate-700 mb-1">
                  语音识别模式
                </label>
                <select
                  id="asr-mode"
                  data-section="settings-sec-asr"
                  value={settings.asr_mode}
                  onChange={(e) => {
                    const mode = e.target.value;
                    const original = savedSettings.current;
                    setSettings({
                      ...settings,
                      asr_mode: mode,
                      asr_base_url:
                        mode === 'doubao_asr'
                          ? 'https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash'
                          : mode === 'openai_whisper' &&
                              (settings.asr_base_url || '').includes('openspeech.bytedance.com')
                            ? 'https://api.openai.com/v1'
                            : settings.asr_base_url,
                      asr_model:
                        mode === original?.asr_mode
                          ? original.asr_model
                          : mode === 'doubao_asr'
                            ? 'volc.seedasr.auc'
                            : mode === 'faster_whisper'
                              ? ''
                              : 'whisper-1',
                    });
                  }}
                  className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                >
                  <option value="doubao_asr">豆包语音识别 2.0（火山引擎 Seed-ASR）</option>
                  <option value="openai_whisper">云端语音识别（兼容 OpenAI）</option>
                  <option value="local">
                    {settings.has_offline_model ? '内置离线 Whisper' : '本地录音与分段（无识别模型）'}
                  </option>
                  <option value="faster_whisper">自定义本地 Whisper 模型</option>
                </select>
              </div>
            </div>

            {(settings.asr_mode === 'openai_whisper' || settings.asr_mode === 'doubao_asr') && (
              <>
                <label className="block font-medium text-slate-700">
                  语音识别服务地址
                  <input
                    type="url"
                    value={settings.asr_base_url ?? ''}
                    onChange={(e) => setSettings({ ...settings, asr_base_url: e.target.value })}
                    placeholder={
                      settings.asr_mode === 'doubao_asr'
                        ? 'https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash'
                        : 'https://api.openai.com/v1'
                    }
                    className="mt-1 w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </label>
                {settings.asr_mode === 'doubao_asr' && (
                  <label className="block font-medium text-slate-700">
                    豆包 App ID（旧版鉴权可选，新版单 API Key 请留空）
                    <input
                      type="text"
                      value={settings.asr_app_id ?? ''}
                      onChange={(e) => setSettings({ ...settings, asr_app_id: e.target.value })}
                      placeholder="留空则使用 X-Api-Key 单密钥鉴权"
                      className="mt-1 w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                    />
                  </label>
                )}
                <KeyInput
                  label={settings.asr_mode === 'doubao_asr' ? '豆包语音 API Key / Access Token' : 'ASR API Key'}
                  stored={settings.has_asr_api_key}
                  value={settings.asr_api_key}
                  onChange={(value) => setSettings({ ...settings, asr_api_key: value })}
                />
                <p className="text-slate-500">
                  {settings.asr_mode === 'doubao_asr'
                    ? '支持火山引擎控制台单 API Key（X-Api-Key）或 App ID + Access Token 鉴权。'
                    : '留空时，仅在两个服务地址相同时沿用大模型密钥。可使用下方按钮分别检测 LLM / Embedding / ASR 连通性。'}
                </p>
              </>
            )}

            {settings.asr_mode !== 'local' && (
              <label className="block font-medium text-slate-700">
                {settings.asr_mode === 'doubao_asr'
                  ? '豆包语音 Resource ID'
                  : settings.asr_mode === 'openai_whisper'
                    ? '语音识别模型'
                    : '已下载的模型目录或本地缓存名称'}
                <input
                  type="text"
                  value={settings.asr_model ?? ''}
                  onChange={(e) => setSettings({ ...settings, asr_model: e.target.value })}
                  placeholder={
                    settings.asr_mode === 'doubao_asr'
                      ? 'volc.seedasr.auc（录音文件识别 2.0，兼容 volc.bigasr.auc_turbo）'
                      : settings.asr_mode === 'openai_whisper'
                        ? 'whisper-1'
                        : '留空使用内置模型或本地 tiny 缓存'
                  }
                  className="mt-1 w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                />
              </label>
            )}

            {/* RAG Embedding Model Section */}
            <div id="settings-sec-rag" className="pt-3 border-t border-slate-200/80 space-y-3">
              <div>
                <h4 className="text-xs font-bold text-slate-800">
                  RAG 向量检索与精排模型配置（推荐 Google Gemini Embedding）
                </h4>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  默认推荐 Google Gemini 原生向量模型（gemini-embedding-001）+ 全库 RRF 混合召回；未配置 Key 时自动回退本地 BM25 + TF-IDF。
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3.5">
                <div>
                  <label htmlFor="embedding-provider" className="block font-medium text-slate-700 mb-1">
                    向量服务商
                  </label>
                  <select
                    id="embedding-provider"
                    value={settings.embedding_provider || 'auto'}
                    onChange={(e) => {
                      const p = e.target.value;
                      setSettings({
                        ...settings,
                        embedding_provider: p,
                        embedding_base_url:
                          p === 'gemini'
                            ? 'https://generativelanguage.googleapis.com/v1beta'
                            : settings.embedding_base_url,
                        embedding_model:
                          p === 'gemini'
                            ? 'gemini-embedding-001'
                            : p === 'openai' &&
                                (!settings.embedding_model || settings.embedding_model.includes('gemini'))
                              ? 'text-embedding-3-small'
                              : settings.embedding_model,
                      });
                    }}
                    className="w-full h-9 px-2.5 rounded-xl border border-slate-200 bg-white"
                  >
                    <option value="auto">自动识别 (默认 Gemini)</option>
                    <option value="gemini">Google Gemini 原生向量</option>
                    <option value="openai">OpenAI 兼容向量 API</option>
                  </select>
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">Embedding Base URL</label>
                  <input
                    type="text"
                    value={settings.embedding_base_url ?? ''}
                    onChange={(e) => setSettings({ ...settings, embedding_base_url: e.target.value })}
                    placeholder="https://generativelanguage.googleapis.com/v1beta"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">Embedding 模型名称</label>
                  <input
                    type="text"
                    value={settings.embedding_model ?? ''}
                    onChange={(e) => setSettings({ ...settings, embedding_model: e.target.value })}
                    placeholder="gemini-embedding-001 / text-embedding-004"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
              </div>
              <KeyInput
                label="Embedding / Gemini API Key"
                stored={settings.has_embedding_api_key}
                value={settings.embedding_api_key}
                onChange={(value) => setSettings({ ...settings, embedding_api_key: value })}
              />
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 pt-1">
                <div>
                  <label className="block font-medium text-slate-700 mb-1">Rerank 精排 API 地址（可选）</label>
                  <input
                    type="text"
                    value={settings.rerank_base_url ?? ''}
                    onChange={(e) => setSettings({ ...settings, rerank_base_url: e.target.value })}
                    placeholder="如 https://api.jina.ai/v1/rerank"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">Rerank 模型名（可选）</label>
                  <input
                    type="text"
                    value={settings.rerank_model ?? ''}
                    onChange={(e) => setSettings({ ...settings, rerank_model: e.target.value })}
                    placeholder="BAAI/bge-reranker-v2-m3"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
              </div>
              <KeyInput
                label="Rerank API Key（可选）"
                stored={settings.has_rerank_api_key}
                value={settings.rerank_api_key}
                onChange={(value) => setSettings({ ...settings, rerank_api_key: value })}
              />
            </div>

            {/* TTS & SMTP Email Settings */}
            <div id="settings-sec-ops" className="pt-3 border-t border-slate-200/80 space-y-3">
              <div>
                <h4 className="text-xs font-bold text-slate-800">
                  语音播报 (edge-tts) 与 SMTP 邮件发信配置（可选）
                </h4>
                <p className="text-[11px] text-slate-500 mt-0.5">
                  配置 SMTP 后可在邮件草稿弹窗中一键直接发送跟进邮件；神经语音播报默认使用微软晓晓（zh-CN-XiaoxiaoNeural）。
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="block font-medium text-slate-700 mb-1">edge-tts 播报音色</label>
                  <input
                    type="text"
                    value={settings.tts_voice ?? ''}
                    onChange={(e) => setSettings({ ...settings, tts_voice: e.target.value })}
                    placeholder="zh-CN-XiaoxiaoNeural"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">SMTP 服务器地址</label>
                  <input
                    type="text"
                    value={settings.smtp_host ?? ''}
                    onChange={(e) => setSettings({ ...settings, smtp_host: e.target.value })}
                    placeholder="smtp.qq.com / smtp.gmail.com"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">SMTP 端口</label>
                  <input
                    type="text"
                    value={settings.smtp_port ?? ''}
                    onChange={(e) => setSettings({ ...settings, smtp_port: e.target.value })}
                    placeholder="465 (SSL) / 587 (TLS)"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block font-medium text-slate-700 mb-1">SMTP 发信账号</label>
                  <input
                    type="text"
                    value={settings.smtp_username ?? ''}
                    onChange={(e) => setSettings({ ...settings, smtp_username: e.target.value })}
                    placeholder="noreply@company.com"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
                <div>
                  <label className="block font-medium text-slate-700 mb-1">发件人地址 (From)</label>
                  <input
                    type="text"
                    value={settings.smtp_from ?? ''}
                    onChange={(e) => setSettings({ ...settings, smtp_from: e.target.value })}
                    placeholder="留空默认同发信账号"
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 font-mono"
                  />
                </div>
              </div>
              <KeyInput
                label="SMTP 密码 / 授权码"
                stored={settings.has_smtp_password}
                value={settings.smtp_password}
                onChange={(value) => setSettings({ ...settings, smtp_password: value })}
              />
            </div>

            {/* Default Meeting Languages */}
            <div className="pt-3 border-t border-slate-200/80 space-y-2.5">
              <h4 className="text-xs font-bold text-slate-800">新建会议默认语言偏好</h4>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                <div>
                  <label htmlFor="default-source-lang" className="block font-medium text-slate-700 mb-1">
                    默认会议源语言
                  </label>
                  <select
                    id="default-source-lang"
                    value={settings.default_language || 'zh'}
                    onChange={(e) => setSettings({ ...settings, default_language: e.target.value })}
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                  >
                    <option value="zh">中文 (ZH)</option>
                    <option value="en">English (EN)</option>
                    <option value="ja">日本語 (JA)</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="default-target-lang" className="block font-medium text-slate-700 mb-1">
                    默认目标翻译语言
                  </label>
                  <select
                    id="default-target-lang"
                    value={settings.default_target_language || 'en'}
                    onChange={(e) => setSettings({ ...settings, default_target_language: e.target.value })}
                    className="w-full h-9 px-3 rounded-xl border border-slate-200 bg-white"
                  >
                    <option value="en">English (EN)</option>
                    <option value="zh">中文 (ZH)</option>
                    <option value="ja">日本語 (JA)</option>
                  </select>
                </div>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 pt-2">
            <button
              onClick={() => void saveSettings()}
              disabled={saving || !savedSettings.current}
              className="h-9 px-5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
            >
              {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
              保存系统设置
            </button>

            <button
              onClick={() => void handleTestConnection('llm')}
              disabled={testingTarget !== null}
              className="h-9 px-3.5 rounded-xl border border-emerald-200 bg-emerald-50 hover:bg-emerald-100 text-emerald-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
            >
              {testingTarget === 'llm' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
              测试 LLM 连通性
            </button>

            <button
              onClick={() => void handleTestConnection('embedding')}
              disabled={testingTarget !== null}
              className="h-9 px-3.5 rounded-xl border border-sky-200 bg-sky-50 hover:bg-sky-100 text-sky-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
            >
              {testingTarget === 'embedding' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
              测试 Embedding 连通性
            </button>

            <button
              onClick={() => void handleTestConnection('asr')}
              disabled={testingTarget !== null}
              className="h-9 px-3.5 rounded-xl border border-violet-200 bg-violet-50 hover:bg-violet-100 text-violet-700 font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-50"
            >
              {testingTarget === 'asr' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
              测试语音识别状态
            </button>
          </div>

          {connResult && (
            <div
              className={`rounded-xl border p-3.5 flex items-start gap-3 ${
                connResult.ok
                  ? 'bg-emerald-50/70 border-emerald-200 text-emerald-900'
                  : 'bg-rose-50/70 border-rose-200 text-rose-900'
              }`}
            >
              {connResult.ok ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
              ) : (
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
              )}
              <div className="space-y-1 flex-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2 font-semibold">
                  <span>{connResult.ok ? '连通性检测通过' : '连通性检测失败'}</span>
                  <span className="px-2 py-0.5 rounded-full bg-white/80 font-mono text-[10px] border border-current/15">
                    {connResult.mode}
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-white/80 font-mono text-[10px]">
                    耗时 {connResult.latency_ms} ms
                  </span>
                </div>
                <div className="text-[11px] opacity-90">
                  引擎模型：<span className="font-mono">{connResult.model}</span>
                </div>
                <p className="text-[11px] leading-relaxed">{connResult.message}</p>
              </div>
            </div>
          )}
        </div>

        {/* Right Column: Database Engine + Desktop Data Management + System Sample Data Initialization */}
        <div className="lg:col-span-5 space-y-4">
          <div className="rounded-2xl border border-emerald-200/80 bg-emerald-50/40 p-5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-emerald-950 font-bold text-sm">
                <Database className="w-4 h-4 text-emerald-600" />
                数据库存储引擎状态
              </div>
              <span className="px-2.5 py-0.5 rounded-full bg-white border border-emerald-200 text-emerald-700 font-mono text-[11px] font-semibold">
                {healthInfo?.db_dialect === 'mysql' ? 'MySQL 8.0' : 'SQLite (默认零配置)'}
              </span>
            </div>
            <div className="space-y-1 text-[11px] text-slate-600 bg-white/85 rounded-xl p-3 border border-emerald-100">
              <div>
                当前数据容量：
                <span className="font-mono font-semibold text-slate-800">
                  {formatBytes(healthInfo?.db_size_bytes ?? 0)}
                </span>
              </div>
              <div>
                SQL 沙箱方言：<span className="font-mono text-slate-700">{healthInfo?.db_dialect || 'sqlite'}</span>（只读事务保护 + 自动建表）
              </div>
            </div>
            <p className="text-[11px] text-emerald-900/80 leading-relaxed">
              切换至本地 MySQL 8.0：复制项目根目录{' '}
              <code className="px-1 py-0.5 rounded bg-white border border-emerald-200 font-mono">.env.example</code> 为{' '}
              <code className="px-1 py-0.5 rounded bg-white border border-emerald-200 font-mono">.env</code> 并填写{' '}
              <code className="font-mono">MYSQL_PASSWORD</code>，再运行{' '}
              <code className="px-1 py-0.5 rounded bg-white border border-emerald-200 font-mono">
                python scripts/migrate_sqlite_to_mysql.py
              </code>{' '}
              即可无损迁移历史数据并自动建库。
            </p>
          </div>

          {desktopInfo && (
            <div className="rounded-2xl border border-indigo-200/80 bg-indigo-50/40 p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-indigo-950 font-bold text-sm">
                  <HardDrive className="w-4 h-4 text-indigo-600" />
                  本地桌面数据管理
                </div>
                <span className="px-2 py-0.5 rounded-full bg-white border border-indigo-200 text-indigo-700 font-mono text-[10px]">
                  v{desktopInfo.version} · {formatBytes(desktopInfo.db_size_bytes)}
                </span>
              </div>
              <div className="space-y-1 text-[11px] text-slate-600 bg-white/80 rounded-xl p-3 border border-indigo-100 font-mono break-all">
                <div>数据目录：{desktopInfo.data_dir}</div>
                <div>日志目录：{desktopInfo.logs_dir}</div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleOpenDataDir()}
                  className="h-9 px-3.5 rounded-xl border border-indigo-200 bg-white hover:bg-indigo-50 text-indigo-700 font-medium inline-flex items-center gap-1.5 shadow-sm"
                >
                  <FolderOpen className="w-3.5 h-3.5" />
                  打开数据目录
                </button>
                <button
                  type="button"
                  onClick={() => void handleBackupDb()}
                  disabled={backingUp}
                  className="h-9 px-3.5 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
                >
                  {backingUp ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <HardDriveDownload className="w-3.5 h-3.5" />}
                  备份 SQLite 数据库
                </button>
              </div>
            </div>
          )}

          <div className="rounded-2xl border border-amber-200/90 bg-amber-50/40 p-5 space-y-3">
            <div className="flex items-center gap-2 text-amber-900 font-bold text-sm">
              <RotateCcw className="w-4 h-4 text-amber-600" />
              系统数据初始化与预置样例恢复
            </div>
            <p className="text-xs text-amber-900/80 leading-relaxed">
              初始化将清空当前数据库中的会议、转写、知识库及已保存的配置，并恢复 6 场完整预置样例会议（含真实人声 WAV）。SQLite 备份仅含数据库文件，请另行妥善保存重要录音。
            </p>
            <button
              onClick={() => void handleResetDemo()}
              disabled={resettingDemo}
              className="h-9 px-4 rounded-xl bg-amber-600 hover:bg-amber-700 text-white font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
            >
              {resettingDemo ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
              恢复初始样例数据
            </button>
          </div>
        </div>
      </div>
    </div>
  );

  if (embedded) return body;

  return (
    <div className="p-6 max-w-[1440px] w-full mx-auto space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold text-slate-900">模型与系统设置</h1>
          <p className="text-xs text-slate-500 mt-1">
            集中调整对话大模型 (LLM)、语音识别与播报 (ASR/TTS)、RAG 向量与精排模型、SMTP 邮件发信及数据运维
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => void loadSettings()}
            disabled={loading}
            className="h-9 px-3.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-medium text-slate-700 inline-flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-indigo-600' : ''}`} />
            刷新状态
          </button>
          <button
            type="button"
            onClick={() => void saveSettings()}
            disabled={saving || !savedSettings.current}
            className="h-9 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm disabled:opacity-50"
          >
            {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
            保存系统设置
          </button>
        </div>
      </div>
      {body}
    </div>
  );
};

import React, { useEffect, useRef, useState } from 'react';
import {
  X,
  Send,
  Mic,
  MicOff,
  Volume2,
  VolumeX,
  Sparkles,
  Database,
  BookOpen,
  Cpu,
  Loader2,
  StopCircle,
  Clock,
  CheckCircle2,
  Trash2,
  Copy,
  Download,
  Play,
} from 'lucide-react';
import { api } from '../api/client';
import type { QACitation, QAMessage, SqlExample, SqlResultData, ToolTrace } from '../types';
import { parseTimestampToSeconds, RAG_SOURCE_META } from '../utils/format';
import { copyToClipboard, saveTextFile } from '../utils/desktop';
import { createSingleShotVoiceRecorder, type SingleShotRecorderHandle } from '../utils/wavRecorder';
import { MarkdownRenderer } from './MarkdownRenderer';
import { useToast } from './Toast';

interface VoiceQADrawerProps {
  open: boolean;
  onClose: () => void;
  meetingId: number;
  meetingTitle: string;
  meetingLanguage?: string;
  hasAudio?: boolean;
  onSeekAudio?: (seconds: number) => void;
}

const DEFAULT_QUICK_CHIPS = [
  '总结本次会议核心决议和风险点',
  '统计各优先级待办事项数量',
  '检索知识库相关术语和资料',
  '列出本次会议未确认的待办事项及负责人',
];

export const VoiceQADrawer: React.FC<VoiceQADrawerProps> = ({
  open,
  onClose,
  meetingId,
  meetingTitle,
  meetingLanguage = 'zh',
  hasAudio = false,
  onSeekAudio,
}) => {
  const speechBcp47 = meetingLanguage === 'en' ? 'en-US' : meetingLanguage === 'ja' ? 'ja-JP' : 'zh-CN';
  const { notify } = useToast();
  const [messages, setMessages] = useState<QAMessage[]>([]);
  const [sqlExamples, setSqlExamples] = useState<SqlExample[]>([]);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [ttsEnabled, setTtsEnabled] = useState(false);
  const [listening, setListening] = useState(false);
  const [voiceTranscribing, setVoiceTranscribing] = useState(false);
  const [autoSendVoice, setAutoSendVoice] = useState(true);

  const ttsEnabledRef = useRef(ttsEnabled);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const recognitionRef = useRef<{ stop: () => void } | null>(null);
  const voiceRecorderRef = useRef<SingleShotRecorderHandle | null>(null);
  const openRef = useRef(open);
  const voiceStartRef = useRef(0);
  const voiceStartingRef = useRef(false);
  const ttsAudioRef = useRef<HTMLAudioElement | null>(null);
  const ttsAudioUrlRef = useRef<string | null>(null);
  const ttsPlayGenRef = useRef(0);

  const micSupported =
    typeof window !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia);
  const speechSupported =
    typeof window !== 'undefined' &&
    Boolean(
      (window as unknown as Record<string, unknown>).SpeechRecognition ||
        (window as unknown as Record<string, unknown>).webkitSpeechRecognition
    );
  const voiceAvailable = micSupported || speechSupported;
  const browserTtsSupported = typeof window !== 'undefined' && 'speechSynthesis' in window;
  const ttsSupported = typeof window !== 'undefined' && (browserTtsSupported || typeof Audio !== 'undefined');

  const stopTtsPlayback = () => {
    ttsPlayGenRef.current += 1;
    if (ttsAudioRef.current) {
      try {
        ttsAudioRef.current.pause();
      } catch {
        // ignore
      }
      ttsAudioRef.current = null;
    }
    if (ttsAudioUrlRef.current) {
      try {
        URL.revokeObjectURL(ttsAudioUrlRef.current);
      } catch {
        // ignore
      }
      ttsAudioUrlRef.current = null;
    }
    if (browserTtsSupported) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore speech synthesis errors
      }
    }
  };

  const stopVoiceCapture = () => {
    // Invalidate any getUserMedia call that is still awaiting permission.
    voiceStartRef.current += 1;
    voiceStartingRef.current = false;
    if (recognitionRef.current) {
      const recognition = recognitionRef.current;
      recognitionRef.current = null;
      try {
        recognition.stop();
      } catch {
        // ignore
      }
    }
    if (voiceRecorderRef.current) {
      const handle = voiceRecorderRef.current;
      voiceRecorderRef.current = null;
      try {
        handle.cancel();
      } catch {
        // ignore
      }
    }
    setListening(false);
  };

  useEffect(() => {
    openRef.current = open;
  }, [open]);

  useEffect(() => {
    ttsEnabledRef.current = ttsEnabled;
  }, [ttsEnabled]);

  useEffect(() => {
    setMessages([]);
  }, [meetingId]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || sqlExamples.length > 0) return;
    api
      .getSqlExamples()
      .then((list) => setSqlExamples(list))
      .catch(() => {});
  }, [open, sqlExamples.length]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages]);

  useEffect(() => {
    if (open) return;
    // The drawer stays mounted while closed, so closing must release capture
    // and abort any in-flight answer instead of waiting for unmount.
    stopVoiceCapture();
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
    stopTtsPlayback();
  }, [open, browserTtsSupported]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      stopTtsPlayback();
      stopVoiceCapture();
    };
  }, [browserTtsSupported]);

  const speakWithBrowser = (cleanText: string, interrupt: boolean) => {
    if (!browserTtsSupported || !cleanText) return;
    try {
      if (interrupt) {
        window.speechSynthesis.cancel();
      }
      const utter = new SpeechSynthesisUtterance(cleanText);
      utter.lang = speechBcp47;
      utter.rate = 1.05;
      window.speechSynthesis.speak(utter);
    } catch {
      if (interrupt) {
        notify('当前系统未启用语音播报引擎', 'info');
      }
    }
  };

  const speakText = (text: string, interrupt = true, preferNeural = false) => {
    const clean = text.replace(/[#*`]/g, '').trim();
    if (!ttsSupported || !clean) return;
    if (preferNeural && typeof Audio !== 'undefined' && typeof api.synthesizeSpeechTts === 'function') {
      if (interrupt) stopTtsPlayback();
      const gen = ++ttsPlayGenRef.current;
      void api
        .synthesizeSpeechTts(clean.slice(0, 1800), meetingLanguage || 'zh')
        .then((blob) => {
          if (gen !== ttsPlayGenRef.current || !openRef.current) return;
          if (!blob || blob.size === 0) {
            speakWithBrowser(clean, interrupt);
            return;
          }
          const url = URL.createObjectURL(blob);
          ttsAudioUrlRef.current = url;
          const audio = new Audio(url);
          ttsAudioRef.current = audio;
          audio.onended = () => {
            if (ttsAudioUrlRef.current === url) {
              URL.revokeObjectURL(url);
              ttsAudioUrlRef.current = null;
            }
          };
          audio.onerror = () => {
            speakWithBrowser(clean, true);
          };
          void audio.play().catch(() => {
            speakWithBrowser(clean, true);
          });
        })
        .catch(() => {
          if (gen === ttsPlayGenRef.current) {
            speakWithBrowser(clean, interrupt);
          }
        });
      return;
    }
    speakWithBrowser(clean, interrupt);
  };

  const copyAnswer = async (text: string) => {
    const ok = await copyToClipboard(text);
    notify(ok ? '已复制回答内容' : '复制失败，请手动选择复制', ok ? 'success' : 'error');
  };

  const exportChatLog = async () => {
    if (messages.length === 0) return;
    const lines = [`# ${meetingTitle} — 智能会议问答记录`, ''];
    messages.forEach((m) => {
      lines.push(`## ${m.role === 'user' ? '提问' : 'AI 助手'} (${m.createdAt})`);
      lines.push(m.content || '（空）');
      if (m.sqlResult?.sql) {
        lines.push('', '```sql', m.sqlResult.sql, '```');
      }
      lines.push('');
    });
    const safeTitle = meetingTitle.replace(/[\\/:*?"<>|]/g, '_').slice(0, 60) || `meeting_${meetingId}`;
    const filename = `${safeTitle}-问答记录.md`;
    const res = await saveTextFile(filename, lines.join('\n'), 'text/markdown;charset=utf-8');
    if (res.cancelled) return;
    if (res.ok) {
      notify(
        res.path ? `问答记录已保存至：${res.path}` : '已导出问答对话记录 (Markdown)',
        'success'
      );
    } else {
      notify(res.error || '导出失败', 'error');
    }
  };

  const stopStreaming = () => {
    abortRef.current?.abort();
    setMessages((prev) => prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)));
    setStreaming(false);
  };

  const handleAsk = async (questionOverride?: string) => {
    const q = (questionOverride ?? input).trim();
    if (!q || streaming) return;

    const userMsg: QAMessage = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: q,
      createdAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    };
    const assistantId = `a-${Date.now() + 1}`;
    const assistantMsg: QAMessage = {
      id: assistantId,
      role: 'assistant',
      content: '',
      traces: [],
      citations: [],
      sqlResult: null,
      streaming: true,
      createdAt: new Date().toLocaleTimeString('zh-CN', { hour12: false }),
    };

    setMessages((prev) => [...prev, userMsg, assistantMsg]);
    if (!questionOverride) setInput('');
    setStreaming(true);

    const ctrl = new AbortController();
    abortRef.current = ctrl;
    let finalText = '';
    let ttsBuffer = '';
    let ttsStarted = false;
    if (ttsEnabledRef.current && ttsSupported) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore cancel error
      }
    }
    const flushTtsSentences = (forceAll: boolean) => {
      if (!ttsEnabledRef.current || !ttsSupported) return;
      if (forceAll) {
        const tail = ttsBuffer.trim();
        ttsBuffer = '';
        if (tail) {
          speakText(tail, !ttsStarted);
          ttsStarted = true;
        }
        return;
      }
      const parts = ttsBuffer.split(/(?<=[。！？!?；;\n])/);
      if (parts.length > 1) {
        const complete = parts.slice(0, -1).join('').trim();
        ttsBuffer = parts[parts.length - 1];
        if (complete.length >= 6) {
          speakText(complete, !ttsStarted);
          ttsStarted = true;
        } else if (complete) {
          ttsBuffer = complete + ttsBuffer;
        }
      }
    };
    const isCurrent = () => abortRef.current === ctrl && !ctrl.signal.aborted;
    const handleError = (err: Error) => {
      if (!isCurrent()) return;
      abortRef.current = null;
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? { ...m, streaming: false, content: m.content || `问答请求异常：${err.message}` }
            : m
        )
      );
      setStreaming(false);
    };

    const historyPayload = messages
      .filter((m) => !m.streaming && m.content.trim())
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.content.slice(0, 600) }));

    await api.streamMeetingQA(
      meetingId,
      q,
      {
        onTrace: (trace: ToolTrace) => {
          if (!isCurrent()) return;
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, traces: [...(m.traces || []), trace] } : m
            )
          );
        },
        onToken: (token: string) => {
          if (!isCurrent()) return;
          finalText += token;
          if (ttsEnabledRef.current) {
            ttsBuffer += token;
            flushTtsSentences(false);
          }
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, content: m.content + token } : m
            )
          );
        },
        onCitations: (citations: QACitation[]) => {
          if (!isCurrent()) return;
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? { ...m, citations: [...(m.citations || []), ...citations] }
                : m
            )
          );
        },
        onSqlResult: (sqlResult: SqlResultData) => {
          if (!isCurrent()) return;
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, sqlResult } : m))
          );
        },
        onDone: () => {
          if (!isCurrent()) return;
          abortRef.current = null;
          setMessages((prev) =>
            prev.map((m) => (m.id === assistantId ? { ...m, streaming: false } : m))
          );
          setStreaming(false);
          if (ttsEnabledRef.current) {
            if (ttsStarted) {
              flushTtsSentences(true);
            } else if (finalText) {
              speakText(finalText, true);
            }
          }
        },
        onError: handleError,
      },
      ctrl.signal,
      historyPayload
    ).catch(handleError);
  };

  const startBrowserSpeechFallback = () => {
    if (!openRef.current) return;
    if (!speechSupported) {
      notify('当前环境未配置后端 ASR 且浏览器不支持在线语音识别，请前往系统设置配置 ASR 或直接输入文字提问', 'info');
      return;
    }
    const Ctor = ((window as unknown as Record<string, unknown>).SpeechRecognition ||
      (window as unknown as Record<string, unknown>).webkitSpeechRecognition) as new () => {
      lang: string;
      continuous: boolean;
      interimResults: boolean;
      onresult: (e: { results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void;
      onerror: (e: { error?: string }) => void;
      onend: () => void;
      start: () => void;
      stop: () => void;
    };
    try {
      const rec = new Ctor();
      rec.lang = speechBcp47;
      rec.continuous = false;
      rec.interimResults = true;
      rec.onresult = (e) => {
        if (!openRef.current || recognitionRef.current !== rec) return;
        let txt = '';
        for (let i = 0; i < e.results.length; i++) {
          txt += e.results[i][0].transcript;
        }
        setInput(txt);
      };
      rec.onerror = (e) => {
        if (recognitionRef.current === rec) recognitionRef.current = null;
        if (openRef.current) setListening(false);
        if (openRef.current && (e?.error === 'network' || e?.error === 'service-not-allowed')) {
          notify('离线环境暂不支持浏览器在线语音识别，请在系统设置配置本地/云端 ASR', 'info');
        }
      };
      rec.onend = () => {
        if (recognitionRef.current === rec) recognitionRef.current = null;
        if (openRef.current) setListening(false);
      };
      recognitionRef.current = rec;
      rec.start();
      setListening(true);
    } catch {
      setListening(false);
      notify('无法启动语音识别，请直接输入文本提问', 'info');
    }
  };

  const toggleVoiceInput = async () => {
    if (voiceTranscribing || !openRef.current) return;
    if (listening && voiceRecorderRef.current) {
      const handle = voiceRecorderRef.current;
      voiceRecorderRef.current = null;
      setListening(false);
      setVoiceTranscribing(true);
      try {
        const wavBlob = await handle.stop();
        if (!openRef.current) return;
        if (!wavBlob) {
          notify('录音时间过短，未捕获到有效语音', 'info');
          return;
        }
        const res = await api.transcribeAudioSnippet(wavBlob, meetingLanguage || 'zh');
        if (!openRef.current) return;
        if (res.status === 'transcribed' && res.text.trim()) {
          const recognized = res.text.trim();
          setInput(recognized);
          if (autoSendVoice && !streaming) {
            void handleAsk(recognized);
          } else {
            notify('语音提问已识别，确认后按 Enter 发送', 'success');
          }
        } else if (res.status === 'audio_only' || res.status === 'unavailable') {
          notify(res.message || '后端 ASR 未配置，尝试使用系统语音识别或请直接输入文本', 'info');
        } else {
          notify('未识别到清晰语音，请靠近麦克风重试', 'info');
        }
      } catch (err) {
        if (openRef.current) notify(`语音识别失败：${(err as Error).message}`, 'error');
      } finally {
        setVoiceTranscribing(false);
      }
      return;
    }

    if (listening && recognitionRef.current) {
      recognitionRef.current.stop();
      setListening(false);
      return;
    }

    if (micSupported) {
      if (voiceStartingRef.current) return;
      voiceStartingRef.current = true;
      const generation = ++voiceStartRef.current;
      try {
        const handle = await createSingleShotVoiceRecorder();
        if (!openRef.current || generation !== voiceStartRef.current) {
          try {
            handle.cancel();
          } catch {
            // ignore
          }
          return;
        }
        voiceStartingRef.current = false;
        voiceRecorderRef.current = handle;
        setListening(true);
        notify('正在录音提问，讲完后再次点击麦克风按钮自动识别', 'info');
        return;
      } catch {
        if (generation !== voiceStartRef.current || !openRef.current) return;
        voiceStartingRef.current = false;
        // Fall through to browser speech recognition if mic recorder init failed
      }
    }
    startBrowserSpeechFallback();
  };

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-900/30 backdrop-blur-[1px]"
      onClick={onClose}
    >
      <div
        className="w-full max-w-xl bg-white h-full shadow-2xl border-l border-slate-200 flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between gap-3 bg-gradient-to-r from-indigo-50/70 to-violet-50/70">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Sparkles className="w-4 h-4 text-indigo-600 shrink-0" />
              <h3 className="text-sm font-bold text-slate-900 truncate">流式语音会议问答 Agent</h3>
              <span className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-700 text-[10px] font-medium">
                SSE 实时流
              </span>
            </div>
            <p className="text-[11px] text-slate-500 truncate mt-0.5">
              联动当前会议转写 · 混合 RAG 知识库 · 只读 SQL Agent · {meetingTitle}
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              onClick={() => {
                const next = !ttsEnabled;
                setTtsEnabled(next);
                if (!next) {
                  stopTtsPlayback();
                }
                notify(next ? '已开启回答语音自动朗读' : '已关闭语音朗读', 'info');
              }}
              disabled={!ttsSupported}
              title="切换回答语音朗读"
              className={`p-2 rounded-lg border text-xs transition-colors ${
                ttsEnabled
                  ? 'bg-indigo-600 border-indigo-600 text-white'
                  : 'bg-white border-slate-200 text-slate-500 hover:text-indigo-600'
              }`}
            >
              {ttsEnabled ? <Volume2 className="w-3.5 h-3.5" /> : <VolumeX className="w-3.5 h-3.5" />}
            </button>
            {messages.length > 0 && (
              <>
                <button
                  onClick={() => void exportChatLog()}
                  title="导出问答对话记录 (.md)"
                  className="p-2 rounded-lg border border-slate-200 bg-white text-slate-500 hover:text-indigo-600"
                >
                  <Download className="w-3.5 h-3.5" />
                </button>
                <button
                  onClick={() => setMessages([])}
                  title="清空对话"
                  className="p-2 rounded-lg border border-slate-200 bg-white text-slate-500 hover:text-rose-600"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </>
            )}
            <button
              onClick={onClose}
              title="关闭抽屉 (Esc)"
              className="p-2 rounded-lg border border-slate-200 bg-white text-slate-500 hover:text-slate-900"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Messages Feed */}
        <div ref={scrollRef} className="flex-1 overflow-y-auto p-4 space-y-4 bg-slate-50/50">
          {messages.length === 0 ? (
            <div className="py-6 px-2 text-center space-y-5">
              <div className="w-12 h-12 rounded-2xl bg-indigo-100 text-indigo-600 flex items-center justify-center mx-auto">
                <Sparkles className="w-6 h-6" />
              </div>
              <div>
                <h4 className="text-sm font-semibold text-slate-800">随时向会议 AI 助手提问</h4>
                <p className="text-xs text-slate-500 mt-1 max-w-sm mx-auto leading-relaxed">
                  支持会议内容追问（附带时间戳溯源）、知识库 RAG 检索以及跨会议只读 SQL 数据分析。
                </p>
              </div>

              <div className="space-y-2 text-left">
                <div className="text-[11px] font-semibold text-slate-500 px-1">会议内容与知识库追问</div>
                <div className="flex flex-wrap gap-1.5">
                  {DEFAULT_QUICK_CHIPS.map((chip) => (
                    <button
                      key={chip}
                      onClick={() => void handleAsk(chip)}
                      className="px-3 py-1.5 rounded-xl bg-white border border-indigo-200/80 text-xs text-indigo-700 hover:bg-indigo-50 transition-colors shadow-sm text-left"
                    >
                      {chip}
                    </button>
                  ))}
                </div>
              </div>

              {sqlExamples.length > 0 && (
                <div className="space-y-2 text-left">
                  <div className="text-[11px] font-semibold text-slate-500 px-1 flex items-center gap-1">
                    <Database className="w-3 h-3 text-emerald-600" />
                    精选 SQL 数据分析快捷提问
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {sqlExamples.slice(0, 6).map((ex, i) => (
                      <button
                        key={i}
                        onClick={() => void handleAsk(ex.question)}
                        className="p-2.5 rounded-xl bg-white border border-slate-200/90 hover:border-emerald-300 hover:bg-emerald-50/40 text-left transition-all shadow-sm"
                      >
                        <div className="flex items-center justify-between gap-1 mb-0.5">
                          <span className="text-[10px] font-semibold text-emerald-700 bg-emerald-50 px-1.5 py-0.5 rounded">
                            {ex.category || 'SQL 统计'}
                          </span>
                        </div>
                        <div className="text-xs font-medium text-slate-800 line-clamp-2">{ex.question}</div>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex flex-col ${msg.role === 'user' ? 'items-end' : 'items-start'}`}
              >
                {msg.role === 'user' ? (
                  <div className="max-w-[85%] rounded-2xl rounded-tr-sm bg-indigo-600 text-white px-4 py-2.5 text-xs leading-relaxed shadow-sm">
                    {msg.content}
                  </div>
                ) : (
                  <div className="w-full space-y-2.5">
                    {/* Tool Traces */}
                    {msg.traces && msg.traces.length > 0 && (
                      <div className="rounded-xl bg-white border border-slate-200/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
                          <Cpu className="w-3 h-3 text-indigo-500" /> Agent 思考与工具调用轨迹
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {msg.traces.map((tr, i) => (
                            <span
                              key={i}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-50 border border-slate-200 text-[11px] text-slate-700"
                            >
                              <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
                              <span className="font-medium">{tr.label || tr.tool}</span>
                              {tr.summary && <span className="text-slate-400">· {tr.summary}</span>}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* SQL Agent Result Table */}
                    {msg.sqlResult && (
                      <div className="rounded-xl bg-white border border-indigo-200 overflow-hidden shadow-sm">
                        <div className="px-3 py-2 bg-indigo-50/70 border-b border-indigo-100 flex items-center justify-between">
                          <span className="text-[11px] font-semibold text-indigo-800 flex items-center gap-1.5">
                            <Database className="w-3.5 h-3.5 text-indigo-600" />
                            SQL Agent 只读查询结果
                          </span>
                          <span className="text-[10px] text-indigo-600 font-mono">
                            {msg.sqlResult.row_count ?? msg.sqlResult.rows?.length ?? 0} 行
                          </span>
                        </div>
                        <pre className="px-3 py-2 bg-slate-900 text-emerald-300 font-mono text-[11px] overflow-x-auto">
                          {msg.sqlResult.sql}
                        </pre>
                        {msg.sqlResult.columns && msg.sqlResult.columns.length > 0 && (
                          <div className="overflow-x-auto max-h-48">
                            <table className="w-full text-left border-collapse text-[11px]">
                              <thead>
                                <tr className="bg-slate-50 border-b border-slate-200 text-slate-600">
                                  {msg.sqlResult.columns.map((col) => (
                                    <th key={col} className="px-2.5 py-1.5 font-semibold whitespace-nowrap">
                                      {col}
                                    </th>
                                  ))}
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-slate-100">
                                {(msg.sqlResult.rows || []).map((row, rIdx) => {
                                  const cells = Array.isArray(row)
                                    ? row
                                    : msg.sqlResult!.columns.map((c) => (row as Record<string, unknown>)[c]);
                                  return (
                                    <tr key={rIdx} className="hover:bg-slate-50">
                                      {cells.map((val, cIdx) => (
                                        <td key={cIdx} className="px-2.5 py-1.5 text-slate-700 whitespace-nowrap">
                                          {val == null ? '—' : String(val)}
                                        </td>
                                      ))}
                                    </tr>
                                  );
                                })}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Streaming Answer Bubble with Safe Markdown Rendering */}
                    <div className="rounded-2xl rounded-tl-sm bg-white border border-slate-200 px-4 py-3 shadow-sm">
                      {msg.content ? (
                        <div>
                          <MarkdownRenderer content={msg.content} compact />
                          {msg.streaming && (
                            <span className="inline-block w-1.5 h-3.5 bg-indigo-500 mt-1 animate-pulse align-middle" />
                          )}
                        </div>
                      ) : (
                        <span className="inline-flex items-center gap-1.5 text-xs text-slate-400">
                          <Loader2 className="w-3.5 h-3.5 animate-spin" /> 正在流式生成回答...
                        </span>
                      )}
                      {!msg.streaming && msg.content && (
                        <div className="mt-2 pt-2 border-t border-slate-100 flex items-center justify-between text-[10px] text-slate-400">
                          <span>{msg.createdAt}</span>
                          <div className="flex items-center gap-3">
                            <button
                              onClick={() => void copyAnswer(msg.content)}
                              className="inline-flex items-center gap-1 text-slate-500 hover:text-indigo-600 font-medium"
                            >
                              <Copy className="w-3 h-3" /> 复制回答
                            </button>
                            {ttsSupported && (
                              <button
                                onClick={() => speakText(msg.content, true, true)}
                                className="inline-flex items-center gap-1 text-indigo-600 hover:text-indigo-800 font-medium"
                              >
                                <Volume2 className="w-3 h-3" /> 语音播报
                              </button>
                            )}
                          </div>
                        </div>
                      )}
                    </div>

                    {/* RAG / Transcript Citations */}
                    {msg.citations && msg.citations.length > 0 && (
                      <div className="rounded-xl bg-white border border-slate-200/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
                          <BookOpen className="w-3 h-3 text-violet-500" /> 引用来源 ({msg.citations.length})
                        </div>
                        <div className="space-y-1.5 max-h-40 overflow-y-auto">
                          {msg.citations.map((cit, idx) => {
                            const meta = cit.source_type ? RAG_SOURCE_META[cit.source_type] : null;
                            return (
                              <div
                                key={idx}
                                className="rounded-lg bg-slate-50 border border-slate-100 px-2.5 py-1.5 text-[11px]"
                              >
                                <div className="flex items-center justify-between gap-2 mb-0.5">
                                  <div className="flex items-center gap-1.5 min-w-0">
                                    {meta && (
                                      <span className={`px-1.5 py-0.5 rounded text-[10px] border ${meta.badge}`}>
                                        {meta.label}
                                      </span>
                                    )}
                                    <span className="font-medium text-slate-800 truncate">
                                      {cit.title || cit.speaker || `来源 #${idx + 1}`}
                                    </span>
                                  </div>
                                  <div className="flex items-center gap-1.5 shrink-0 font-mono text-[10px] text-slate-400">
                                    {cit.timestamp &&
                                      (() => {
                                        const seekSec =
                                          typeof cit.start_time === 'number' && Number.isFinite(cit.start_time)
                                            ? cit.start_time
                                            : parseTimestampToSeconds(cit.timestamp);
                                        if (seekSec !== null && onSeekAudio) {
                                          return (
                                            <button
                                              type="button"
                                              onClick={() => {
                                                onSeekAudio(seekSec);
                                                notify(
                                                  hasAudio
                                                    ? `已跳转至录音 ${cit.timestamp} 处播放`
                                                    : `已定位至转写时间轴 ${cit.timestamp}`,
                                                  'info'
                                                );
                                              }}
                                              title={
                                                hasAudio
                                                  ? `点击跳转并播放录音 ${cit.timestamp}`
                                                  : `点击定位至转写时间轴 ${cit.timestamp}`
                                              }
                                              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 hover:bg-indigo-600 hover:text-white transition-colors"
                                            >
                                              {hasAudio ? (
                                                <Play className="w-2.5 h-2.5 fill-current" />
                                              ) : (
                                                <Clock className="w-2.5 h-2.5" />
                                              )}
                                              {cit.timestamp}
                                            </button>
                                          );
                                        }
                                        return (
                                          <span className="inline-flex items-center gap-0.5">
                                            <Clock className="w-2.5 h-2.5" />
                                            {cit.timestamp}
                                          </span>
                                        );
                                      })()}
                                    {cit.score != null && <span>{Math.round(cit.score * 100)}%</span>}
                                  </div>
                                </div>
                                {cit.snippet && (
                                  <p className="text-slate-600 line-clamp-2 leading-snug">{cit.snippet}</p>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))
          )}
        </div>

        {/* Quick Chips Strip when conversation active */}
        {messages.length > 0 && (
          <div className="px-4 py-2 border-t border-slate-100 bg-white flex items-center gap-1.5 overflow-x-auto">
            {[...DEFAULT_QUICK_CHIPS, ...sqlExamples.map((e) => e.question)]
              .slice(0, 6)
              .map((chip) => (
                <button
                  key={chip}
                  disabled={streaming}
                  onClick={() => void handleAsk(chip)}
                  className="px-2.5 py-1 rounded-full bg-slate-100 hover:bg-indigo-50 text-[11px] text-slate-600 hover:text-indigo-700 shrink-0 transition-colors disabled:opacity-50"
                >
                  {chip}
                </button>
              ))}
          </div>
        )}

        {/* Input Bar */}
        <div className="p-3.5 border-t border-slate-200 bg-white space-y-2">
          {voiceAvailable && (
            <div className="flex items-center justify-between text-[11px] text-slate-500">
              <span>
                {voiceTranscribing
                  ? '正在通过后端 ASR 识别语音提问...'
                  : listening
                    ? '正在录音，讲完后再次点击左侧麦克风按钮结束并识别'
                    : '支持麦克风录音提问（兼容桌面端与离线 Whisper）'}
              </span>
              <label className="inline-flex items-center gap-1 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={autoSendVoice}
                  onChange={(e) => setAutoSendVoice(e.target.checked)}
                  className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                />
                识别后自动发送
              </label>
            </div>
          )}
          <div className="flex items-center gap-2">
            {voiceAvailable && (
              <button
                type="button"
                onClick={() => void toggleVoiceInput()}
                disabled={voiceTranscribing}
                title={listening ? '点击结束录音并识别提问' : '点击录制语音提问'}
                className={`h-10 w-10 rounded-xl border flex items-center justify-center shrink-0 transition-colors disabled:opacity-50 ${
                  listening
                    ? 'bg-rose-50 border-rose-300 text-rose-600 animate-pulse'
                    : 'bg-slate-50 border-slate-200 text-slate-600 hover:bg-indigo-50 hover:text-indigo-600'
                }`}
              >
                {voiceTranscribing ? (
                  <Loader2 className="w-4 h-4 animate-spin text-indigo-600" />
                ) : listening ? (
                  <MicOff className="w-4 h-4" />
                ) : (
                  <Mic className="w-4 h-4" />
                )}
              </button>
            )}

            <input
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void handleAsk();
                }
              }}
              placeholder="提问会议结论、待办统计或知识库资料，Enter 发送..."
              className="flex-1 h-10 px-3.5 rounded-xl border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
            />

            {streaming ? (
              <button
                onClick={stopStreaming}
                className="h-10 px-3.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shrink-0"
              >
                <StopCircle className="w-4 h-4" /> 停止
              </button>
            ) : (
              <button
                onClick={() => void handleAsk()}
                disabled={!input.trim()}
                className="h-10 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shrink-0 disabled:opacity-50"
              >
                <Send className="w-3.5 h-3.5" /> 提问
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

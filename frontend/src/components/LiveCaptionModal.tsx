import React, { useEffect, useRef, useState } from 'react';
import {
  X,
  Radio,
  Mic,
  Square,
  Send,
  Languages,
  Loader2,
  Clock,
  Type,
  ArrowDownCircle,
} from 'lucide-react';
import { api } from '../api/client';
import type { Meeting, TranscriptSegment } from '../types';
import { formatSeconds, getSpeakerColor, LANG_LABELS } from '../utils/format';
import { startWavChunkStream, type WavChunkStreamHandle } from '../utils/wavRecorder';
import { useToast } from './Toast';

interface LiveCaptionModalProps {
  open: boolean;
  onClose: () => void;
  meeting: Meeting;
  segments: TranscriptSegment[];
  speakers: string[];
  onRefresh: () => Promise<void>;
}

type FontScale = 'standard' | 'large' | 'xlarge';

const FONT_CLASSES: Record<FontScale, { src: string; tgt: string; label: string }> = {
  standard: { src: 'text-lg leading-relaxed', tgt: 'text-base leading-relaxed', label: '标准' },
  large: { src: 'text-2xl leading-snug', tgt: 'text-xl leading-snug', label: '大号' },
  xlarge: { src: 'text-3xl leading-snug', tgt: 'text-2xl leading-snug', label: '超大' },
};

export const LiveCaptionModal: React.FC<LiveCaptionModalProps> = ({
  open,
  onClose,
  meeting,
  segments,
  speakers,
  onRefresh,
}) => {
  const { notify } = useToast();
  const stageRef = useRef<HTMLDivElement | null>(null);
  const micStreamRef = useRef<WavChunkStreamHandle | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const [fontScale, setFontScale] = useState<FontScale>('large');
  const [autoScroll, setAutoScroll] = useState(true);
  const [autoTranslate, setAutoTranslate] = useState(true);
  const [speaker, setSpeaker] = useState(speakers[0] || '主持人');
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [liveMicActive, setLiveMicActive] = useState(false);
  const [liveMicChunks, setLiveMicChunks] = useState(0);
  const [translatingAll, setTranslatingAll] = useState(false);

  const speakerRef = useRef(speaker);
  const autoTranslateRef = useRef(autoTranslate);
  const onRefreshRef = useRef(onRefresh);
  const liveStartGenerationRef = useRef(0);
  const liveStartingRef = useRef(false);
  useEffect(() => {
    speakerRef.current = speaker;
  }, [speaker]);
  useEffect(() => {
    autoTranslateRef.current = autoTranslate;
  }, [autoTranslate]);
  useEffect(() => {
    onRefreshRef.current = onRefresh;
  }, [onRefresh]);

  useEffect(() => {
    if (speakers.length > 0 && !speakers.includes(speaker) && speaker === '主持人') {
      setSpeaker(speakers[0]);
    }
  }, [speakers, speaker]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  // Subscribe to WebSocket live captions while theater view is open
  useEffect(() => {
    if (!open) return;
    let closed = false;
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(api.getTranscriptWsUrl(meeting.id));
      wsRef.current = ws;
      ws.onmessage = (ev) => {
        if (closed) return;
        try {
          const msg = JSON.parse(String(ev.data || '{}'));
          if (msg.type === 'transcript' || msg.type === 'segment' || msg.type === 'segments') {
            if (Array.isArray(msg.segments) && msg.segments.length > 0) {
              setLiveMicChunks((n) => n + msg.segments.length);
            }
            void onRefreshRef.current();
          } else if (msg.type === 'audio_chunk_status' && (msg.status === 'audio_only' || msg.status === 'unavailable')) {
            void stopLiveMic();
            notify(msg.message || '当前未配置可用 ASR 识别引擎，请在「后台管理 → 系统设置」配置后重试', 'error');
          }
        } catch {
          // ignore malformed messages
        }
      };
      ws.onclose = () => {
        if (wsRef.current === ws) wsRef.current = null;
      };
    } catch {
      // ignore ws init failure
    }
    return () => {
      closed = true;
      if (wsRef.current === ws) wsRef.current = null;
      try {
        ws?.close();
      } catch {
        // ignore
      }
      // Invalidate a microphone start that is still awaiting permission.
      liveStartGenerationRef.current += 1;
      liveStartingRef.current = false;
      if (micStreamRef.current) {
        const handle = micStreamRef.current;
        micStreamRef.current = null;
        setLiveMicActive(false);
        void handle.stop();
      }
    };
  }, [open, meeting.id]);

  useEffect(() => {
    if (open && autoScroll && stageRef.current && typeof stageRef.current.scrollTo === 'function') {
      stageRef.current.scrollTo({
        top: stageRef.current.scrollHeight,
        behavior: 'smooth',
      });
    }
  }, [open, segments.length, autoScroll]);

  if (!open) return null;

  const fontCfg = FONT_CLASSES[fontScale];
  const speakerOptions = Array.from(new Set([...speakers, '主持人', '演讲嘉宾', '产品经理']));

  const handleSend = async () => {
    if (!text.trim() || sending) return;
    setSending(true);
    try {
      await api.pushRealtimeTranscript(meeting.id, {
        speaker_name: speaker,
        text: text.trim(),
        language: meeting.language || 'zh',
        source: 'realtime',
        auto_translate: autoTranslate,
      });
      setText((current) => (current === text ? '' : current));
      try {
        await onRefresh();
      } catch {
        notify('发言已保存，请重新打开字幕查看最新内容', 'info');
      }
    } catch (err) {
      notify(`发送实时发言失败：${(err as Error).message}`, 'error');
    } finally {
      setSending(false);
    }
  };

  const stopLiveMic = async () => {
    liveStartGenerationRef.current += 1;
    liveStartingRef.current = false;
    const handle = micStreamRef.current;
    micStreamRef.current = null;
    setLiveMicActive(false);
    if (handle) {
      await handle.stop();
    }
  };

  const toggleLiveMic = async () => {
    if (liveMicActive) {
      await stopLiveMic();
      notify('已停止同传大屏麦克风收音', 'info');
      return;
    }
    if (liveStartingRef.current) return;
    liveStartingRef.current = true;
    const generation = ++liveStartGenerationRef.current;
    try {
      try {
        const runtime = await api.getSettings();
        const asrTarget = (runtime.asr_mode || 'local').toLowerCase();
        const hasCloudAsr =
          (asrTarget.startsWith('doubao') && runtime.has_asr_api_key) ||
          (asrTarget.startsWith('openai_whisper') && (runtime.has_asr_api_key || runtime.has_llm_api_key)) ||
          (asrTarget === 'faster_whisper' && Boolean(runtime.asr_model && runtime.asr_model !== 'whisper-1'));
        if (!hasCloudAsr && !runtime.has_offline_model) {
          liveStartingRef.current = false;
          notify('当前未配置语音识别引擎（无云端 ASR Key 且未安装离线模型），请先在「后台管理 → 系统设置」配置后再开启同传收音', 'info');
          return;
        }
      } catch {
        // Proceed if settings endpoint is mocked/unavailable
      }
      if (generation !== liveStartGenerationRef.current) {
        liveStartingRef.current = false;
        return;
      }
      setLiveMicChunks(0);
      const blobToBase64 = (blob: Blob) =>
        new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onloadend = () => {
            const resStr = String(reader.result || '');
            const idx = resStr.indexOf(',');
            resolve(idx >= 0 ? resStr.slice(idx + 1) : resStr);
          };
          reader.onerror = () => reject(new Error('音频编码失败'));
          reader.readAsDataURL(blob);
        });

      const handle = await startWavChunkStream({
        chunkDurationMs: 4500,
        onChunk: async (wavBlob, offsetSec) => {
          if (generation !== liveStartGenerationRef.current) return;
          const activeWs = wsRef.current;
          if (activeWs && activeWs.readyState === WebSocket.OPEN) {
            try {
              const audio_base64 = await blobToBase64(wavBlob);
              if (generation !== liveStartGenerationRef.current) return;
              activeWs.send(
                JSON.stringify({
                  type: 'audio_chunk',
                  audio_base64,
                  speaker_name: speakerRef.current,
                  language: meeting.language || 'zh',
                  auto_translate: autoTranslateRef.current,
                  offset_sec: offsetSec,
                })
              );
              return;
            } catch {
              // Fall back to HTTP chunk upload
            }
          }
          const res = await api.uploadLiveAudioChunk(meeting.id, wavBlob, {
            speaker_name: speakerRef.current,
            language: meeting.language || 'zh',
            auto_translate: autoTranslateRef.current,
            offset_sec: offsetSec,
          });
          if (generation !== liveStartGenerationRef.current) return;
          if (res.status === 'transcribed' && res.segments.length > 0) {
            setLiveMicChunks((n) => n + res.segments.length);
            await onRefresh();
          } else if (res.status === 'audio_only' || res.status === 'unavailable') {
            await stopLiveMic();
            notify(res.message || '当前未配置可用 ASR 识别引擎，请在「后台管理 → 系统设置」配置后重试', 'error');
          }
        },
        onError: (err) => {
          if (generation === liveStartGenerationRef.current) {
            notify(`实时分片识别异常：${err.message}`, 'error');
          }
        },
      });
      if (generation !== liveStartGenerationRef.current) {
        try {
          await handle.stop();
        } catch {
          // ignore cleanup failure for a discarded stream
        }
        return;
      }
      liveStartingRef.current = false;
      micStreamRef.current = handle;
      setLiveMicActive(true);
      notify('已开启同传大屏麦克风收音，语音将每 4 秒自动识别并双语上屏', 'success');
    } catch (err) {
      if (generation === liveStartGenerationRef.current) {
        liveStartingRef.current = false;
        notify(`无法启动麦克风收音：${(err as Error).message}`, 'error');
      }
    }
  };

  const handleTranslateAll = async () => {
    setTranslatingAll(true);
    try {
      await api.translateMeeting(meeting.id, {
        source_language: meeting.language || 'zh',
        target_language: meeting.target_language || 'en',
        include_minutes: false,
        polish: true,
      });
      await onRefresh();
      notify('已补全全部双语同传译文', 'success');
    } catch (err) {
      notify(`翻译失败：${(err as Error).message}`, 'error');
    } finally {
      setTranslatingAll(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[100] bg-slate-950 text-white flex flex-col">
      {/* Subtle ambient glow */}
      <div className="pointer-events-none fixed inset-0 bg-[radial-gradient(ellipse_at_top,_rgba(99,102,241,0.18),_transparent_55%),radial-gradient(ellipse_at_bottom_right,_rgba(139,92,246,0.14),_transparent_50%)]" />

      {/* Top Theater Bar */}
      <header className="relative z-10 px-6 py-4 border-b border-white/10 bg-slate-950/80 backdrop-blur-md flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-3 min-w-0">
          <div className="flex items-center gap-2 px-2.5 py-1 rounded-full bg-emerald-500/15 border border-emerald-400/30 text-emerald-300 text-xs font-medium shrink-0">
            <Radio className="w-3.5 h-3.5 animate-pulse" />
            同传大屏 LIVE
          </div>
          <h2 className="text-base font-bold text-white truncate max-w-xl">{meeting.title}</h2>
          <span className="px-2.5 py-0.5 rounded-full bg-indigo-500/20 border border-indigo-400/30 text-indigo-200 text-xs font-mono shrink-0">
            {LANG_LABELS[meeting.language] || meeting.language} → {LANG_LABELS[meeting.target_language] || meeting.target_language}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Font Scale Switcher */}
          <div className="inline-flex items-center rounded-xl bg-white/5 border border-white/10 p-1 text-xs">
            <Type className="w-3.5 h-3.5 text-slate-400 mx-1.5" />
            {(['standard', 'large', 'xlarge'] as FontScale[]).map((sc) => (
              <button
                key={sc}
                onClick={() => setFontScale(sc)}
                className={`px-2.5 py-1 rounded-lg font-medium transition-colors ${
                  fontScale === sc
                    ? 'bg-indigo-600 text-white'
                    : 'text-slate-300 hover:text-white'
                }`}
              >
                {FONT_CLASSES[sc].label}
              </button>
            ))}
          </div>

          <button
            onClick={() => setAutoScroll((v) => !v)}
            className={`h-8 px-3 rounded-xl border text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
              autoScroll
                ? 'bg-indigo-500/20 border-indigo-400/40 text-indigo-200'
                : 'bg-white/5 border-white/10 text-slate-400 hover:text-white'
            }`}
          >
            <ArrowDownCircle className="w-3.5 h-3.5" />
            自动滚屏
          </button>

          <button
            onClick={handleTranslateAll}
            disabled={translatingAll || segments.length === 0}
            className="h-8 px-3 rounded-xl bg-violet-600/80 hover:bg-violet-600 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
          >
            {translatingAll ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Languages className="w-3.5 h-3.5" />}
            补全双语译文
          </button>

          <button
            onClick={() => {
              void stopLiveMic().finally(onClose);
            }}
            className="h-8 px-3 rounded-xl bg-white/10 hover:bg-white/20 text-white text-xs font-medium inline-flex items-center gap-1"
          >
            <X className="w-4 h-4" /> 退出大屏
          </button>
        </div>
      </header>

      {/* Theater Subtitle Stage */}
      <div
        ref={stageRef}
        className="relative z-10 flex-1 overflow-y-auto px-6 sm:px-12 py-8 max-w-6xl w-full mx-auto space-y-5"
      >
        {segments.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center py-20 text-slate-400 space-y-3">
            <Languages className="w-12 h-12 text-indigo-400/60" />
            <p className="text-lg font-semibold text-slate-200">等待实时双语字幕推流...</p>
            <p className="text-xs text-slate-400">
              点击下方「麦克风实时同传」开启语音分片自动转写与翻译，或在输入框直接发送现场实时发言
            </p>
          </div>
        ) : (
          segments.map((seg, idx) => {
            const isLatest = idx === segments.length - 1;
            const spColor = getSpeakerColor(seg.speaker_name || '未知');
            return (
              <div
                key={seg.id}
                className={`rounded-2xl p-6 border transition-all ${
                  isLatest
                    ? 'bg-white/[0.08] border-indigo-400/50 shadow-[0_0_40px_-12px_rgba(99,102,241,0.45)]'
                    : 'bg-white/[0.03] border-white/10 opacity-85 hover:opacity-100'
                }`}
              >
                <div className="flex items-center justify-between gap-3 mb-3">
                  <div className="flex items-center gap-2.5">
                    <span className={`w-2.5 h-2.5 rounded-full ${spColor.dot}`} />
                    <span className="text-sm font-bold text-indigo-200 tracking-wide">
                      {seg.speaker_name}
                    </span>
                    {isLatest && (
                      <span className="px-2 py-0.5 rounded-full bg-indigo-500/30 text-indigo-200 text-[10px] font-medium">
                        最新字幕
                      </span>
                    )}
                  </div>
                  <span className="inline-flex items-center gap-1 font-mono text-xs text-slate-400">
                    <Clock className="w-3 h-3" />
                    {formatSeconds(seg.start_time)} - {formatSeconds(seg.end_time)}
                  </span>
                </div>

                <p className={`font-semibold text-white tracking-wide ${fontCfg.src}`}>
                  {seg.cleaned_text || seg.text}
                </p>

                <div className="mt-3 pt-3 border-t border-white/10">
                  {seg.translated_text ? (
                    <p className={`text-indigo-200/95 font-normal ${fontCfg.tgt}`}>
                      {seg.translated_text}
                    </p>
                  ) : (
                    <p className="text-sm text-slate-500 italic">
                      译文待生成（可开启下方“自动双语翻译”或点击顶部“补全双语译文”）
                    </p>
                  )}
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Bottom Interactive Live Control Dock */}
      <footer className="relative z-10 px-6 py-4 border-t border-white/10 bg-slate-900/90 backdrop-blur-md">
        <div className="max-w-6xl mx-auto flex flex-wrap items-center gap-2.5">
          <select
            value={speaker}
            onChange={(e) => setSpeaker(e.target.value)}
            className="h-10 px-3 rounded-xl bg-white/10 border border-white/15 text-xs font-medium text-white focus:outline-none focus:ring-2 focus:ring-indigo-400"
          >
            {speakerOptions.map((sp) => (
              <option key={sp} value={sp} className="bg-slate-900 text-white">
                {sp}
              </option>
            ))}
          </select>

          <input
            type="text"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
            placeholder="输入现场实时发言内容，按 Enter 立即在大屏双语滚动上屏..."
            className="flex-1 min-w-[240px] h-10 px-4 rounded-xl bg-white/10 border border-white/15 text-sm text-white placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-400"
          />

          <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer select-none px-2">
            <input
              type="checkbox"
              checked={autoTranslate}
              onChange={(e) => setAutoTranslate(e.target.checked)}
              className="rounded border-slate-500 bg-slate-800 text-indigo-500 focus:ring-indigo-400"
            />
            自动双语翻译
          </label>

          <button
            onClick={() => void handleSend()}
            disabled={sending || !text.trim()}
            className="h-10 px-4 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
          >
            {sending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
            发送上屏
          </button>

          <button
            type="button"
            onClick={() => void toggleLiveMic()}
            className={`h-10 px-4 rounded-xl text-white text-xs font-medium inline-flex items-center gap-1.5 transition-colors ${
              liveMicActive
                ? 'bg-rose-600 hover:bg-rose-500 animate-pulse'
                : 'bg-emerald-600/90 hover:bg-emerald-500'
            }`}
          >
            {liveMicActive ? (
              <>
                <Square className="w-3.5 h-3.5 fill-current" />
                停止收音{liveMicChunks > 0 ? ` (${liveMicChunks})` : ''}
              </>
            ) : (
              <>
                <Mic className="w-3.5 h-3.5" />
                麦克风实时同传
              </>
            )}
          </button>
        </div>
      </footer>
    </div>
  );
};

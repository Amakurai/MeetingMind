import React, { useEffect, useRef, useState } from 'react';
import {
  UploadCloud,
  Mic,
  MicOff,
  Send,
  Radio,
  Sparkles,
  Volume2,
  Loader2,
  Wifi,
  WifiOff,
  FileAudio,
  Download,
  FileText,
  Square,
  Circle,
} from 'lucide-react';
import { api } from '../api/client';
import type { Meeting, TranscriptSegment } from '../types';
import { formatSeconds } from '../utils/format';
import { downloadFromUrl } from '../utils/desktop';
import { Modal } from './Modal';
import { useToast } from './Toast';

export interface AudioSeekRequest {
  time: number;
  seq: number;
}

interface AudioRecorderUploaderProps {
  meeting: Meeting;
  speakers: string[];
  seekRequest?: AudioSeekRequest | null;
  onSegmentsAdded: (newSegments?: TranscriptSegment[], replace?: boolean) => void;
  onMeetingUpdated: () => void;
}

interface SpeechRecognitionEventLike {
  resultIndex?: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
}

interface SpeechRecognitionInstance {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((e: SpeechRecognitionEventLike) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

const IMPORT_PLACEHOLDER = `[00:05] 林致远：大家好，今天我们评审 MeetingMind v2.1 新版本上线计划。
[00:22] 陈思琪：Hybrid RAG 检索与智能术语挖掘接口已经就绪，召回准确率超过 92%。
[00:40] 王昊然：音频能量切分与大屏同传字幕已联调完毕，建议周五前完成压测。`;

function encodeMonoWav(audioBuffer: AudioBuffer): Blob {
  const numChannels = audioBuffer.numberOfChannels;
  const srcRate = audioBuffer.sampleRate;
  const targetRate = 16000;
  const srcLength = audioBuffer.length;

  // Mix down to mono
  const mono = new Float32Array(srcLength);
  for (let ch = 0; ch < numChannels; ch++) {
    const channelData = audioBuffer.getChannelData(ch);
    for (let i = 0; i < srcLength; i++) {
      mono[i] += channelData[i] / numChannels;
    }
  }

  // Simple linear downsample to 16kHz for compact WAV & accurate RMS VAD
  const ratio = srcRate / targetRate;
  const outLength = Math.max(1, Math.floor(srcLength / ratio));
  const buffer = new ArrayBuffer(44 + outLength * 2);
  const view = new DataView(buffer);

  const writeStr = (offset: number, str: string) => {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  };

  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + outLength * 2, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, 'data');
  view.setUint32(40, outLength * 2, true);

  let offset = 44;
  for (let i = 0; i < outLength; i++) {
    const srcIdx = Math.min(srcLength - 1, Math.floor(i * ratio));
    const sample = Math.max(-1, Math.min(1, mono[srcIdx]));
    view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
    offset += 2;
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

async function blobToUploadableAudioFile(blob: Blob): Promise<File> {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(
    now.getHours()
  )}${pad(now.getMinutes())}${pad(now.getSeconds())}`;

  // Attempt client-side conversion to 16kHz PCM WAV so offline Python wave VAD works accurately
  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (AudioCtx && blob.size > 0 && blob.size < 40 * 1024 * 1024) {
    let ctx: AudioContext | null = null;
    try {
      ctx = new AudioCtx();
      const arrayBuf = await blob.arrayBuffer();
      const decoded = await ctx.decodeAudioData(arrayBuf.slice(0));
      const wavBlob = encodeMonoWav(decoded);
      return new File([wavBlob], `mic_recording_${stamp}.wav`, { type: 'audio/wav' });
    } catch {
      // Fall back to original recorded format
    } finally {
      if (ctx) {
        ctx.close().catch(() => {});
      }
    }
  }

  const ext = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm';
  return new File([blob], `mic_recording_${stamp}.${ext}`, {
    type: blob.type || 'audio/webm',
  });
}

export const AudioRecorderUploader: React.FC<AudioRecorderUploaderProps> = ({
  meeting,
  speakers,
  seekRequest,
  onSegmentsAdded,
  onMeetingUpdated,
}) => {
  const { notify } = useToast();
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const audioBoxRef = useRef<HTMLDivElement | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const onSegmentsAddedRef = useRef(onSegmentsAdded);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);

  // Local MediaRecorder refs
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const recordedChunksRef = useRef<Blob[]>([]);
  const recordTimerRef = useRef<number | null>(null);

  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [downloadingSample, setDownloadingSample] = useState(false);
  const [replaceExisting, setReplaceExisting] = useState(false);
  const [audioVersion, setAudioVersion] = useState(0);
  const [audioHighlighted, setAudioHighlighted] = useState(false);

  // Local Microphone Recording state
  const [recording, setRecording] = useState(false);
  const [recordElapsedSec, setRecordElapsedSec] = useState(0);

  const [speakerName, setSpeakerName] = useState(speakers[0] || '主持人');
  const [customSpeaker, setCustomSpeaker] = useState('');
  const [liveText, setLiveText] = useState('');
  const [autoTranslate, setAutoTranslate] = useState(true);
  const [sendingLive, setSendingLive] = useState(false);
  const [simulating, setSimulating] = useState(false);
  const [wsConnected, setWsConnected] = useState(false);

  // Batch Text Import Modal
  const [importOpen, setImportOpen] = useState(false);
  const [importRaw, setImportRaw] = useState('');
  const [importDefaultSpeaker, setImportDefaultSpeaker] = useState(speakers[0] || '发言人');
  const [importReplace, setImportReplace] = useState(false);
  const [importing, setImporting] = useState(false);

  const [listening, setListening] = useState(false);
  const mediaRecorderSupported =
    typeof window !== 'undefined' &&
    typeof navigator !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia) &&
    typeof MediaRecorder !== 'undefined';

  const speechSupported =
    typeof window !== 'undefined' &&
    Boolean(
      (window as unknown as Record<string, unknown>).SpeechRecognition ||
        (window as unknown as Record<string, unknown>).webkitSpeechRecognition
    );

  // Keep latest callback ref for WebSocket handlers (no stale closures)
  useEffect(() => {
    onSegmentsAddedRef.current = onSegmentsAdded;
  }, [onSegmentsAdded]);

  useEffect(() => {
    if (speakers.length > 0 && !speakers.includes(speakerName) && speakerName === '主持人') {
      setSpeakerName(speakers[0]);
      setImportDefaultSpeaker(speakers[0]);
    }
  }, [speakers, speakerName]);

  // Respond to Click-to-Seek requests from TranscriptPanel / ActionItemsPanel
  useEffect(() => {
    if (!seekRequest) return;
    const audioEl = audioRef.current;
    if (!audioEl || !meeting.audio_file_path) {
      notify('当前会议尚未上传录音文件，无法跳转播放', 'info');
      return;
    }

    const seekAndPlay = () => {
      try {
        const target = Math.max(0, seekRequest.time);
        audioEl.currentTime = Number.isFinite(audioEl.duration)
          ? Math.min(target, Math.max(0, audioEl.duration - 0.1))
          : target;
        void audioEl.play().catch(() => {});
      } catch {
        // ignore seek errors
      }
    };

    if (audioEl.readyState >= 1) {
      seekAndPlay();
    } else {
      const onLoaded = () => {
        audioEl.removeEventListener('loadedmetadata', onLoaded);
        seekAndPlay();
      };
      audioEl.addEventListener('loadedmetadata', onLoaded);
      audioEl.load();
    }

    audioBoxRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    setAudioHighlighted(true);
    const t = window.setTimeout(() => setAudioHighlighted(false), 1200);
    return () => window.clearTimeout(t);
  }, [seekRequest, meeting.audio_file_path, notify]);

  // Connect WebSocket with bounded exponential backoff auto-reconnect
  useEffect(() => {
    let closedByCleanup = false;
    let heartbeat: number | undefined;
    let reconnectTimer: number | undefined;
    let reconnectAttempts = 0;
    const MAX_RECONNECTS = 5;

    const connect = () => {
      if (closedByCleanup) return;
      try {
        const ws = new WebSocket(api.getTranscriptWsUrl(meeting.id));
        wsRef.current = ws;

        ws.onopen = () => {
          if (closedByCleanup) {
            ws.close();
            return;
          }
          reconnectAttempts = 0;
          setWsConnected(true);
          heartbeat = window.setInterval(() => {
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'ping' }));
            }
          }, 25000);
        };

        ws.onmessage = (evt) => {
          try {
            const msg = JSON.parse(evt.data);
            if (msg.type === 'pong') return;
            if (msg.type === 'transcript' || msg.type === 'segment' || msg.segment || msg.id) {
              const seg = (msg.segment ?? msg.data ?? msg) as TranscriptSegment;
              if (seg && seg.text) {
                onSegmentsAddedRef.current([seg], false);
              } else {
                onSegmentsAddedRef.current();
              }
            }
          } catch {
            // ignore non-json frames
          }
        };

        ws.onclose = () => {
          setWsConnected(false);
          if (heartbeat) {
            window.clearInterval(heartbeat);
            heartbeat = undefined;
          }
          if (!closedByCleanup && reconnectAttempts < MAX_RECONNECTS) {
            const delay = Math.min(16000, 1000 * Math.pow(2, reconnectAttempts));
            reconnectAttempts += 1;
            reconnectTimer = window.setTimeout(connect, delay);
          }
        };

        ws.onerror = () => {
          if (!closedByCleanup) setWsConnected(false);
        };
      } catch {
        setWsConnected(false);
      }
    };

    connect();

    return () => {
      closedByCleanup = true;
      if (heartbeat) window.clearInterval(heartbeat);
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (recognitionRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          // ignore
        }
      }
      if (recordTimerRef.current) {
        window.clearInterval(recordTimerRef.current);
        recordTimerRef.current = null;
      }
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // ignore
        }
      }
      if (mediaStreamRef.current) {
        mediaStreamRef.current.getTracks().forEach((tr) => tr.stop());
        mediaStreamRef.current = null;
      }
    };
  }, [meeting.id]);

  const handleFileUpload = async (file: File) => {
    setUploading(true);
    try {
      const res = await api.uploadAudio(meeting.id, file, {
        language: meeting.language || 'zh',
        speaker_hints: speakers.join(','),
        replace_existing: replaceExisting,
      });
      setAudioVersion((v) => v + 1);
      onSegmentsAdded(res.segments, replaceExisting);
      onMeetingUpdated();
      notify(
        `音频「${file.name}」转写完成，共生成 ${res.segments.length} 条带时间戳片段${
          res.audio_duration_sec ? `（时长 ${formatSeconds(res.audio_duration_sec)}）` : ''
        }`,
        'success'
      );
    } catch (err) {
      notify(`音频上传转写失败：${(err as Error).message}`, 'error');
    } finally {
      setUploading(false);
    }
  };

  const stopMediaTracks = () => {
    if (recordTimerRef.current) {
      window.clearInterval(recordTimerRef.current);
      recordTimerRef.current = null;
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }
  };

  const startLocalRecording = async () => {
    if (!mediaRecorderSupported) {
      notify('当前运行环境不支持本地麦克风录音，请直接拖拽上传音频文件', 'info');
      return;
    }
    if (uploading || recording) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      recordedChunksRef.current = [];

      const candidates = [
        'audio/webm;codecs=opus',
        'audio/webm',
        'audio/ogg;codecs=opus',
        'audio/mp4',
      ];
      const mimeType = candidates.find((m) => MediaRecorder.isTypeSupported(m));
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          recordedChunksRef.current.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        stopMediaTracks();
        setRecording(false);
        const chunks = recordedChunksRef.current;
        recordedChunksRef.current = [];
        if (chunks.length === 0) {
          notify('未捕获到有效音频数据', 'info');
          return;
        }
        const rawBlob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
        const audioFile = await blobToUploadableAudioFile(rawBlob);
        await handleFileUpload(audioFile);
      };

      recorder.onerror = () => {
        stopMediaTracks();
        setRecording(false);
        notify('本地录音出现异常，已自动停止', 'error');
      };

      recorder.start(500);
      setRecording(true);
      setRecordElapsedSec(0);
      recordTimerRef.current = window.setInterval(() => {
        setRecordElapsedSec((s) => s + 1);
      }, 1000);
      notify('已开启本地麦克风录音，点击“停止并转写”即可自动生成时间轴', 'info');
    } catch (err) {
      stopMediaTracks();
      setRecording(false);
      const msg = (err as Error).name === 'NotAllowedError'
        ? '未授予麦克风权限，请在系统隐私设置中允许访问麦克风'
        : (err as Error).name === 'NotFoundError'
          ? '未检测到可用麦克风设备'
          : (err as Error).message || '无法启动本地录音';
      notify(msg, 'error');
    }
  };

  const stopLocalRecording = () => {
    const rec = mediaRecorderRef.current;
    if (rec && rec.state !== 'inactive') {
      rec.stop();
    } else {
      stopMediaTracks();
      setRecording(false);
    }
  };

  const handleDownloadSample = async () => {
    setDownloadingSample(true);
    try {
      const filename = `meeting_${meeting.id}_sample.wav`;
      const res = await downloadFromUrl(api.getSampleAudioUrl(meeting.id), filename);
      if (res.cancelled) return;
      if (res.ok) {
        notify(res.path ? `测试 WAV 已保存至：${res.path}` : `已开始下载 ${filename}`, 'success');
      } else {
        notify(res.error || '下载测试音频失败', 'error');
      }
    } finally {
      setDownloadingSample(false);
    }
  };

  const activeSpeaker = speakerName === '__custom__' ? customSpeaker.trim() || '发言人' : speakerName;

  const handleSendRealtime = async (textOverride?: string) => {
    const content = (textOverride ?? liveText).trim();
    if (!content) return;

    setSendingLive(true);
    try {
      if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
        wsRef.current.send(
          JSON.stringify({
            type: 'transcript',
            speaker_name: activeSpeaker,
            text: content,
            language: meeting.language || 'zh',
            source: listening ? 'web_speech' : 'realtime',
            auto_translate: autoTranslate,
          })
        );
        if (!textOverride) setLiveText('');
      } else {
        const added = await api.pushRealtimeTranscript(meeting.id, {
          speaker_name: activeSpeaker,
          text: content,
          language: meeting.language || 'zh',
          source: listening ? 'web_speech' : 'realtime',
          auto_translate: autoTranslate,
        });
        onSegmentsAdded(added, false);
        if (!textOverride) setLiveText('');
      }
      notify(autoTranslate ? '实时发言已写入并同步生成双语译文' : '实时发言已写入转写流', 'success');
    } catch (err) {
      notify(`发送失败：${(err as Error).message}`, 'error');
    } finally {
      setSendingLive(false);
    }
  };

  const handleSimulateStream = async () => {
    setSimulating(true);
    try {
      const added = await api.simulateRealtimeStream(meeting.id, autoTranslate);
      onSegmentsAdded(added, false);
      notify(`已模拟推送 ${added.length} 条实时同传语音片段`, 'success');
    } catch (err) {
      notify(`模拟流推送失败：${(err as Error).message}`, 'error');
    } finally {
      setSimulating(false);
    }
  };

  const handleImportText = async () => {
    if (!importRaw.trim()) {
      notify('请粘贴需要导入的对话文本稿', 'error');
      return;
    }
    setImporting(true);
    try {
      const added = await api.importTranscriptText(meeting.id, {
        raw_text: importRaw.trim(),
        default_speaker: importDefaultSpeaker.trim() || '发言人',
        language: meeting.language || 'zh',
        replace_existing: importReplace,
      });
      onSegmentsAdded(added, importReplace);
      setImportOpen(false);
      setImportRaw('');
      notify(`已成功结构化解析并导入 ${added.length} 条带时间戳转写片段`, 'success');
    } catch (err) {
      notify(`批量导入文本失败：${(err as Error).message}`, 'error');
    } finally {
      setImporting(false);
    }
  };

  const toggleVoiceDictation = () => {
    if (!speechSupported) {
      notify('当前环境不支持浏览器在线听写，请使用左侧「本地录音」功能', 'info');
      return;
    }

    if (listening && recognitionRef.current) {
      recognitionRef.current.stop();
      setListening(false);
      return;
    }

    const Ctor = ((window as unknown as Record<string, unknown>).SpeechRecognition ||
      (window as unknown as Record<string, unknown>).webkitSpeechRecognition) as new () => SpeechRecognitionInstance;

    try {
      const rec = new Ctor();
      rec.lang = meeting.language === 'en' ? 'en-US' : 'zh-CN';
      rec.continuous = true;
      rec.interimResults = true;

      rec.onresult = (event) => {
        const startIdx = typeof event.resultIndex === 'number' ? event.resultIndex : 0;
        let finalTranscript = '';
        let interim = '';
        for (let i = startIdx; i < event.results.length; i++) {
          const item = event.results[i];
          if (item.isFinal) finalTranscript += item[0].transcript;
          else interim += item[0].transcript;
        }
        if (finalTranscript.trim()) {
          setLiveText((prev) => (prev ? `${prev} ${finalTranscript.trim()}` : finalTranscript.trim()));
        } else if (interim) {
          setLiveText((prev) => (prev ? prev : interim));
        }
      };

      rec.onerror = (e) => {
        setListening(false);
        const hint =
          e.error === 'network' || e.error === 'service-not-allowed'
            ? '离线桌面环境不支持在线语音听写，请改用左侧「本地录音」'
            : `语音听写中断：${e.error}`;
        notify(hint, 'info');
      };

      rec.onend = () => {
        setListening(false);
      };

      recognitionRef.current = rec;
      rec.start();
      setListening(true);
      notify('已开启语音听写，请开始讲话', 'info');
    } catch {
      setListening(false);
      notify('无法启动语音听写，请使用左侧「本地录音」功能', 'info');
    }
  };

  const speakerOptions = Array.from(new Set([...speakers, '主持人', '产品经理', '架构师', '客户代表']));

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
      {/* Audio File Upload, Local Mic Recording & Playback */}
      <div className="lg:col-span-5 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-col justify-between gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="w-7 h-7 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center">
              <FileAudio className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">本地录音与音频转写</h3>
              <p className="text-[11px] text-slate-500">支持本地麦克风录制及 WAV / MP3 / M4A / WebM</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleDownloadSample}
              disabled={downloadingSample}
              className="px-2 py-1 rounded-lg bg-slate-100 hover:bg-indigo-50 text-slate-600 hover:text-indigo-700 text-[11px] font-medium inline-flex items-center gap-1 transition-colors disabled:opacity-50"
              title="下载一段可触发真实 3 段 VAD 切分的测试 WAV 音频"
            >
              {downloadingSample ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Download className="w-3 h-3" />
              )}
              测试 WAV
            </button>
            <label className="flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={replaceExisting}
                onChange={(e) => setReplaceExisting(e.target.checked)}
                className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
              />
              覆盖旧转写
            </label>
          </div>
        </div>

        {/* Local Microphone Recorder + Drag-Drop Upload */}
        <div className="flex flex-col sm:flex-row items-stretch gap-2">
          <button
            type="button"
            onClick={recording ? stopLocalRecording : () => void startLocalRecording()}
            disabled={uploading || (!mediaRecorderSupported && !recording)}
            title={
              mediaRecorderSupported
                ? recording
                  ? '停止录音并自动上传转写'
                  : '使用本机麦克风离线录音并自动转写'
                : '当前环境不支持本地录音'
            }
            className={`sm:w-36 shrink-0 rounded-xl border px-3 py-2.5 flex flex-col items-center justify-center gap-1 text-xs font-medium transition-all disabled:opacity-50 ${
              recording
                ? 'bg-rose-50 border-rose-300 text-rose-700 shadow-sm'
                : 'bg-indigo-50/70 hover:bg-indigo-100/80 border-indigo-200 text-indigo-700'
            }`}
          >
            {recording ? (
              <>
                <div className="inline-flex items-center gap-1.5">
                  <Circle className="w-2.5 h-2.5 fill-rose-500 text-rose-500 animate-pulse" />
                  <span className="font-mono font-semibold">{formatSeconds(recordElapsedSec)}</span>
                </div>
                <span className="inline-flex items-center gap-1 text-[11px] text-rose-600">
                  <Square className="w-3 h-3 fill-current" /> 停止并转写
                </span>
              </>
            ) : (
              <>
                <Mic className="w-5 h-5 text-indigo-600" />
                <span>本地录音</span>
                <span className="text-[10px] text-indigo-500 font-normal">离线直录转写</span>
              </>
            )}
          </button>

          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              const file = e.dataTransfer.files?.[0];
              if (file) void handleFileUpload(file);
            }}
            onClick={() => !uploading && !recording && fileInputRef.current?.click()}
            className={`flex-1 border-2 border-dashed rounded-xl px-3.5 py-3 text-center cursor-pointer transition-all flex items-center justify-center ${
              dragging
                ? 'border-indigo-500 bg-indigo-50/70'
                : 'border-slate-200 hover:border-indigo-300 hover:bg-slate-50/80'
            }`}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept="audio/*,.wav,.mp3,.m4a,.ogg,.webm,.flac"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) void handleFileUpload(file);
                e.target.value = '';
              }}
            />
            {uploading ? (
              <div className="flex items-center justify-center gap-2 text-indigo-600 py-1">
                <Loader2 className="w-4 h-4 animate-spin" />
                <span className="text-xs font-medium">正在上传音频并执行智能语音转写...</span>
              </div>
            ) : (
              <div className="flex flex-col items-center gap-0.5">
                <UploadCloud className="w-4 h-4 text-indigo-500" />
                <div className="text-xs font-medium text-slate-700">
                  拖拽音频到此处，或 <span className="text-indigo-600 underline">选择文件</span>
                </div>
                <div className="text-[10px] text-slate-400">自动解析时长与能量分段写入时间轴</div>
              </div>
            )}
          </div>
        </div>

        {meeting.audio_file_path && (
          <div
            ref={audioBoxRef}
            className={`bg-slate-50 rounded-xl p-2.5 border transition-all ${
              audioHighlighted
                ? 'border-indigo-400 ring-2 ring-indigo-500/20 bg-indigo-50/40'
                : 'border-slate-200/70'
            }`}
          >
            <div className="flex items-center justify-between text-[11px] text-slate-600 mb-1.5">
              <span className="flex items-center gap-1 font-medium text-slate-700">
                <Volume2 className="w-3.5 h-3.5 text-indigo-500" />
                当前会议录音回放
                <span className="text-[10px] font-normal text-slate-400">（点击下方时间戳可联动定位）</span>
              </span>
              {meeting.audio_duration_sec != null && (
                <span className="font-mono text-slate-500">
                  总时长 {formatSeconds(meeting.audio_duration_sec)}
                </span>
              )}
            </div>
            <audio
              ref={audioRef}
              key={audioVersion}
              controls
              className="w-full h-8"
              src={`${api.getAudioUrl(meeting.id)}?v=${audioVersion}`}
            />
          </div>
        )}
      </div>

      {/* Realtime Input, Batch Import & Live Streaming */}
      <div className="lg:col-span-7 bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-col justify-between gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="w-7 h-7 rounded-lg bg-emerald-50 text-emerald-600 flex items-center justify-center">
              <Radio className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">实时发言与同传推流</h3>
              <p className="text-[11px] text-slate-500">WebSocket 实时写入字幕，支持批量导入与自动翻译</p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <span
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium border ${
                wsConnected
                  ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                  : 'bg-slate-100 text-slate-500 border-slate-200'
              }`}
            >
              {wsConnected ? <Wifi className="w-3 h-3" /> : <WifiOff className="w-3 h-3" />}
              {wsConnected ? 'WS 已连接' : 'REST 模式'}
            </span>

            <button
              onClick={() => setImportOpen(true)}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-slate-100 hover:bg-slate-200/80 text-slate-700 transition-colors"
            >
              <FileText className="w-3.5 h-3.5 text-slate-500" />
              批量导入文本稿
            </button>

            <button
              onClick={handleSimulateStream}
              disabled={simulating}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-50 text-indigo-700 hover:bg-indigo-100 border border-indigo-200/80 transition-colors disabled:opacity-50"
            >
              {simulating ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              一键模拟实时同传流
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={speakerName}
            onChange={(e) => setSpeakerName(e.target.value)}
            className="h-9 px-2.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-medium text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
          >
            {speakerOptions.map((sp) => (
              <option key={sp} value={sp}>
                {sp}
              </option>
            ))}
            <option value="__custom__">+ 自定义说话人</option>
          </select>

          {speakerName === '__custom__' && (
            <input
              type="text"
              value={customSpeaker}
              onChange={(e) => setCustomSpeaker(e.target.value)}
              placeholder="输入姓名"
              className="h-9 w-28 px-2.5 rounded-lg border border-slate-200 text-xs focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
            />
          )}

          <div className="flex-1 min-w-[200px] flex items-center gap-1.5">
            <input
              type="text"
              value={liveText}
              onChange={(e) => setLiveText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  void handleSendRealtime();
                }
              }}
              placeholder="输入实时发言内容，按 Enter 立即写入会议时间轴..."
              className="flex-1 h-9 px-3 rounded-lg border border-slate-200 text-xs text-slate-800 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-400"
            />

            {speechSupported && (
              <button
                type="button"
                onClick={toggleVoiceDictation}
                title={listening ? '停止在线语音听写' : '开启在线语音听写（需网络，离线请用左侧本地录音）'}
                className={`h-9 px-2.5 rounded-lg border text-xs font-medium inline-flex items-center gap-1 transition-colors ${
                  listening
                    ? 'bg-rose-50 border-rose-300 text-rose-600 animate-pulse'
                    : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                {listening ? <MicOff className="w-3.5 h-3.5" /> : <Mic className="w-3.5 h-3.5" />}
                <span className="hidden xl:inline">{listening ? '听写中' : '听写'}</span>
              </button>
            )}

            <button
              type="button"
              onClick={() => void handleSendRealtime()}
              disabled={sendingLive || !liveText.trim()}
              className="h-9 px-3.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 shadow-sm transition-colors disabled:opacity-50"
            >
              {sendingLive ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
              推流写入
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500 pt-0.5">
          <label className="inline-flex items-center gap-1.5 cursor-pointer select-none font-medium text-indigo-700">
            <input
              type="checkbox"
              checked={autoTranslate}
              onChange={(e) => setAutoTranslate(e.target.checked)}
              className="rounded border-indigo-300 text-indigo-600 focus:ring-indigo-500"
            />
            同步自动翻译（实时写入双语译文）
          </label>
          <span className="text-slate-400">
            语言方向：{meeting.language || 'zh'} → {meeting.target_language || 'en'}
          </span>
        </div>
      </div>

      {/* Batch Import Text Transcript Modal */}
      <Modal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        size="lg"
        title="批量导入对话文本稿"
        subtitle="支持粘贴带时间戳（如 [00:15] 张三：内容）、说话人前缀（张三: 内容）或普通多行分段文本，自动结构化入库"
        footer={
          <>
            <button
              onClick={() => setImportRaw(IMPORT_PLACEHOLDER)}
              className="mr-auto px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200 text-xs font-medium text-slate-700"
            >
              填入示例对话
            </button>
            <button
              onClick={() => setImportOpen(false)}
              className="px-4 py-2 rounded-xl border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-50"
            >
              取消
            </button>
            <button
              onClick={handleImportText}
              disabled={importing || !importRaw.trim()}
              className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-medium inline-flex items-center gap-1.5 disabled:opacity-50"
            >
              {importing && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              解析并导入
            </button>
          </>
        }
      >
        <div className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <label className="font-medium text-slate-700">默认说话人（无前缀行）：</label>
              <input
                type="text"
                value={importDefaultSpeaker}
                onChange={(e) => setImportDefaultSpeaker(e.target.value)}
                className="h-8 w-36 px-2.5 rounded-lg border border-slate-200"
              />
            </div>
            <label className="inline-flex items-center gap-1.5 cursor-pointer text-slate-600">
              <input
                type="checkbox"
                checked={importReplace}
                onChange={(e) => setImportReplace(e.target.checked)}
                className="rounded border-slate-300 text-indigo-600"
              />
              清空并覆盖当前会议已有转写
            </label>
          </div>
          <textarea
            rows={10}
            value={importRaw}
            onChange={(e) => setImportRaw(e.target.value)}
            placeholder={IMPORT_PLACEHOLDER}
            className="w-full p-3 rounded-xl border border-slate-200 font-mono text-xs leading-relaxed focus:outline-none focus:ring-2 focus:ring-indigo-500/30"
          />
        </div>
      </Modal>
    </div>
  );
};

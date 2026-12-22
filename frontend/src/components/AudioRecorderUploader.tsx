import React, { useEffect, useRef, useState } from 'react';
import {
  UploadCloud,
  Mic,
  MicOff,
  Send,
  Radio,
  Volume2,
  Loader2,
  Wifi,
  WifiOff,
  FileAudio,
  FileText,
  Square,
  Circle,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import type { AudioUploadResult, Meeting, SystemSettings, TranscriptSegment } from '../types';
import { formatSeconds } from '../utils/format';
import { downloadFromUrl } from '../utils/desktop';
import { startWavChunkStream, type WavChunkStreamHandle } from '../utils/wavRecorder';
import { Modal } from './Modal';
import { useToast } from './Toast';
import { useConfirm } from './ConfirmDialog';

export interface AudioSeekRequest {
  time: number;
  seq: number;
}

interface AudioRecorderUploaderProps {
  meeting: Meeting;
  speakers: string[];
  seekRequest?: AudioSeekRequest | null;
  onSegmentsAdded: (newSegments?: TranscriptSegment[], replace?: boolean) => void;
  onMeetingUpdated: () => void | Promise<void>;
  onBusyChange?: (busy: boolean) => void;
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

const IMPORT_PLACEHOLDER = `[00:05] 张磊：大家好，今天确认仓储系统 v3.4 波次拣货和欧洲仓接口的联调进度。
[00:22] 李敏：RabbitMQ 回执消费和幂等键校验已经联调完成，复核接口 P95 在 210ms 左右。
[00:40] 王鹏：旧款扫码枪增加本地缓存队列后支持断网补传，建议周四前完成真机压测。`;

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

  // Decode only short clips. Long compressed recordings can expand to gigabytes of PCM.
  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (AudioCtx && blob.size > 0 && blob.size < 4 * 1024 * 1024) {
    let ctx: AudioContext | null = null;
    try {
      ctx = new AudioCtx();
      const arrayBuf = await blob.arrayBuffer();
      const decoded = await ctx.decodeAudioData(arrayBuf);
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

type AudioPhase = 'idle' | 'permission' | 'recording' | 'encoding' | 'uploading' | 'pending';

export const AudioRecorderUploader: React.FC<AudioRecorderUploaderProps> = ({
  meeting,
  speakers,
  seekRequest,
  onSegmentsAdded,
  onMeetingUpdated,
  onBusyChange,
}) => {
  const { notify } = useToast();
  const confirm = useConfirm();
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
  const phaseRef = useRef<AudioPhase>('idle');
  const [phase, setPhase] = useState<AudioPhase>('idle');
  const recording = phase === 'recording';
  const uploading = phase === 'uploading' || phase === 'encoding';
  const active = useRef(false);
  const submitRecording = useRef(false);
  const permissionRequest = useRef(0);
  const busyCallback = useRef(onBusyChange);
  busyCallback.current = onBusyChange;
  const liveInterpretingRef = useRef(false);
  const updatePhase = (next: AudioPhase) => {
    phaseRef.current = next;
    setPhase(next);
    busyCallback.current?.(next !== 'idle' || liveInterpretingRef.current);
  };
  const [settings, setSettings] = useState<SystemSettings | null>(null);
  const [settingsFailed, setSettingsFailed] = useState(false);
  const [settingsAttempt, setSettingsAttempt] = useState(0);
  const [outcome, setOutcome] = useState<AudioUploadResult | null>(null);
  const [pendingAudio, setPendingAudio] = useState<File | null>(null);
  const [pendingUrl, setPendingUrl] = useState('');
  const isDoubao = settings?.asr_mode === 'doubao_asr';
  const isCloud = settings?.asr_mode === 'openai_whisper' || isDoubao;
  const cloudUrl = isDoubao
    ? ((settings?.asr_base_url && !settings.asr_base_url.includes('api.openai.com'))
      ? settings.asr_base_url
      : 'https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash').trim().replace(/\/+$/, '')
    : (settings?.asr_base_url || settings?.llm_base_url || 'https://api.openai.com/v1').trim().replace(/\/+$/, '');
  const expectedTarget = isCloud ? `${settings?.asr_mode}|${cloudUrl}` : settings?.asr_mode;
  const audioOnly = settings?.asr_mode === 'local' && !settings.has_offline_model;
  const settingsReady = !!settings && ['local', 'faster_whisper', 'openai_whisper', 'doubao_asr'].includes(settings.asr_mode);
  const canSelectFile = phase === 'idle' && settingsReady;
  const modeLabel = !settings ? (settingsFailed ? '未能读取语音设置' : '正在读取语音设置…')
    : !settingsReady ? '语音模式无法识别，请前往系统设置重新选择'
    : isCloud ? '云端识别 · 录音将发送至 ' + cloudUrl
    : audioOnly ? '本地保存与分段 · 暂无识别模型，可导入文字稿'
    : '本地 Whisper 识别 · 录音保存在本机';
  const [replaceExisting, setReplaceExisting] = useState(false);
  const [audioVersion, setAudioVersion] = useState(0);
  const [audioHighlighted, setAudioHighlighted] = useState(false);

  // Local Microphone Recording state
  const [recordElapsedSec, setRecordElapsedSec] = useState(0);

  const [speakerName, setSpeakerName] = useState(speakers[0] || '主持人');
  const [customSpeaker, setCustomSpeaker] = useState('');
  const [liveText, setLiveText] = useState('');
  const [interimText, setInterimText] = useState('');
  const [autoTranslate, setAutoTranslate] = useState(true);
  const [sendingLive, setSendingLive] = useState(false);
  const sendingRef = useRef(false);
  const [viewMode, setViewMode] = useState<'all' | 'audio' | 'live'>('all');
  const [liveInterpreting, setLiveInterpreting] = useState(false);
  const [liveChunkCount, setLiveChunkCount] = useState(0);
  const liveMicStreamRef = useRef<WavChunkStreamHandle | null>(null);
  const liveStartGenerationRef = useRef(0);
  const liveStartingRef = useRef(false);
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

  useEffect(() => {
    let current = true;
    setSettings(null);
    setSettingsFailed(false);
    api.getSettings().then((value) => {
      if (current) setSettings(value);
    }).catch(() => {
      if (current) setSettingsFailed(true);
    });
    return () => { current = false; };
  }, [meeting.id, settingsAttempt]);

  useEffect(() => {
    if (!pendingAudio) return;
    const url = URL.createObjectURL(pendingAudio);
    setPendingUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [pendingAudio]);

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
    active.current = true;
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
          if (reconnectAttempts > 0) onSegmentsAddedRef.current();
          reconnectAttempts = 0;
          setWsConnected(true);
          heartbeat = window.setInterval(() => {
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'ping' }));
            }
          }, 25000);
        };

        ws.onmessage = (evt) => {
          if (closedByCleanup || wsRef.current !== ws) return;
          try {
            const msg = JSON.parse(evt.data);
            if (msg.type === 'pong') return;
            if (msg.type === 'transcript' || msg.type === 'segment' || msg.segment || msg.id) {
              const seg = (msg.segment ?? msg.data ?? msg) as TranscriptSegment;
              if (seg?.meeting_id != null && seg.meeting_id !== meeting.id) return;
              if (seg && seg.text) {
                onSegmentsAddedRef.current([seg], msg.replace_existing === true);
              } else {
                onSegmentsAddedRef.current();
              }
            }
          } catch {
            // ignore non-json frames
          }
        };

        ws.onclose = () => {
          if (closedByCleanup || wsRef.current !== ws) return;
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
      active.current = false;
      submitRecording.current = false;
      busyCallback.current?.(false);
      if (heartbeat) window.clearInterval(heartbeat);
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      if (recognitionRef.current) {
        const recognition = recognitionRef.current;
        recognitionRef.current = null;
        recognition.onresult = recognition.onerror = recognition.onend = null;
        try {
          recognition.stop();
        } catch {
          // ignore
        }
      }
      if (recordTimerRef.current) {
        window.clearInterval(recordTimerRef.current);
        recordTimerRef.current = null;
      }
      const recorder = mediaRecorderRef.current;
      if (recorder) {
        recorder.onstop = null;
        recorder.ondataavailable = null;
        recorder.onerror = null;
        if (recorder.state !== 'inactive') recorder.stop();
        mediaRecorderRef.current = null;
      }
      // Invalidate a startWavChunkStream() call still awaiting microphone permission.
      liveStartGenerationRef.current += 1;
      liveStartingRef.current = false;
      if (liveMicStreamRef.current) {
        const handle = liveMicStreamRef.current;
        liveMicStreamRef.current = null;
        liveInterpretingRef.current = false;
        void handle.stop();
      }
      mediaStreamRef.current?.getTracks().forEach((track) => track.stop());
      mediaStreamRef.current = null;
      recordedChunksRef.current = [];
    };
  }, [meeting.id]);

  const processAudio = async (file: File | null, recorded = false) => {
    if (!active.current || !settingsReady) return;
    if (phaseRef.current !== 'idle' && !(recorded && ['encoding', 'pending'].includes(phaseRef.current))) return;
    updatePhase('uploading');
    let keepRecording = Boolean(file && recorded);
    try {
      let replace = replaceExisting && !audioOnly;
      let expectedUpdatedAt: string | undefined;
      if (!file) {
        // Manual edits and live captions don't always refresh the meeting summary.
        const current = await api.getMeeting(meeting.id);
        if (!active.current) return;
        if (!current.audio_file_path || current.audio_file_path !== meeting.audio_file_path) {
          throw new ApiError(409, '当前录音已变更，请刷新后重新确认。');
        }
        expectedUpdatedAt = current.updated_at;
        replace = (current.transcript_count ?? 0) > 0;
      }
      if (file && meeting.audio_file_path) {
        const ok = await confirm({
          title: '替换当前会议录音？',
          message: '每场会议只保留一份录音。替换会移除原录音。' + (replace
            ? '识别成功后还会覆盖原文字稿。' : '原文字稿会保留，时间戳可能与新录音不符。'),
          confirmText: '确认替换录音',
          cancelText: '保留原录音',
          tone: 'warning',
        });
        if (!ok || !active.current) return;
      } else if (replace) {
        const ok = await confirm({
          title: '覆盖原文字稿？',
          message: '识别出有效发言后将替换整份文字稿，包括人工校对内容。取消或识别失败会保留原稿。',
          confirmText: '识别并替换',
          tone: 'warning',
        });
        if (!ok || !active.current) return;
      }
      const res = file
        ? await api.uploadAudio(meeting.id, file, {
            language: meeting.language || 'zh',
            replace_existing: replace,
            expected_audio: meeting.audio_file_path,
            expected_asr_target: expectedTarget,
          })
        : await api.retranscribeAudio(meeting.id, replace, meeting.audio_file_path, expectedTarget, expectedUpdatedAt);
      if (!active.current) return;
      keepRecording = false;
      setPendingAudio(null);
      setOutcome(res);
      if (file) setAudioVersion((v) => v + 1);
      if (res.segments.length) onSegmentsAdded(res.segments, res.replaced_existing);
      notify(res.message, res.status === 'transcribed' ? 'success' : 'info');
      try {
        await onMeetingUpdated();
      } catch {
        if (active.current) notify('录音已保存，会议详情刷新失败，请重新打开会议', 'info');
      }
    } catch (err) {
      if (active.current) {
        if (err instanceof ApiError && err.status === 409) setSettingsAttempt((n) => n + 1);
        notify(`录音处理失败：${(err as Error).message}`, 'error');
      }
    } finally {
      if (active.current) {
        if (keepRecording) setPendingAudio(file);
        updatePhase(keepRecording ? 'pending' : 'idle');
      }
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
    if (!settingsReady) return;
    if (!mediaRecorderSupported) {
      notify('当前运行环境不支持本地麦克风录音，请直接拖拽上传音频文件', 'info');
      return;
    }
    if (phaseRef.current !== 'idle') return;
    updatePhase('permission');
    const requestId = ++permissionRequest.current;
    submitRecording.current = false;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!active.current || requestId !== permissionRequest.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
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
        if (!active.current || recorder !== mediaRecorderRef.current) return;
        mediaRecorderRef.current = null;
        stopMediaTracks();
        const chunks = recordedChunksRef.current;
        recordedChunksRef.current = [];
        if (!chunks.length) {
          updatePhase('idle');
          notify('未捕获到有效音频数据', 'info');
          return;
        }
        updatePhase('encoding');
        const rawBlob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
        const audioFile = await blobToUploadableAudioFile(rawBlob);
        if (!active.current) return;
        if (submitRecording.current) {
          await processAudio(audioFile, true);
        } else {
          setPendingAudio(audioFile);
          updatePhase('pending');
          notify('录音意外中断，可保存已录制的部分或重新上传', 'info');
        }
      };

      recorder.onerror = () => {
        submitRecording.current = false;
        stopMediaTracks();
        // MediaRecorder dispatches the last dataavailable and stop after error.
      };

      recorder.start(500);
      updatePhase('recording');
      setRecordElapsedSec(0);
      recordTimerRef.current = window.setInterval(() => {
        setRecordElapsedSec((s) => s + 1);
      }, 1000);
      notify('麦克风录音已开始，点击停止后保存', 'info');
    } catch (err) {
      if (!active.current || requestId !== permissionRequest.current) return;
      stopMediaTracks();
      updatePhase('idle');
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
      submitRecording.current = true;
      updatePhase('encoding');
      rec.stop();
    }
  };

  const discardPending = async () => {
    if (await confirm({
      title: '丢弃未保存的录音？',
      message: '这段录音还没有写入会议。请先另存需要的音频。',
      confirmText: '丢弃录音',
    })) {
      setPendingAudio(null);
      updatePhase('idle');
    }
  };

  const activeSpeaker = speakerName === '__custom__' ? customSpeaker.trim() || '发言人' : speakerName;
  const activeSpeakerRef = useRef(activeSpeaker);
  const autoTranslateRef = useRef(autoTranslate);
  activeSpeakerRef.current = activeSpeaker;
  autoTranslateRef.current = autoTranslate;

  const handleSendRealtime = async () => {
    const content = liveText.trim();
    if (!content || sendingRef.current) return;
    sendingRef.current = true;
    setSendingLive(true);
    try {
      // Wait for a committed HTTP response. WebSocket broadcasts remain idempotent by row ID.
      const added = await api.pushRealtimeTranscript(meeting.id, {
        speaker_name: activeSpeaker,
        text: content,
        language: meeting.language || 'zh',
        source: listening ? 'web_speech' : 'realtime',
        auto_translate: autoTranslate,
      });
      if (!active.current) return;
      onSegmentsAdded(added, false);
      setLiveText((current) => current === liveText ? '' : current);
      notify(added.some((seg) => seg.translated_text) ? '已保存发言和译文' : '已保存发言', 'success');
    } catch (err) {
      if (active.current) notify(`发送失败：${(err as Error).message}`, 'error');
    } finally {
      sendingRef.current = false;
      setSendingLive(false);
    }
  };

  const stopLiveInterpretation = async () => {
    liveStartGenerationRef.current += 1;
    liveStartingRef.current = false;
    const handle = liveMicStreamRef.current;
    liveMicStreamRef.current = null;
    liveInterpretingRef.current = false;
    setLiveInterpreting(false);
    busyCallback.current?.(phaseRef.current !== 'idle');
    if (handle) {
      await handle.stop();
    }
  };

  const toggleLiveInterpretation = async () => {
    if (liveInterpreting) {
      await stopLiveInterpretation();
      notify('已停止准实时麦克风同传收音', 'info');
      return;
    }
    if (audioOnly) {
      notify('当前未配置语音识别引擎，请前往「后台管理 → 系统设置」配置云端 Whisper API 或本地离线模型', 'info');
      return;
    }
    if (liveStartingRef.current) return;
    liveStartingRef.current = true;
    const generation = ++liveStartGenerationRef.current;
    busyCallback.current?.(true);
    try {
      setLiveChunkCount(0);
      const handle = await startWavChunkStream({
        chunkDurationMs: 4000,
        onChunk: async (wavBlob, offsetSec) => {
          if (!active.current || generation !== liveStartGenerationRef.current) return;
          const res = await api.uploadLiveAudioChunk(meeting.id, wavBlob, {
            speaker_name: activeSpeakerRef.current,
            language: meeting.language || 'zh',
            auto_translate: autoTranslateRef.current,
            offset_sec: offsetSec,
          });
          if (!active.current || generation !== liveStartGenerationRef.current) return;
          if (res.status === 'transcribed' && res.segments.length > 0) {
            setLiveChunkCount((c) => c + res.segments.length);
            onSegmentsAdded(res.segments, false);
            void onMeetingUpdated();
          } else if (res.status === 'audio_only' || res.status === 'unavailable') {
            await stopLiveInterpretation();
            notify(res.message || '当前未配置可用 ASR 识别引擎，请检查系统设置', 'error');
          }
        },
        onError: (err) => {
          if (active.current && generation === liveStartGenerationRef.current) {
            notify(`分片识别失败：${err.message}`, 'error');
          }
        },
      });
      if (!active.current || generation !== liveStartGenerationRef.current) {
        try {
          await handle.stop();
        } catch {
          // ignore cleanup failure for a discarded stream
        }
        return;
      }
      liveStartingRef.current = false;
      liveMicStreamRef.current = handle;
      liveInterpretingRef.current = true;
      setLiveInterpreting(true);
      busyCallback.current?.(true);
      notify('已开启准实时同传收音，系统将每 4 秒分片识别并自动上屏', 'success');
    } catch (err) {
      if (generation === liveStartGenerationRef.current) {
        liveStartingRef.current = false;
        busyCallback.current?.(phaseRef.current !== 'idle' || liveInterpretingRef.current);
        notify(`无法开启麦克风同传收音：${(err as Error).message}`, 'error');
      }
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
      const SPEECH_LANG_MAP: Record<string, string> = {
        zh: 'zh-CN',
        en: 'en-US',
        ja: 'ja-JP',
        ko: 'ko-KR',
        fr: 'fr-FR',
        de: 'de-DE',
      };
      const baseLang = (meeting.language || 'zh').toLowerCase().split(/[-_]/)[0];
      rec.lang = SPEECH_LANG_MAP[baseLang] || 'zh-CN';
      rec.continuous = true;
      rec.interimResults = true;

      let firstUncommitted = 0;
      setInterimText('');
      rec.onresult = (event) => {
        if (!active.current || recognitionRef.current !== rec) return;
        let finalTranscript = '';
        let interim = '';
        // Results before this point are already part of the user's editable text.
        for (let i = firstUncommitted; i < event.results.length; i++) {
          const item = event.results[i];
          if (item.isFinal) {
            finalTranscript += item[0].transcript;
            firstUncommitted = i + 1;
          } else interim += item[0].transcript;
        }
        setInterimText(interim);
        if (finalTranscript.trim()) {
          setLiveText((prev) => (prev ? `${prev} ${finalTranscript.trim()}` : finalTranscript.trim()));
        }
      };

      rec.onerror = (e) => {
        if (recognitionRef.current !== rec) return;
        recognitionRef.current = null;
        setInterimText('');
        setListening(false);
        const hint =
          e.error === 'network' || e.error === 'service-not-allowed'
            ? '离线桌面环境不支持在线语音听写，请改用左侧「本地录音」'
            : `语音听写中断：${e.error}`;
        notify(hint, 'info');
      };

      rec.onend = () => {
        if (recognitionRef.current !== rec) return;
        recognitionRef.current = null;
        setInterimText('');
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
    <div className="space-y-2.5">
      {/* Compact Focus Mode Bar for Simplified Operation */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-1">
        <div className="inline-flex items-center gap-1 rounded-xl bg-slate-100/90 p-1 text-[11px] font-medium">
          {[
            { id: 'all' as const, label: '完整工作区' },
            { id: 'audio' as const, label: '专注录音 / 上传' },
            { id: 'live' as const, label: '专注实时同传 / 输入' },
          ].map((m) => (
            <button
              key={m.id}
              type="button"
              onClick={() => setViewMode(m.id)}
              className={`px-2.5 py-1 rounded-lg transition-colors ${
                viewMode === m.id
                  ? 'bg-white text-indigo-700 shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              {m.label}
            </button>
          ))}
        </div>
        <span className="text-[11px] text-slate-400">
          提示：可切换专注视图隐藏无关区域，简化现场操作
        </span>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
      {/* Audio File Upload, Local Mic Recording & Playback */}
      {viewMode !== 'live' && (
      <div className={`${viewMode === 'audio' ? 'lg:col-span-12' : 'lg:col-span-5'} bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-col justify-between gap-3`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <div className="w-7 h-7 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center">
              <FileAudio className="w-4 h-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-slate-900">本地录音与音频转写</h3>
              <p className={`text-[11px] break-all ${isCloud ? 'text-amber-700' : 'text-slate-500'}`}>{modeLabel}</p>
              {settingsFailed && (
                <button type="button" onClick={() => setSettingsAttempt((n) => n + 1)}
                  className="text-xs text-indigo-700 underline">重新加载语音设置</button>
              )}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <label className="flex items-center gap-1 text-[11px] text-slate-600 cursor-pointer select-none"
              title="仅适用于上传新录音。重新识别当前录音时，如已有文字稿，会单独询问是否替换。">
              <input
                type="checkbox"
                checked={replaceExisting}
                disabled={!canSelectFile || audioOnly}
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
            onClick={() => {
              if (phase === 'permission') {
                ++permissionRequest.current;
                updatePhase('idle');
              } else if (recording) stopLocalRecording();
              else void startLocalRecording();
            }}
            disabled={uploading || phase === 'pending' || (phase === 'idle' && (!settingsReady || !mediaRecorderSupported))}
            title={
              mediaRecorderSupported
                ? recording
                  ? '停止录音并保存'
                  : '使用本机麦克风录音'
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
                  <Square className="w-3 h-3 fill-current" /> 停止并保存
                </span>
              </>
            ) : (
              <>
                <Mic className="w-5 h-5 text-indigo-600" />
                <span>{phase === 'permission' ? '取消等待授权' : '本地录音'}</span>
                <span className="text-[10px] text-indigo-500 font-normal">麦克风录制</span>
              </>
            )}
          </button>

          <div
            onDragOver={(e) => {
              e.preventDefault();
              if (phase === 'idle') setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              const file = e.dataTransfer.files?.[0];
              if (file && canSelectFile) void processAudio(file);
            }}
            role="button"
            tabIndex={canSelectFile ? 0 : -1}
            aria-disabled={!canSelectFile}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                if (canSelectFile) fileInputRef.current?.click();
              }
            }}
            onClick={() => canSelectFile && fileInputRef.current?.click()}
            className={`flex-1 border-2 border-dashed rounded-xl px-3.5 py-3 text-center cursor-pointer transition-all flex items-center justify-center ${
              dragging
                ? 'border-indigo-500 bg-indigo-50/70'
                : 'border-slate-200 hover:border-indigo-300 hover:bg-slate-50/80'
            }`}
          >
            <input
              ref={fileInputRef}
              type="file"
              disabled={!canSelectFile}
              accept="audio/*,.wav,.mp3,.m4a,.ogg,.webm,.flac"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) void processAudio(file);
                e.target.value = '';
              }}
            />
            {uploading ? (
              <div className="flex items-center justify-center gap-2 text-indigo-600 py-1">
                <Loader2 className="w-4 h-4 animate-spin" />
                <span className="text-xs font-medium">{phase === 'encoding' ? '正在整理录音…' : '正在处理音频，长录音需要更多时间…'}</span>
              </div>
            ) : (
              <div className="flex flex-col items-center gap-0.5">
                <UploadCloud className="w-4 h-4 text-indigo-500" />
                <div className="text-xs font-medium text-slate-700">
                  拖拽音频到此处，或 <span className="text-indigo-600 underline">选择文件</span>
                </div>
                <div className="text-[10px] text-slate-500">WAV / MP3 / M4A / WebM / OGG / FLAC</div>
              </div>
            )}
          </div>
        </div>

        {pendingAudio && phase === 'pending' && (
          <div role="alert" className="rounded-xl bg-amber-50 p-3 text-xs text-amber-900 space-y-2">
            <p>新录音尚未写入会议。可先另存原音，或重试上传。</p>
            <div className="flex flex-wrap gap-4 font-medium">
              <a href={pendingUrl} download={pendingAudio.name} className="underline">另存录音</a>
              <button type="button" disabled={!settingsReady} onClick={() => void processAudio(pendingAudio, true)}>重试上传</button>
              <button type="button" onClick={() => void discardPending()} className="text-rose-700">丢弃</button>
            </div>
          </div>
        )}

        {outcome && outcome.status !== 'transcribed' && (
          <div role="status" className="rounded-xl bg-amber-50 p-3 text-xs leading-relaxed text-amber-900">
            {outcome.message}
            {outcome.energy_segment_count > 0 && ` 检测到 ${outcome.energy_segment_count} 个有声时段。`}
            {' '}原文字稿未改动。
          </div>
        )}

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
            <div className="mt-2 flex flex-wrap gap-3 text-xs font-medium text-indigo-700">
              <button type="button" onClick={() => void processAudio(null)}
                disabled={!canSelectFile || audioOnly}
                title={audioOnly ? '请先在系统设置配置识别引擎' : '已有文字稿时会先询问是否替换，不会重复追加'}
                className="hover:underline disabled:opacity-50">
                重新识别当前录音
              </button>
              <button type="button" className="hover:underline" onClick={async () => {
                const ext = meeting.audio_file_path?.split('.').pop() || 'wav';
                const saved = await downloadFromUrl(api.getAudioUrl(meeting.id), `meeting_${meeting.id}.${ext}`);
                if (!saved.ok && !saved.cancelled) notify(saved.error || '录音另存失败', 'error');
              }}>另存当前录音</button>
            </div>
          </div>
        )}
      </div>
      )}

      {/* Realtime Input, Batch Import & Live Streaming */}
      {viewMode !== 'audio' && (
      <div className={`${viewMode === 'live' ? 'lg:col-span-12' : 'lg:col-span-7'} bg-white rounded-2xl border border-slate-200/80 p-4 shadow-soft flex flex-col justify-between gap-3`}>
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
              type="button"
              onClick={() => void toggleLiveInterpretation()}
              disabled={!settingsReady || !mediaRecorderSupported}
              title={audioOnly ? '请先在系统设置配置云端或本地语音识别模型' : '每 4 秒采集麦克风分片自动识别并同步翻译'}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors disabled:opacity-50 ${
                liveInterpreting
                  ? 'bg-rose-50 text-rose-700 border-rose-300 hover:bg-rose-100 animate-pulse'
                  : 'bg-indigo-50 text-indigo-700 hover:bg-indigo-100 border-indigo-200/80'
              }`}
            >
              {liveInterpreting ? (
                <>
                  <Square className="w-3 h-3 fill-current" />
                  停止同传收音{liveChunkCount > 0 ? ` (${liveChunkCount})` : ''}
                </>
              ) : (
                <>
                  <Mic className="w-3.5 h-3.5" />
                  准实时同传收音
                </>
              )}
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
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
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
              保存发言
            </button>
          </div>
        </div>

        {interimText && <p className="text-xs text-slate-500 break-words" role="status">听写预览 · {interimText}</p>}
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
      )}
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

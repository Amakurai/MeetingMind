/**
 * Browser & WebView2 16kHz 16-bit mono PCM WAV recorder utilities.
 * Produces self-contained RIFF/WAV files per chunk so both Cloud Whisper API
 * and local faster-whisper can decode incremental live microphone audio cleanly.
 */

export interface WavChunkStreamHandle {
  stop: () => Promise<void>;
}

export interface SingleShotRecorderHandle {
  stop: () => Promise<Blob | null>;
  cancel: () => void;
}

const TARGET_SAMPLE_RATE = 16000;

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

export function downsampleTo16k(samples: Float32Array, inputRate: number): Float32Array {
  if (inputRate === TARGET_SAMPLE_RATE || inputRate <= 0) {
    return samples;
  }
  const ratio = inputRate / TARGET_SAMPLE_RATE;
  const outLength = Math.max(1, Math.round(samples.length / ratio));
  const out = new Float32Array(outLength);
  let outOffset = 0;
  let inOffset = 0;
  while (outOffset < outLength) {
    const nextIn = Math.min(samples.length, Math.round((outOffset + 1) * ratio));
    let sum = 0;
    let count = 0;
    for (let i = inOffset; i < nextIn; i += 1) {
      sum += samples[i];
      count += 1;
    }
    out[outOffset] = count > 0 ? sum / count : 0;
    outOffset += 1;
    inOffset = nextIn;
  }
  return out;
}

export function encodePcm16Wav(samples: Float32Array, sampleRate = TARGET_SAMPLE_RATE): Blob {
  const numSamples = samples.length;
  const buffer = new ArrayBuffer(44 + numSamples * 2);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + numSamples * 2, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM chunk size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeAscii(view, 36, 'data');
  view.setUint32(40, numSamples * 2, true);

  let offset = 44;
  for (let i = 0; i < numSamples; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

function concatFloat32(chunks: Float32Array[]): Float32Array {
  const total = chunks.reduce((acc, c) => acc + c.length, 0);
  const out = new Float32Array(total);
  let pos = 0;
  for (const c of chunks) {
    out.set(c, pos);
    pos += c.length;
  }
  return out;
}

function computeRms(samples: Float32Array): number {
  if (!samples.length) return 0;
  let sumSq = 0;
  for (let i = 0; i < samples.length; i += 1) {
    sumSq += samples[i] * samples[i];
  }
  return Math.sqrt(sumSq / samples.length);
}

function getAudioContextCtor(): (new () => AudioContext) | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as Record<string, unknown>;
  return (w.AudioContext || w.webkitAudioContext || null) as (new () => AudioContext) | null;
}

export async function startWavChunkStream(options: {
  chunkDurationMs?: number;
  silenceRmsThreshold?: number;
  onChunk: (wavBlob: Blob, offsetSec: number) => Promise<void> | void;
  onError?: (err: Error) => void;
}): Promise<WavChunkStreamHandle> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
    throw new Error('当前环境不支持麦克风录音权限');
  }
  const chunkMs = Math.max(1500, options.chunkDurationMs ?? 4000);
  const rmsThreshold = options.silenceRmsThreshold ?? 0.008;
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const AudioCtx = getAudioContextCtor();

  if (AudioCtx) {
    const ctx = new AudioCtx();
    if (ctx.state === 'suspended') {
      await ctx.resume().catch(() => {});
    }
    const source = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;
    let pcmChunks: Float32Array[] = [];
    let speechHeard = false;
    let chunkSamples = 0;
    let trailingSilenceSec = 0;
    let stopped = false;
    let totalElapsedSec = 0;
    let flushing = Promise.resolve();
    const sampleRate = ctx.sampleRate || 48000;
    const minPauseFlushSec = 1.2;
    const pauseGapSec = 0.65;
    const maxChunkSec = Math.max(2.0, chunkMs / 1000);

    const flushSlice = (forceFinal: boolean) => {
      const batch = pcmChunks;
      pcmChunks = [];
      chunkSamples = 0;
      trailingSilenceSec = 0;
      speechHeard = false;
      if (!batch.length) return;
      const raw = concatFloat32(batch);
      const sliceDuration = raw.length / sampleRate;
      const offsetAtStart = totalElapsedSec;
      totalElapsedSec += sliceDuration;
      if (!forceFinal && sliceDuration < 0.4) return;
      if (computeRms(raw) < rmsThreshold) return;
      const pcm16k = downsampleTo16k(raw, sampleRate);
      const wavBlob = encodePcm16Wav(pcm16k, TARGET_SAMPLE_RATE);
      flushing = flushing
        .then(() => options.onChunk(wavBlob, Number(offsetAtStart.toFixed(2))))
        .catch((err) => {
          options.onError?.(err instanceof Error ? err : new Error(String(err)));
        });
    };

    processor.onaudioprocess = (e: AudioProcessingEvent) => {
      if (stopped) return;
      const frame = new Float32Array(e.inputBuffer.getChannelData(0));
      const frameSec = frame.length / sampleRate;
      const frameRms = computeRms(frame);
      if (frameRms >= rmsThreshold) {
        speechHeard = true;
        trailingSilenceSec = 0;
      } else if (speechHeard) {
        trailingSilenceSec += frameSec;
      }
      pcmChunks.push(frame);
      chunkSamples += frame.length;
      const bufferedSec = chunkSamples / sampleRate;
      if (
        (speechHeard && bufferedSec >= minPauseFlushSec && trailingSilenceSec >= pauseGapSec) ||
        bufferedSec >= maxChunkSec
      ) {
        flushSlice(false);
      }
    };

    source.connect(processor);
    processor.connect(muteGain);
    muteGain.connect(ctx.destination);

    const timer = window.setInterval(() => {
      if (!stopped && chunkSamples > 0) {
        const bufferedSec = chunkSamples / sampleRate;
        if (bufferedSec >= maxChunkSec) {
          flushSlice(false);
        }
      }
    }, Math.min(1000, chunkMs));

    return {
      stop: async () => {
        if (stopped) return;
        stopped = true;
        window.clearInterval(timer);
        flushSlice(true);
        try {
          processor.disconnect();
          muteGain.disconnect();
          source.disconnect();
        } catch {
          // ignore disconnect errors
        }
        stream.getTracks().forEach((t) => t.stop());
        try {
          await ctx.close();
        } catch {
          // ignore close errors
        }
        await flushing;
      },
    };
  }

  // Fallback when AudioContext is unavailable: periodic single-slice MediaRecorder
  let stopped = false;
  let elapsed = 0;
  let recorder: MediaRecorder | null = null;
  let flushing = Promise.resolve();
  const mime =
    typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : 'audio/webm';

  const startSlice = () => {
    if (stopped) return;
    const chunks: Blob[] = [];
    const offsetAtStart = elapsed;
    const rec = new MediaRecorder(stream, { mimeType: mime });
    recorder = rec;
    rec.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };
    rec.onstop = () => {
      elapsed += chunkMs / 1000;
      if (chunks.length > 0) {
        const blob = new Blob(chunks, { type: rec.mimeType || mime });
        flushing = flushing
          .then(() => options.onChunk(blob, Number(offsetAtStart.toFixed(2))))
          .catch((err) => options.onError?.(err instanceof Error ? err : new Error(String(err))));
      }
      if (!stopped) startSlice();
    };
    rec.start();
  };

  startSlice();
  const timer = window.setInterval(() => {
    if (!stopped && recorder && recorder.state === 'recording') {
      recorder.stop();
    }
  }, chunkMs);

  return {
    stop: async () => {
      if (stopped) return;
      stopped = true;
      window.clearInterval(timer);
      if (recorder && recorder.state === 'recording') {
        recorder.stop();
      }
      stream.getTracks().forEach((t) => t.stop());
      await flushing;
    },
  };
}

export async function createSingleShotVoiceRecorder(): Promise<SingleShotRecorderHandle> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
    throw new Error('当前环境不支持麦克风录音权限');
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const AudioCtx = getAudioContextCtor();

  if (AudioCtx) {
    const ctx = new AudioCtx();
    if (ctx.state === 'suspended') {
      await ctx.resume().catch(() => {});
    }
    const source = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;
    const pcmChunks: Float32Array[] = [];
    let closed = false;

    processor.onaudioprocess = (e: AudioProcessingEvent) => {
      if (closed) return;
      pcmChunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
    };
    source.connect(processor);
    processor.connect(muteGain);
    muteGain.connect(ctx.destination);

    const teardown = async () => {
      if (closed) return;
      closed = true;
      try {
        processor.disconnect();
        muteGain.disconnect();
        source.disconnect();
      } catch {
        // ignore
      }
      stream.getTracks().forEach((t) => t.stop());
      try {
        await ctx.close();
      } catch {
        // ignore
      }
    };

    return {
      stop: async () => {
        await teardown();
        if (!pcmChunks.length) return null;
        const raw = concatFloat32(pcmChunks);
        if (raw.length < 400) return null;
        const pcm16k = downsampleTo16k(raw, ctx.sampleRate || 48000);
        return encodePcm16Wav(pcm16k, TARGET_SAMPLE_RATE);
      },
      cancel: () => {
        void teardown();
      },
    };
  }

  // Fallback using MediaRecorder
  const chunks: Blob[] = [];
  const mime =
    typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : 'audio/webm';
  const rec = new MediaRecorder(stream, { mimeType: mime });
  rec.ondataavailable = (ev) => {
    if (ev.data && ev.data.size > 0) chunks.push(ev.data);
  };
  rec.start();

  return {
    stop: async () =>
      new Promise<Blob | null>((resolve) => {
        rec.onstop = () => {
          stream.getTracks().forEach((t) => t.stop());
          if (!chunks.length) {
            resolve(null);
            return;
          }
          resolve(new Blob(chunks, { type: rec.mimeType || mime }));
        };
        if (rec.state === 'recording') rec.stop();
        else {
          stream.getTracks().forEach((t) => t.stop());
          resolve(null);
        }
      }),
    cancel: () => {
      try {
        if (rec.state === 'recording') rec.stop();
      } catch {
        // ignore
      }
      stream.getTracks().forEach((t) => t.stop());
    },
  };
}

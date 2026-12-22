"""Audio metadata inspection, pure-Python WAV energy VAD, and sample WAV generation."""

from __future__ import annotations

import io
import logging
import math
import struct
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger("meetingmind.audio_io")

ALLOWED_AUDIO_EXTENSIONS: set[str] = {
    ".wav", ".mp3", ".m4a", ".ogg", ".webm", ".flac", ".aac", ".opus",
}

AUDIO_MEDIA_TYPES: dict[str, str] = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
    ".ogg": "audio/ogg", ".webm": "audio/webm", ".flac": "audio/flac",
    ".aac": "audio/aac", ".opus": "audio/opus",
}

CONTENT_TYPE_TO_EXT: dict[str, str] = {
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav",
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a", "audio/ogg": ".ogg", "audio/webm": ".webm",
    "video/webm": ".webm", "audio/flac": ".flac", "audio/x-flac": ".flac",
    "audio/aac": ".aac", "audio/opus": ".opus",
}


# ---------------------------------------------------------------------------
# Audio Metadata, Pure-Python WAV Energy VAD & Sample Audio Generator
# ---------------------------------------------------------------------------
@dataclass
class AudioMetadata:
    """Parsed audio properties and optional energy-segmented speech intervals."""

    format: str
    file_size: int
    duration_sec: float
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    sample_width: Optional[int] = None
    energy_segments: list[tuple[float, float]] = field(default_factory=list)


def normalize_audio_extension(filename: Optional[str], content_type: Optional[str] = None) -> str:
    """Resolve and validate the audio extension (returns lowercase extension with leading dot)."""
    ext = Path(filename or "").suffix.lower()
    if ext in ALLOWED_AUDIO_EXTENSIONS:
        return ext
    if content_type:
        ct = content_type.split(";")[0].strip().lower()
        mapped = CONTENT_TYPE_TO_EXT.get(ct)
        if mapped:
            return mapped
    if not ext:
        return ".wav"
    return ext


def _pcm_window_rms(raw_bytes: bytes, sample_width: int, channels: int) -> float:
    """Compute normalized RMS amplitude [0.0, 1.0] for a PCM audio window without `audioop`."""
    frame_size = sample_width * channels
    if frame_size <= 0 or len(raw_bytes) < frame_size:
        return 0.0

    total_frames = len(raw_bytes) // frame_size
    if total_frames == 0:
        return 0.0

    stride = max(1, total_frames // 200)
    sum_sq = 0.0
    count = 0

    if sample_width == 2:
        norm = 32768.0
        for frame_idx in range(0, total_frames, stride):
            offset = frame_idx * frame_size
            sample = struct.unpack_from("<h", raw_bytes, offset)[0]
            val = sample / norm
            sum_sq += val * val
            count += 1
    elif sample_width == 1:
        norm = 128.0
        for frame_idx in range(0, total_frames, stride):
            offset = frame_idx * frame_size
            val = (raw_bytes[offset] - 128) / norm
            sum_sq += val * val
            count += 1
    elif sample_width == 3:
        norm = 8388608.0
        for frame_idx in range(0, total_frames, stride):
            offset = frame_idx * frame_size
            sample = int.from_bytes(raw_bytes[offset : offset + 3], "little", signed=True)
            val = sample / norm
            sum_sq += val * val
            count += 1
    elif sample_width == 4:
        norm = 2147483648.0
        for frame_idx in range(0, total_frames, stride):
            offset = frame_idx * frame_size
            sample = struct.unpack_from("<i", raw_bytes, offset)[0]
            val = sample / norm
            sum_sq += val * val
            count += 1
    else:
        return 0.0

    return math.sqrt(sum_sq / count) if count else 0.0


def _segment_wav_energy(
    wf: wave.Wave_read,
    duration_sec: float,
    window_sec: float = 0.05,
    min_silence_gap: float = 0.12,
    min_speech_sec: float = 0.15,
    max_segment_sec: float = 24.0,
) -> list[tuple[float, float]]:
    """Perform pure-Python RMS energy voice activity segmentation on a WAV stream."""
    framerate = wf.getframerate()
    channels = wf.getnchannels()
    sampwidth = wf.getsampwidth()
    n_frames = wf.getnframes()

    if framerate <= 0 or n_frames <= 0 or sampwidth not in {1, 2, 3, 4}:
        return []

    window_frames = max(1, int(round(framerate * window_sec)))
    energies: list[tuple[float, float, float]] = []

    wf.rewind()
    frame_pos = 0
    while frame_pos < n_frames:
        chunk_frames = min(window_frames, n_frames - frame_pos)
        raw = wf.readframes(chunk_frames)
        if not raw:
            break
        rms = _pcm_window_rms(raw, sampwidth, channels)
        t_start = frame_pos / framerate
        t_end = min(duration_sec, (frame_pos + chunk_frames) / framerate)
        energies.append((t_start, t_end, rms))
        frame_pos += chunk_frames

    if not energies:
        return []

    max_rms = max(item[2] for item in energies)
    if max_rms < 0.004:
        return []

    threshold = max(0.008, max_rms * 0.18)

    raw_spans: list[list[float]] = []
    for t_start, t_end, rms in energies:
        if rms >= threshold:
            if raw_spans and (t_start - raw_spans[-1][1]) <= min_silence_gap:
                raw_spans[-1][1] = t_end
            else:
                raw_spans.append([t_start, t_end])

    filtered = [
        (round(s, 2), round(e, 2))
        for s, e in raw_spans
        if (e - s) >= min_speech_sec
    ]
    if not filtered and raw_spans:
        filtered = [(round(s, 2), round(e, 2)) for s, e in raw_spans if e > s]

    result: list[tuple[float, float]] = []
    for s, e in filtered:
        span = e - s
        if span <= max_segment_sec:
            result.append((round(s, 2), round(e, 2)))
        else:
            parts = max(2, int(math.ceil(span / 16.0)))
            step = span / parts
            for idx in range(parts):
                ps = round(s + idx * step, 2)
                pe = round(min(e, s + (idx + 1) * step), 2)
                if pe > ps:
                    result.append((ps, pe))
    return result


def generate_sample_wav_bytes(
    duration_sec: float = 6.0,
    sample_rate: int = 16000,
) -> bytes:
    """Generate a valid, pleasant ~6s PCM-16 mono WAV with 3 clearly separated chord pulses for VAD demo."""
    total_frames = int(round(duration_sec * sample_rate))
    # 3 voiced chord regions separated by 0.5s clean silence gaps -> reliably produces 3 energy VAD segments
    pulses: tuple[tuple[float, float, tuple[float, float, float]], ...] = (
        (0.25, 1.85, (261.63, 329.63, 392.00)),  # C major triad
        (2.35, 3.95, (293.66, 349.23, 440.00)),  # D minor / warm chord
        (4.45, 5.80, (329.63, 392.00, 523.25)),  # C5 / G triad
    )
    ramp_sec = 0.06

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        samples = bytearray(total_frames * 2)
        for i in range(total_frames):
            t = i / sample_rate
            amp = 0.0
            for start_s, end_s, freqs in pulses:
                if start_s <= t <= end_s:
                    # Smooth fade-in and fade-out envelope to avoid clicks
                    env = 1.0
                    if t - start_s < ramp_sec:
                        env = (t - start_s) / ramp_sec
                    elif end_s - t < ramp_sec:
                        env = (end_s - t) / ramp_sec
                    wave_sum = (
                        0.50 * math.sin(2.0 * math.pi * freqs[0] * t)
                        + 0.30 * math.sin(2.0 * math.pi * freqs[1] * t)
                        + 0.20 * math.sin(2.0 * math.pi * freqs[2] * t)
                    )
                    amp = 12500.0 * env * wave_sum
                    break
            val = max(-32767, min(32767, int(round(amp))))
            struct.pack_into("<h", samples, i * 2, val)

        wf.writeframes(bytes(samples))
    return buf.getvalue()


def _parse_flac_metadata(data: bytes) -> Optional[tuple[float, int, int]]:
    """Parse FLAC STREAMINFO header for exact duration, sample rate, and channel count."""
    if len(data) < 42 or data[:4] != b"fLaC":
        return None
    block_type = data[4] & 0x7F
    block_len = int.from_bytes(data[5:8], "big")
    if block_type != 0 or block_len < 34 or len(data) < 8 + 34:
        return None
    streaminfo = data[8 : 8 + 34]
    packed = int.from_bytes(streaminfo[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    channels = ((packed >> 41) & 0x7) + 1
    total_samples = packed & 0xFFFFFFFFF
    if sample_rate > 0 and total_samples > 0:
        return round(total_samples / sample_rate, 3), sample_rate, channels
    return None


def _estimate_mp3_metadata(data: bytes) -> tuple[float, Optional[int]]:
    """Safely inspect MP3 header for bitrate/sample rate, falling back to 128kbps estimation."""
    offset = 0
    if len(data) >= 10 and data[:3] == b"ID3":
        tag_size = (
            ((data[6] & 0x7F) << 21)
            | ((data[7] & 0x7F) << 14)
            | ((data[8] & 0x7F) << 7)
            | (data[9] & 0x7F)
        )
        offset = min(len(data), 10 + tag_size)

    bitrates_mpeg1_l3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
    samplerates_mpeg1 = [44100, 48000, 32000, 0]

    scan_limit = min(len(data) - 4, offset + 4096)
    for i in range(offset, max(offset, scan_limit)):
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            version_bits = (data[i + 1] >> 3) & 0x03
            layer_bits = (data[i + 1] >> 1) & 0x03
            bitrate_idx = (data[i + 2] >> 4) & 0x0F
            sr_idx = (data[i + 2] >> 2) & 0x03
            if version_bits == 3 and layer_bits == 1:
                kbps = bitrates_mpeg1_l3[bitrate_idx]
                sr = samplerates_mpeg1[sr_idx]
                if kbps > 0 and sr > 0:
                    audio_bytes = max(1, len(data) - i)
                    duration = (audio_bytes * 8.0) / (kbps * 1000.0)
                    return round(max(1.0, min(14400.0, duration)), 2), sr
            break

    audio_bytes = max(1, len(data) - offset)
    est_duration = max(2.0, min(14400.0, audio_bytes / 16000.0))
    return round(est_duration, 2), None


def inspect_audio_file(audio_path: Path, ext: str) -> AudioMetadata:
    """Safely parse audio duration/metadata directly from disk without loading huge files into RAM."""
    ext_clean = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    file_size = audio_path.stat().st_size if audio_path.is_file() else 0

    header = b""
    try:
        with audio_path.open("rb") as fh:
            header = fh.read(16384)
    except OSError:
        header = b""

    if ext_clean == ".wav" or (len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WAVE"):
        try:
            with wave.open(str(audio_path), "rb") as wf:
                framerate = wf.getframerate()
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                n_frames = wf.getnframes()
                duration = round(n_frames / framerate, 3) if framerate > 0 else 0.0
                energy_segments = _segment_wav_energy(wf, duration)
                return AudioMetadata(
                    format="wav",
                    file_size=file_size,
                    duration_sec=max(0.1, duration) if n_frames > 0 else 0.0,
                    sample_rate=framerate,
                    channels=channels,
                    sample_width=sampwidth,
                    energy_segments=energy_segments,
                )
        except Exception as exc:
            logger.warning("WAV file header parse failed, using byte-size fallback: %s", exc)

    if ext_clean == ".flac" or header[:4] == b"fLaC":
        parsed = _parse_flac_metadata(header)
        if parsed is not None:
            dur, sr, ch = parsed
            return AudioMetadata(
                format="flac",
                file_size=file_size,
                duration_sec=max(0.5, dur),
                sample_rate=sr,
                channels=ch,
            )

    if ext_clean == ".mp3":
        # Estimate using real file_size while parsing header bitrate/sample rate from initial chunk
        offset = 0
        if len(header) >= 10 and header[:3] == b"ID3":
            tag_size = (
                ((header[6] & 0x7F) << 21)
                | ((header[7] & 0x7F) << 14)
                | ((header[8] & 0x7F) << 7)
                | (header[9] & 0x7F)
            )
            offset = min(file_size, 10 + tag_size)
        dur, sr = _estimate_mp3_metadata(header)
        if sr is not None and len(header) < file_size:
            # Re-scale duration proportionally to actual file size when file exceeds header probe
            probe_audio = max(1, len(header) - min(len(header), offset))
            real_audio = max(1, file_size - offset)
            dur = round(max(1.0, min(14400.0, dur * (real_audio / probe_audio))), 2)
        elif len(header) < file_size:
            real_audio = max(1, file_size - offset)
            dur = round(max(2.0, min(14400.0, real_audio / 16000.0)), 2)
        return AudioMetadata(
            format="mp3",
            file_size=file_size,
            duration_sec=dur,
            sample_rate=sr,
        )

    bytes_per_sec = 16000.0 if ext_clean in {".m4a", ".aac", ".ogg", ".opus"} else 20000.0
    est_dur = round(max(2.0, min(14400.0, file_size / bytes_per_sec)), 2)
    return AudioMetadata(
        format=ext_clean.lstrip(".") or "audio",
        file_size=file_size,
        duration_sec=est_dur,
    )


def inspect_audio_bytes(data: bytes, ext: str) -> AudioMetadata:
    """Safely parse audio duration/metadata from bytes without requiring ffmpeg."""
    ext_clean = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
    file_size = len(data)

    if ext_clean == ".wav" or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"):
        try:
            with wave.open(io.BytesIO(data), "rb") as wf:
                framerate = wf.getframerate()
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                n_frames = wf.getnframes()
                duration = round(n_frames / framerate, 3) if framerate > 0 else 0.0
                energy_segments = _segment_wav_energy(wf, duration)
                return AudioMetadata(
                    format="wav",
                    file_size=file_size,
                    duration_sec=max(0.1, duration) if n_frames > 0 else 0.0,
                    sample_rate=framerate,
                    channels=channels,
                    sample_width=sampwidth,
                    energy_segments=energy_segments,
                )
        except Exception as exc:
            logger.warning("WAV header parse failed, using byte-size fallback: %s", exc)

    if ext_clean == ".flac" or data[:4] == b"fLaC":
        parsed = _parse_flac_metadata(data)
        if parsed is not None:
            dur, sr, ch = parsed
            return AudioMetadata(
                format="flac",
                file_size=file_size,
                duration_sec=max(0.5, dur),
                sample_rate=sr,
                channels=ch,
            )

    if ext_clean == ".mp3":
        dur, sr = _estimate_mp3_metadata(data)
        return AudioMetadata(
            format="mp3",
            file_size=file_size,
            duration_sec=dur,
            sample_rate=sr,
        )

    bytes_per_sec = 16000.0 if ext_clean in {".m4a", ".aac", ".ogg", ".opus"} else 20000.0
    est_dur = round(max(2.0, min(14400.0, file_size / bytes_per_sec)), 2)
    return AudioMetadata(
        format=ext_clean.lstrip(".") or "audio",
        file_size=file_size,
        duration_sec=est_dur,
    )



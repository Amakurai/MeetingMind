"""Audio asset helpers for copying bundled sample WAVs or generating PCM-16 fallback clips."""

from __future__ import annotations

import array
import math
import shutil
import wave
from pathlib import Path

import app.core.config as app_config


def _read_wav_duration(path: Path, fallback: float) -> float:
    try:
        with wave.open(str(path), "rb") as wf:
            rate = wf.getframerate()
            if rate > 0:
                return round(wf.getnframes() / rate, 2)
    except Exception:
        pass
    return round(fallback, 2)


def ensure_sample_wav(
    target_path: Path,
    chords: list[tuple[float, float, tuple[float, ...]]],
    duration_sec: float = 10.0,
    sample_rate: int = 16000,
) -> tuple[str, float]:
    """Copy a pre-bundled sample WAV when available, otherwise synthesize a short PCM-16 fallback."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and target_path.stat().st_size > 1000:
        return target_path.resolve().as_posix(), _read_wav_duration(target_path, duration_sec)

    bundled_src = app_config.get_bundled_demo_wavs_dir() / target_path.name
    try:
        if (
            bundled_src.is_file()
            and bundled_src.stat().st_size > 1000
            and bundled_src.resolve() != target_path.resolve()
        ):
            shutil.copy2(bundled_src, target_path)
            return target_path.resolve().as_posix(), _read_wav_duration(target_path, duration_sec)
    except OSError:
        pass

    total_frames = int(round(duration_sec * sample_rate))
    samples = array.array("h", [0]) * total_frames
    two_pi = 2.0 * math.pi

    for start_s, end_s, freqs in chords:
        start_idx = max(0, int(round(start_s * sample_rate)))
        end_idx = min(total_frames, int(round(end_s * sample_rate)))
        seg_len = end_idx - start_idx
        if seg_len <= 0 or not freqs:
            continue
        fade_frames = max(1, min(int(0.08 * sample_rate), seg_len // 4))
        per_voice_amp = 9500.0 / len(freqs)
        inv_sr = 1.0 / sample_rate
        for offset in range(seg_len):
            idx = start_idx + offset
            t = idx * inv_sr
            if offset < fade_frames:
                env = offset / fade_frames
            elif offset > seg_len - fade_frames:
                env = (seg_len - offset) / fade_frames
            else:
                env = 1.0
            warm_env = env * (0.88 + 0.12 * math.sin(two_pi * 1.5 * t))
            val = sum(math.sin(two_pi * freq * t) for freq in freqs)
            sample_int = int(val * per_voice_amp * warm_env)
            samples[idx] = max(-32768, min(32767, sample_int))

    with wave.open(str(target_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())

    return target_path.resolve().as_posix(), round(total_frames / sample_rate, 2)

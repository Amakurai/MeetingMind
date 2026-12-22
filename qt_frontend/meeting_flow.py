"""Presentation helpers for the native meeting flow, independent of Qt state."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


SAMPLE_TITLE = "双语字幕课堂测试"
SAMPLE_TEXT = """主持人：大家好，今天讨论会议大脑的课堂测试。
主持人：我们决定，先在教室试用双语字幕。
主持人：当前的风险是网络不稳定。
主持人：请王老师在周五前提交测试报告。
主持人：请李老师在周四前准备备用录音。"""


def sample_recording() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "demo_wavs" / "demo_lesson.wav"
    return Path(__file__).resolve().parents[1] / "backend" / "uploads" / "demo_lesson.wav"


def asr_available(settings: dict[str, Any]) -> bool:
    target = str(settings.get("asr_target") or settings.get("asr_mode") or "local")
    if target.startswith("openai_whisper"):
        return bool(settings.get("has_asr_api_key"))
    if target == "faster_whisper" and settings.get("asr_model") not in (None, "", "whisper-1"):
        return True  # An external model can only be verified at recognition time.
    return bool(settings.get("has_offline_model"))


def engine_description(settings: dict[str, Any]) -> str:
    if not asr_available(settings):
        asr = "语音未配置，可用文字"
    elif str(settings.get("asr_target", "")).startswith("openai_whisper"):
        asr = "云端语音已配置"
    else:
        asr = "本地语音识别"
    pairs = settings.get("offline_translation_pairs", [])
    mt = "中英互译" if {"zh-en", "en-zh"} <= set(pairs) else "词表参考"
    if settings.get("has_llm_api_key"):
        return f"{asr}  ·  已配置模型翻译与纪要"
    return f"{asr}  ·  {mt}  ·  本地规则纪要"


def is_reference(text: str | None) -> bool:
    return any(mark in (text or "") for mark in (
        "[词表参考]", "[未翻译", "[未配置此语种翻译", "[请核对原文]", "[Check original]",
    ))


def is_seed_audio(meeting: dict[str, Any]) -> bool:
    # The original examples pair a short synthesized clip with a much longer
    # hand-written transcript. Only a fresh recognition has aligned timestamps.
    path = Path(meeting.get("audio_file_path") or "")
    return path.name.startswith("demo_meeting_") and any(
        seg.get("source") == "audio" for seg in meeting.get("transcripts", [])
    )


def can_seek(meeting: dict[str, Any], segment: dict[str, Any]) -> bool:
    if not meeting.get("audio_file_path") or segment.get("source") != "whisper":
        return False
    stamp = float(segment.get("start_time") or 0)
    duration = float(meeting.get("audio_duration_sec") or 0)
    return stamp >= 0 and (not duration or stamp < duration)


def source_row(segments: list[dict[str, Any]], stamp: float | None) -> int | None:
    """Do not map a missing or ambiguous timestamp to an unrelated sentence."""
    if stamp is None:
        return None
    matches = [i for i, seg in enumerate(segments) if seg.get("start_time") is not None
               and abs(float(seg["start_time"]) - stamp) < 0.001]
    if not matches:
        matches = [i for i, seg in enumerate(segments) if seg.get("start_time") is not None
                   and float(seg["start_time"]) <= stamp < float(seg.get("end_time") or 0)]
    return matches[0] if len(matches) == 1 else None

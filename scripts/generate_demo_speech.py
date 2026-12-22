"""Generate synthetic Mandarin & English 16kHz mono PCM WAV recordings for seeded meetings.

Uses Windows built-in offline SAPI speech synthesis (Microsoft Huihui Desktop for zh-CN,
Microsoft Zira Desktop for en-US) so pre-seeded meetings contain synthesized speech
that can be played back and transcribed by Whisper / cloud ASR instead of electronic tones.
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

SAFT_16KHZ_16BIT_MONO = 18  # SpeechAudioFormatType.SAFT16kHz16BitMono
SSFM_CREATE_FOR_WRITE = 3  # SpeechStreamFileMode.SSFMCreateForWrite

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOADS_DIR = PROJECT_ROOT / "backend" / "uploads"

SCRIPTS: list[dict[str, str]] = [
    {
        "filename": "demo_question.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": "请帮我查询一下这次会议有哪些待办事项，分别由谁负责？",
    },
    {
        "filename": "demo_lesson.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": (
            "大家好，今天讨论会议大脑的课堂测试。我们决定，先在教室试用双语字幕。"
            "当前的风险是网络不稳定。请王老师在周五前提交测试报告。请李老师在周四前准备备用录音。"
        ),
    },
    {
        "filename": "demo_meeting_weekly.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",  # zh-CN LCID hex
        "text": (
            "大家好，今天召开星云智研智能会议系统迭代周会。"
            "目前语音转写、混合知识库检索与结构化纪要生成模块均已完成核心联调，"
            "我们正式决议本周五前完成端到端回归压测，并将私有化离线降级能力作为上线准出必过项。"
            "请研发与测试同学在周四下班前提交验收报告。"
        ),
    },
    {
        "filename": "demo_meeting_classroom.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": (
            "同学们好，本节课我们重点讲解大语言模型注意力机制与显存带宽瓶颈优化。"
            "传统注意力计算受限于显存带宽，通过分块加载与算子融合可以显著降低显存访问开销并保持零精度损失。"
            "请全体同学在本周日前完成实验评测脚本并提交对比分析报告。"
        ),
    },
    {
        "filename": "demo_meeting_medai_en.wav",
        "voice_hint": "zira",
        "lang_hint": "409",  # en-US LCID hex
        "text": (
            "Good morning everyone. Today we are reviewing the multi-center clinical validation "
            "of our medical imaging foundation model for tumor detection and lesion segmentation. "
            "Our benchmark shows high diagnostic sensitivity while keeping false positive rates low. "
            "We formally decided to deploy federated learning inside the hospital intranet for strict patient privacy compliance. "
            "Please finalize the validation report by Friday."
        ),
    },
]


def _pick_voice(voice_obj, voice_hint: str, lang_hint: str):
    tokens = voice_obj.GetVoices()
    fallback = None
    for i in range(tokens.Count):
        token = tokens.Item(i)
        desc = str(token.GetDescription() or "").lower()
        if voice_hint.lower() in desc:
            return token
        try:
            lang_attr = str(token.GetAttribute("Language") or "").lower()
            if lang_hint.lower() in lang_attr and fallback is None:
                fallback = token
        except Exception:
            pass
    return fallback


def synthesize_all(output_dir: Path = UPLOADS_DIR) -> list[tuple[Path, float, int, int]]:
    try:
        import win32com.client  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "pywin32 (win32com.client) is required on Windows to synthesize SAPI speech WAV files."
        ) from exc

    output_dir.mkdir(parents=True, exist_ok=True)
    results: list[tuple[Path, float, int, int]] = []

    for item in SCRIPTS:
        target = (output_dir / item["filename"]).resolve()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        selected = _pick_voice(voice, item["voice_hint"], item["lang_hint"])
        if selected is not None:
            voice.Voice = selected
        voice.Rate = 0
        voice.Volume = 100

        stream = win32com.client.Dispatch("SAPI.SpFileStream")
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = SAFT_16KHZ_16BIT_MONO
        stream.Format = fmt
        stream.Open(str(target), SSFM_CREATE_FOR_WRITE, False)
        try:
            voice.AudioOutputStream = stream
            voice.Speak(item["text"])
        finally:
            stream.Close()

        with wave.open(str(target), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            frames = wf.getnframes()
            dur = round(frames / sr, 2) if sr > 0 else 0.0
        if sr != 16000 or ch != 1 or sw != 2 or dur < 5.0:
            raise RuntimeError(
                f"Unexpected WAV format for {target.name}: sr={sr}, ch={ch}, sw={sw}, dur={dur}s"
            )
        results.append((target, dur, sr, ch))

    return results


def main() -> int:
    generated = synthesize_all()
    for path, dur, sr, ch in generated:
        size_kb = path.stat().st_size / 1024.0
        print(f"Generated {path.name}: {dur:.2f}s, {sr}Hz, {ch}ch, {size_kb:.1f} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())

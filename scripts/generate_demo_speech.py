"""Generate synthetic Mandarin & English 16kHz mono PCM WAV recordings for sample meetings.

Uses Windows built-in offline SAPI speech synthesis (Microsoft Huihui Desktop for zh-CN,
Microsoft Zira Desktop for en-US) so sample meetings contain spoken audio that can be
played back and transcribed by local Whisper or cloud ASR.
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
        "filename": "demo_sample_meeting.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": (
            "大家好，今天确认仓储系统的新版扫码入库上线安排。"
            "我们决定，本周先在华东仓上线新版扫码入库。"
            "当前的风险是旧款扫码枪偶尔断网。"
            "请张经理在周五前提交接口测试报告。"
            "请王主管在周四前准备离线扫码方案。"
        ),
    },
    {
        "filename": "demo_meeting_weekly.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": (
            "大家早，今天召开仓储与订单系统三点四版本迭代周会。"
            "目前后端消息队列回执消费和波次拣货接口已经完成联调，并补齐了幂等键校验。"
            "我们正式决议把幂等回归和断网补传列为上线必过项，本周五下午六点封板。"
            "请测试与终端负责人在周四下班前提交冒烟测试报告。"
        ),
    },
    {
        "filename": "demo_meeting_classroom.wav",
        "voice_hint": "huihui",
        "lang_hint": "804",
        "text": (
            "各位好，本节实训重点梳理数据库多版本并发控制和预写日志在崩溃恢复中的作用。"
            "并发更新同一批库存记录时，统一加锁顺序可以显著降低死锁概率。"
            "请大家在本周五前完成双会话死锁复现实验并提交排查报告。"
        ),
    },
    {
        "filename": "demo_meeting_eu_ops_en.wav",
        "voice_hint": "zira",
        "lang_hint": "409",
        "text": (
            "Good morning everyone from Rotterdam and Frankfurt. "
            "Inbound volume rose fourteen percent this week, and carrier SLA held steady at ninety six point four percent. "
            "Three DDP containers experienced customs clearance delays because supplier VAT invoices missed updated HS codes. "
            "We formally decided to enforce automated VAT invoice validation before sending EDI ASN messages starting next Monday. "
            "Please finalize the delay root cause analysis report by Friday."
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

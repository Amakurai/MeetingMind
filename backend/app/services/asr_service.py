"""Speech recognition adapters. Only a recognizer can supply transcript text."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

import httpx

from app.core.config import get_bundle_dir

logger = logging.getLogger("meetingmind.asr")

CLOUD_MODES = {"openai_whisper", "openai", "whisper", "whisper_api", "api", "external"}
LOCAL_MODES = {"faster_whisper", "faster-whisper", "local_whisper"}
Status = Literal["transcribed", "audio_only", "no_speech", "unavailable"]


@dataclass
class Recognition:
    engine: str
    status: Status
    detail: str
    segments: list[dict[str, Any]] = field(default_factory=list)
    duration: float | None = None


def bundled_model() -> Path | None:
    """The lightweight build and source checkout work without model downloads."""
    configured = os.getenv("MEETINGMIND_OFFLINE_MODEL_DIR", "").strip()
    path = Path(configured).expanduser() if configured else get_bundle_dir() / "whisper_model"
    return path if (path / "model.bin").is_file() else None


def _segment(text: str, start: float, end: float, language: str, logprob: float | None) -> dict[str, Any]:
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        raise ValueError("Invalid ASR timestamps")
    confidence = 0.0  # The provider did not supply a score.
    if logprob is not None and math.isfinite(float(logprob)):
        confidence = round(math.exp(min(0.0, float(logprob))), 3)
    return {
        "text": text.strip(),
        "start_time": round(start, 3),
        "end_time": round(end, 3),
        "language": language,
        "confidence": confidence,
    }


def _result(engine: str, rows: list[dict[str, Any]], duration: float | None) -> Recognition:
    if not rows:
        return Recognition(engine, "no_speech", "未识别到可用语音，请核对录音和语种。")
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        duration = None
    return Recognition(engine, "transcribed", f"已识别 {len(rows)} 条发言，请校对说话人和原文。", rows, duration)


def _cloud_endpoint(settings: dict[str, str]) -> str:
    return (settings.get("asr_base_url") or settings.get("llm_base_url") or "https://api.openai.com/v1").strip().rstrip("/")


def recognition_target(settings: dict[str, str]) -> str:
    """A public route identifier. Never send or compare credentials in the client."""
    mode = canonical_mode(settings)
    return f"{mode}|{_cloud_endpoint(settings)}" if mode == "openai_whisper" else mode


def _cloud(
    path: Path, media_type: str, language: str, duration: float, settings: dict[str, str]
) -> Recognition:
    engine = "openai_whisper"
    base_url = _cloud_endpoint(settings)
    key = settings.get("asr_api_key", "").strip()
    # A separate ASR service must use its own credentials.
    if not key and base_url == settings.get("llm_base_url", "").strip().rstrip("/"):
        key = settings.get("llm_api_key", "").strip()
    if not key:
        return Recognition(engine, "unavailable", "请在系统设置中填写语音识别 API Key。")
    if base_url == "https://api.openai.com/v1" and path.stat().st_size > 25 * 1024 * 1024:
        return Recognition(engine, "unavailable", "录音超过 OpenAI 的 25 MB 限制，请分段或使用本地识别。")

    model = settings.get("asr_model", "").strip() or "whisper-1"
    fields = {
        "model": model,
        "response_format": "json" if model.startswith("gpt-4o") else "verbose_json",
    }
    if language:
        fields["language"] = language
    with path.open("rb") as audio, httpx.Client(timeout=120.0) as client:
        response = client.post(
            f"{base_url}/audio/transcriptions",
            headers={"Authorization": f"Bearer {key}"},
            files={"file": (path.name, audio, media_type)},
            data=fields,
        )
        response.raise_for_status()
        payload = response.json()

    rows = []
    if not isinstance(payload, dict):
        raise ValueError("Missing transcription payload")
    segments = payload.get("segments")
    transcript = payload.get("text")
    if not isinstance(segments, list):
        if not isinstance(transcript, str):
            raise ValueError("No usable transcription fields")
        segments = []
    reported = float(payload["duration"]) if payload.get("duration") else None
    lang = language or str(payload.get("language") or "auto")
    for seg in segments:
        text = seg["text"]
        if text.strip():
            rows.append(_segment(text, float(seg["start"]), float(seg["end"]), lang, seg.get("avg_logprob")))
    if not rows and isinstance(transcript, str) and transcript.strip():
        rows.append(_segment(transcript, 0.0, reported or duration or 0.1, lang, None))
    return _result(engine, rows, reported)


# A single CPU model serves successive uploads. Serialize initialization and
# iteration (faster-whisper performs the actual inference inside its generator).
_model_lock = Lock()


@lru_cache(maxsize=1)
def _load_model(model_name: str) -> Any:
    from faster_whisper import WhisperModel
    from faster_whisper.utils import download_model

    path = Path(model_name)
    if not path.is_dir():
        path = Path(download_model(model_name, local_files_only=True))
    # Without tokenizer.json, faster-whisper can attempt a second network fetch.
    if not (path / "tokenizer.json").is_file():
        raise FileNotFoundError("Missing local tokenizer")
    return WhisperModel(str(path), device="cpu", compute_type="int8", local_files_only=True)


@lru_cache(maxsize=1)
def _simplifier() -> Any:
    from opencc import OpenCC

    return OpenCC("t2s")


def _local(path: Path, language: str, model: str, simplify: bool) -> Recognition:
    with _model_lock:
        recognizer = _load_model(model)
        segments, info = recognizer.transcribe(
            str(path), language=language or None, vad_filter=True, condition_on_previous_text=False,
        )
        rows = [
            _segment(seg.text, float(seg.start), float(seg.end), info.language or language,
                     getattr(seg, "avg_logprob", None))
            for seg in segments if seg.text.strip() and seg.end > seg.start
        ]
        if rows and simplify:
            try:
                converter = _simplifier()
                for row in rows:
                    row["text"] = converter.convert(row["text"])
            except (ImportError, OSError):
                logger.info("Optional Chinese conversion dictionary unavailable")
        return _result("faster_whisper", rows, info.duration)


def canonical_mode(settings: dict[str, str]) -> str:
    mode = (settings.get("asr_mode") or "local").strip().lower()
    if mode in CLOUD_MODES:
        return "openai_whisper"
    if mode in LOCAL_MODES:
        return "faster_whisper"
    return mode


def recognize(
    path: Path, media_type: str, language: str, duration: float, settings: dict[str, str]
) -> Recognition:
    mode = canonical_mode(settings)
    locale = language.lower().replace("_", "-")
    language = locale.split("-")[0]
    if language == "auto":
        language = ""
    if mode == "openai_whisper":
        try:
            return _cloud(path, media_type, language, duration, settings)
        except httpx.HTTPStatusError as exc:
            detail = f"语音服务返回 HTTP {exc.response.status_code}，请检查模型、凭据和文件格式。"
        except (httpx.HTTPError, httpx.InvalidURL):
            detail = "无法连接语音服务，请检查地址和网络后重试。"
        except (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError):
            detail = "无法解析语音服务返回的内容，请核对识别模型和接口。"
        return Recognition("openai_whisper", "unavailable", detail)

    model_path = bundled_model()
    if mode == "local" and model_path is None:
        return Recognition("local_energy_vad", "audio_only", "未安装离线模型。可导入文字稿，或在系统设置中配置语音识别后重试。")
    if mode in {"local", "faster_whisper"}:
        model = (settings.get("asr_model") or "").strip()
        if mode == "local" or model in {"", "whisper-1"}:
            model = str(model_path) if model_path else "tiny"
        try:
            return _local(path, language, model, simplify=locale in {"zh", "zh-cn", "zh-hans"})
        except Exception as exc:
            # Optional native runtime, model load and audio decoding can each fail.
            logger.warning("Offline speech recognition failed: %s", type(exc).__name__)
            return Recognition("faster_whisper", "unavailable", "本地识别未完成，请检查离线模型、音频格式和语种。")
    return Recognition("none", "unavailable", "未知的语音识别模式，请在系统设置中重新选择。")

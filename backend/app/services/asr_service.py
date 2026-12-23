"""Speech recognition adapters. Only a recognizer can supply transcript text."""

from __future__ import annotations

import base64
import logging
import math
import os
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

import httpx

from app.core.config import get_bundle_dir

logger = logging.getLogger("meetingmind.asr")

CLOUD_MODES = {"openai_whisper", "openai", "whisper", "whisper_api", "api", "external"}
DOUBAO_MODES = {"doubao_asr", "doubao", "volcengine", "volc", "doubao_flash", "bytedance"}
LOCAL_MODES = {"faster_whisper", "faster-whisper", "local_whisper"}
DOUBAO_DEFAULT_ENDPOINT = "https://openspeech.bytedance.com/api/v3/auc/bigmodel/recognize/flash"
DOUBAO_DEFAULT_RESOURCE = "volc.seedasr.auc"
DOUBAO_FALLBACK_RESOURCE = "volc.bigasr.auc_turbo"
DOUBAO_KNOWN_RESOURCES = (
    "volc.seedasr.auc",
    "volc.bigasr.auc_turbo",
    "volc.seedasr.auc_turbo",
    "volc.bigasr.auc",
)
DOUBAO_MODEL_VERSION = "400"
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
    raw = (settings.get("asr_base_url") or "").strip().rstrip("/")
    if not raw or "openspeech.bytedance.com" in raw:
        llm_base = (settings.get("llm_base_url") or "").strip().rstrip("/")
        if llm_base and "openspeech.bytedance.com" not in llm_base and "api.deepseek.com" not in llm_base:
            return llm_base
        return "https://api.openai.com/v1"
    return raw


def _doubao_endpoint(settings: dict[str, str]) -> str:
    raw = (settings.get("asr_base_url") or "").strip().rstrip("/")
    if not raw or "api.openai.com" in raw or "api.deepseek.com" in raw:
        return DOUBAO_DEFAULT_ENDPOINT
    if raw.endswith("/api/v3/auc/bigmodel/recognize/flash"):
        return raw
    if raw.endswith("/api/v3"):
        return f"{raw}/auc/bigmodel/recognize/flash"
    return raw


def _doubao_resource_id(settings: dict[str, str]) -> str:
    raw = (settings.get("asr_model") or "").strip()
    if not raw or raw in {"whisper-1", "tiny", "small", "base"}:
        return DOUBAO_DEFAULT_RESOURCE
    return raw


def _doubao_fallback_resources(primary_resource: str) -> tuple[str, ...]:
    if primary_resource not in DOUBAO_KNOWN_RESOURCES:
        return ()
    return tuple(res for res in DOUBAO_KNOWN_RESOURCES if res != primary_resource)


def _should_retry_doubao_legacy_resource(
    primary_resource: str,
    http_status: int,
    api_status_code: str,
    api_msg: str,
    body_text: str,
) -> bool:
    if not _doubao_fallback_resources(primary_resource):
        return False
    combined = f"{api_msg} {body_text}".lower()
    if api_status_code == "45000030" or http_status == 403:
        return True
    if any(kw in combined for kw in ("not granted", "invalid resource", "resource_id", "permission")):
        return True
    if api_status_code.startswith("450") and not any(
        kw in combined for kw in ("invalid api key", "invalid token", "unauthorized", "signature")
    ):
        return True
    return False


def _doubao_auth_headers(settings: dict[str, str], resource_id: str | None = None) -> dict[str, str] | None:
    """Build Volcengine Doubao v3 auth headers supporting both X-Api-Key and AppID + AccessToken."""
    key = (settings.get("asr_api_key") or "").strip()
    app_id = (settings.get("asr_app_id") or "").strip()
    if not key:
        return None
    headers = {
        "Content-Type": "application/json",
        "X-Api-Resource-Id": (resource_id or _doubao_resource_id(settings)).strip(),
        "X-Api-Request-Id": str(uuid.uuid4()),
        "X-Api-Sequence": "-1",
    }
    if app_id:
        headers["X-Api-App-Key"] = app_id
        headers["X-Api-Access-Key"] = key
    elif ":" in key and not key.lower().startswith("http"):
        left, right = key.split(":", 1)
        if left.strip() and right.strip():
            headers["X-Api-App-Key"] = left.strip()
            headers["X-Api-Access-Key"] = right.strip()
        else:
            headers["X-Api-Key"] = key
    else:
        headers["X-Api-Key"] = key
    return headers


def _doubao_audio_format(path: Path, media_type: str) -> str:
    suffix = path.suffix.lower().lstrip(".")
    if suffix in {"wav", "mp3", "ogg", "flac", "m4a", "opus", "webm", "pcm"}:
        return "ogg" if suffix == "opus" else suffix
    mt = (media_type or "").lower()
    for fmt in ("wav", "mp3", "ogg", "flac", "m4a", "webm"):
        if fmt in mt:
            return fmt
    return "wav"


def recognition_target(settings: dict[str, str]) -> str:
    """A public route identifier. Never send or compare credentials in the client."""
    mode = canonical_mode(settings)
    if mode == "openai_whisper":
        return f"{mode}|{_cloud_endpoint(settings)}"
    if mode == "doubao_asr":
        return f"{mode}|{_doubao_endpoint(settings)}"
    return mode


def _doubao(
    path: Path, media_type: str, language: str, duration: float, settings: dict[str, str]
) -> Recognition:
    engine = "doubao_asr"
    primary_resource = _doubao_resource_id(settings)
    headers = _doubao_auth_headers(settings, resource_id=primary_resource)
    if not headers:
        return Recognition(engine, "unavailable", "请在系统设置中填写豆包语音 API Key（或 App ID + Access Token）。")
    endpoint = _doubao_endpoint(settings)
    audio_bytes = path.read_bytes()
    if not audio_bytes:
        return Recognition(engine, "no_speech", "音频内容为空。")
    if len(audio_bytes) > 100 * 1024 * 1024:
        return Recognition(engine, "unavailable", "录音超过 100 MB 限制，请分段上传。")

    req_options: dict[str, Any] = {
        "model_name": "bigmodel",
        "model_version": DOUBAO_MODEL_VERSION,
        "enable_itn": True,
        "enable_punc": True,
        "show_utterances": True,
        "enable_speaker_info": True,
    }
    payload = {
        "user": {"uid": "meetingmind"},
        "audio": {
            "format": _doubao_audio_format(path, media_type),
            "data": base64.b64encode(audio_bytes).decode("ascii"),
        },
        "request": req_options,
    }
    with httpx.Client(timeout=120.0) as client:
        response = client.post(endpoint, headers=headers, json=payload)
        status_code = (response.headers.get("X-Api-Status-Code") or "").strip()
        status_msg = (response.headers.get("X-Api-Message") or "").strip()
        if (
            not (200 <= response.status_code < 300 and status_code in {"", "20000000", "20000003"})
            and _should_retry_doubao_legacy_resource(
                primary_resource,
                response.status_code,
                status_code,
                status_msg,
                response.text[:240],
            )
        ):
            for fallback_resource in _doubao_fallback_resources(primary_resource):
                fallback_headers = _doubao_auth_headers(settings, resource_id=fallback_resource)
                if not fallback_headers:
                    continue
                logger.info(
                    "Doubao ASR resource %s rejected (%s/%s); retrying with %s",
                    primary_resource,
                    response.status_code,
                    status_code,
                    fallback_resource,
                )
                fb_resp = client.post(endpoint, headers=fallback_headers, json=payload)
                fb_code = (fb_resp.headers.get("X-Api-Status-Code") or "").strip()
                fb_msg = (fb_resp.headers.get("X-Api-Message") or "").strip()
                if 200 <= fb_resp.status_code < 300 and fb_code in {"", "20000000", "20000003"}:
                    response = fb_resp
                    status_code = fb_code
                    status_msg = fb_msg
                    break

        if status_code == "20000003":
            return Recognition(engine, "no_speech", "未识别到可用语音，请核对录音和语种。")
        if status_code and status_code != "20000000":
            detail = f"豆包语音返回状态码 {status_code}"
            if status_msg:
                detail += f"：{status_msg[:160]}"
            return Recognition(engine, "unavailable", detail)
        response.raise_for_status()
        data = response.json()

    if not isinstance(data, dict):
        raise ValueError("Missing Doubao ASR payload")
    result_obj = data.get("result")
    if not isinstance(result_obj, dict):
        err_code = data.get("code")
        err_msg = str(data.get("message") or "").strip()
        if err_msg:
            return Recognition(engine, "unavailable", f"豆包语音识别失败（{err_code}）：{err_msg[:120]}")
        raise ValueError("Missing result object in Doubao ASR payload")

    audio_info = data.get("audio_info") if isinstance(data.get("audio_info"), dict) else {}
    reported_ms = audio_info.get("duration")
    reported = (float(reported_ms) / 1000.0) if reported_ms else duration
    lang = language or "zh"

    rows: list[dict[str, Any]] = []
    utterances = result_obj.get("utterances")
    if isinstance(utterances, list):
        for utt in utterances:
            if not isinstance(utt, dict):
                continue
            text = str(utt.get("text") or "").strip()
            if not text:
                continue
            start_ms = float(utt.get("start_time") or 0.0)
            end_ms = float(utt.get("end_time") or 0.0)
            start_sec = max(0.0, start_ms / 1000.0)
            end_sec = end_ms / 1000.0 if end_ms > start_ms else max(start_sec + 0.1, reported or 0.1)
            seg_row = _segment(text, start_sec, end_sec, lang, None)
            additions = utt.get("additions") if isinstance(utt.get("additions"), dict) else {}
            raw_speaker = additions.get("speaker") if additions.get("speaker") not in (None, "") else utt.get("speaker")
            if raw_speaker not in (None, ""):
                spk_str = str(raw_speaker).strip()
                seg_row["speaker_name"] = spk_str if spk_str.startswith(("说话人", "Speaker")) else f"说话人 {spk_str}"
            rows.append(seg_row)

    full_text = str(result_obj.get("text") or "").strip()
    if not rows and full_text:
        rows.append(_segment(full_text, 0.0, reported or duration or 0.1, lang, None))
    return _result(engine, rows, reported)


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
    if model.startswith("volc."):
        model = "whisper-1"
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
    if mode in DOUBAO_MODES:
        return "doubao_asr"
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
    if mode == "doubao_asr":
        try:
            return _doubao(path, media_type, language, duration, settings)
        except httpx.HTTPStatusError as exc:
            detail = f"豆包语音返回 HTTP {exc.response.status_code}，请检查 API Key、App ID 与 Resource ID。"
        except (httpx.HTTPError, httpx.InvalidURL):
            detail = "无法连接豆包语音服务，请检查接口地址和网络后重试。"
        except (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError):
            detail = "无法解析豆包语音返回内容，请核对模型资源 ID 和接口配置。"
        return Recognition("doubao_asr", "unavailable", detail)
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

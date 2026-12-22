"""Recognition boundaries without network access, model downloads or inference."""

from __future__ import annotations

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.services import asr_service as asr


CLOUD = {"asr_mode": "openai_whisper", "asr_base_url": "https://speech.invalid/v1", "asr_api_key": "test-key"}


@pytest.fixture(autouse=True)
def remote(monkeypatch: pytest.MonkeyPatch) -> Mock:
    handler = Mock()
    client = partial(httpx.Client, transport=httpx.MockTransport(handler), trust_env=False)
    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setattr(asr, "_load_model", lambda _: pytest.fail("Unexpected model load"))
    return handler


@pytest.fixture()
def recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MEETINGMIND_OFFLINE_MODEL_DIR", str(tmp_path))
    path = tmp_path / "recording.wav"
    path.write_bytes(b"mock audio")
    return path


@pytest.mark.parametrize("extra", [{}, {"segments": {"unexpected": True}}], ids=["text-only", "bad-segments"])
def test_cloud_full_text_uses_recording_duration(recording: Path, remote: Mock, extra: dict) -> None:
    remote.return_value = httpx.Response(200, json={"text": "  Meeting notes  ", "language": "en", **extra})
    settings = {**CLOUD, "asr_mode": " Whisper_API ", "asr_model": "gpt-4o-transcribe"}
    result = asr.recognize(recording, "audio/wav", "auto", 7.5, settings)

    request = remote.call_args.args[0]
    assert b'name="response_format"\r\n\r\njson' in request.content
    assert b'name="language"' not in request.content
    assert result.status == "transcribed"
    assert result.segments == [
        {"text": "Meeting notes", "start_time": 0.0, "end_time": 7.5, "language": "en", "confidence": 0.0}
    ]


@pytest.mark.parametrize(
    ("code", "payload", "expected"),
    [
        (200, {"segments": [], "text": "  "}, "no_speech"),
        (200, {"segments": None}, "unavailable"),
        (200, {"segments": [{"text": "bad timing", "start": 2, "end": 1}]}, "unavailable"),
        (429, {"error": "private provider message"}, "unavailable"),
    ],
    ids=["silence", "null-segments", "reversed-timestamps", "rate-limit"],
)
def test_cloud_unusable_response_returns_no_transcript(
    recording: Path, remote: Mock, code: int, payload: dict, expected: str
) -> None:
    remote.return_value = httpx.Response(code, json=payload)
    result = asr.recognize(recording, "audio/wav", "zh", 3.0, CLOUD)
    assert result.status == expected
    assert result.segments == []
    if code == 429:
        assert "429" in result.detail and "private provider message" not in result.detail


def test_invalid_service_address_fails_before_upload(recording: Path, remote: Mock) -> None:
    settings = {**CLOUD, "asr_base_url": "https://speech.invalid:wrong/v1"}
    result = asr.recognize(recording, "audio/wav", "en", 3.0, settings)
    assert result.status == "unavailable" and not result.segments
    remote.assert_not_called()


def test_separate_speech_service_requires_its_own_key(recording: Path, remote: Mock) -> None:
    settings = {**CLOUD, "asr_api_key": "", "llm_base_url": "https://chat.invalid/v1", "llm_api_key": "chat-only"}
    result = asr.recognize(recording, "audio/wav", "zh", 3.0, settings)
    assert result.status == "unavailable" and not result.segments
    remote.assert_not_called()


def test_bundled_model_preserves_text_without_optional_converter(
    recording: Path, monkeypatch: pytest.MonkeyPatch, remote: Mock
) -> None:
    (recording.parent / "model.bin").touch()
    load = Mock()
    segment = SimpleNamespace(text="  開會  ", start=0.25, end=1.25, avg_logprob=-0.1)
    load.return_value.transcribe.return_value = iter([segment]), SimpleNamespace(language="zh", duration=2.0)
    monkeypatch.setattr(asr, "_load_model", load)
    converter = Mock(side_effect=ImportError("OpenCC not installed"))
    monkeypatch.setattr(asr, "_simplifier", converter)

    result = asr.recognize(recording, "audio/wav", "zh_CN", 2.0, {"asr_model": "whisper-1"})
    load.assert_called_once_with(str(recording.parent))
    assert load.return_value.transcribe.call_args.kwargs["language"] == "zh"
    converter.assert_called_once()
    assert result.engine == "faster_whisper" and result.status == "transcribed"
    assert result.segments == [
        {"text": "開會", "start_time": 0.25, "end_time": 1.25, "language": "zh", "confidence": 0.905}
    ]
    remote.assert_not_called()


@pytest.mark.parametrize("fail", [False, True], ids=["silence", "mid-decode-failure"])
def test_local_generator_never_returns_partial_or_blank_text(
    recording: Path, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    def decode() -> Iterator[SimpleNamespace]:
        yield SimpleNamespace(text="   ", start=0.0, end=1.0)
        if fail:
            yield SimpleNamespace(text="partial", start=1.0, end=2.0)
            raise RuntimeError("decoder stopped")

    load = Mock()
    load.return_value.transcribe.return_value = decode(), SimpleNamespace(language="en", duration=3.0)
    monkeypatch.setattr(asr, "_load_model", load)
    settings = {"asr_mode": " Faster-Whisper ", "asr_model": "small.en"}
    result = asr.recognize(recording, "audio/wav", "auto", 3.0, settings)
    load.assert_called_once_with("small.en")
    assert load.return_value.transcribe.call_args.kwargs["language"] is None
    assert result.status == ("unavailable" if fail else "no_speech")
    assert result.segments == []


def test_doubao_asr_single_api_key_and_utterances_ms_conversion(recording: Path, remote: Mock) -> None:
    remote.return_value = httpx.Response(
        200,
        headers={"X-Api-Status-Code": "20000000", "X-Api-Message": "OK"},
        json={
            "audio_info": {"duration": 4200},
            "result": {
                "text": "今天确认上线计划。王主管负责接口联调。",
                "utterances": [
                    {"text": "今天确认上线计划。", "start_time": 100, "end_time": 2100},
                    {"text": "王主管负责接口联调。", "start_time": 2200, "end_time": 4200},
                ],
            },
        },
    )
    settings = {
        "asr_mode": "doubao_asr",
        "asr_api_key": "volc-api-key-123",
        "asr_model": "volc.bigasr.auc_turbo",
    }
    result = asr.recognize(recording, "audio/wav", "zh", 4.2, settings)

    req = remote.call_args.args[0]
    assert str(req.url) == asr.DOUBAO_DEFAULT_ENDPOINT
    assert req.headers["x-api-key"] == "volc-api-key-123"
    assert req.headers["x-api-resource-id"] == "volc.bigasr.auc_turbo"
    assert result.engine == "doubao_asr"
    assert result.status == "transcribed"
    assert result.segments == [
        {"text": "今天确认上线计划。", "start_time": 0.1, "end_time": 2.1, "language": "zh", "confidence": 0.0},
        {"text": "王主管负责接口联调。", "start_time": 2.2, "end_time": 4.2, "language": "zh", "confidence": 0.0},
    ]


def test_doubao_asr_app_id_and_access_token_auth(recording: Path, remote: Mock) -> None:
    remote.return_value = httpx.Response(
        200,
        headers={"X-Api-Status-Code": "20000000"},
        json={"result": {"text": "豆包语音旧版鉴权测试"}},
    )
    settings = {
        "asr_mode": "doubao",
        "asr_app_id": "1234567890",
        "asr_api_key": "access-token-xyz",
        "asr_model": "volc.seedasr.auc_turbo",
    }
    result = asr.recognize(recording, "audio/wav", "zh", 3.0, settings)

    req = remote.call_args.args[0]
    assert req.headers["x-api-app-key"] == "1234567890"
    assert req.headers["x-api-access-key"] == "access-token-xyz"
    assert req.headers["x-api-resource-id"] == "volc.seedasr.auc_turbo"
    assert result.status == "transcribed"
    assert result.segments[0]["text"] == "豆包语音旧版鉴权测试"


def test_doubao_asr_error_status_code_and_silence(recording: Path, remote: Mock) -> None:
    remote.return_value = httpx.Response(
        200,
        headers={"X-Api-Status-Code": "45000001", "X-Api-Message": "invalid resource"},
        json={"message": "invalid resource"},
    )
    err_res = asr.recognize(recording, "audio/wav", "zh", 2.0, {"asr_mode": "doubao_asr", "asr_api_key": "k"})
    assert err_res.status == "unavailable"
    assert "45000001" in err_res.detail

    remote.return_value = httpx.Response(
        200,
        headers={"X-Api-Status-Code": "20000003"},
        json={"result": {"text": ""}},
    )
    sil_res = asr.recognize(recording, "audio/wav", "zh", 2.0, {"asr_mode": "doubao_asr", "asr_api_key": "k"})
    assert sil_res.status == "no_speech"
    assert sil_res.segments == []

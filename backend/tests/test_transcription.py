"""Comprehensive unit and API tests for transcription, WAV energy VAD, realtime WS, and export."""

from __future__ import annotations

import io
import json
import math
import struct
import sys
import wave
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.models.entities import TranscriptSegment
from app.schemas.api_schemas import TranscriptSegmentUpdate
from app.services import asr_service
from app.services.transcription_service import (
    format_srt_timestamp,
    inspect_audio_bytes,
    update_transcript_segment,
)


def _make_wav(
    duration_sec: float,
    sample_rate: int = 16000,
    channels: int = 1,
    sampwidth: int = 2,
    bursts: list[tuple[float, float, float]] | None = None,
) -> bytes:
    """Generate a real PCM WAV byte stream with configurable bit depth, channels, and voiced bursts."""
    total_frames = int(round(duration_sec * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)

        data = bytearray()
        for i in range(total_frames):
            t = i / sample_rate
            val = 0.0
            if bursts:
                for s, e, freq in bursts:
                    if s <= t <= e:
                        val = 0.55 * math.sin(2.0 * math.pi * freq * t)
                        break

            for _ in range(channels):
                if sampwidth == 1:
                    sample = max(0, min(255, int(128 + val * 110)))
                    data.append(sample)
                elif sampwidth == 2:
                    sample = max(-32767, min(32767, int(val * 30000)))
                    data.extend(struct.pack("<h", sample))
                elif sampwidth == 3:
                    sample = max(-8388607, min(8388607, int(val * 7000000)))
                    data.extend(sample.to_bytes(3, "little", signed=True))
                else:
                    sample = max(-2147483647, min(2147483647, int(val * 1800000000)))
                    data.extend(struct.pack("<i", sample))

        wf.writeframes(bytes(data))
    return buf.getvalue()


def _make_mock_flac(sample_rate: int = 16000, channels: int = 1, total_samples: int = 48000) -> bytes:
    """Construct minimal valid FLAC STREAMINFO header bytes (3.0s at 16kHz)."""
    bps = 16
    packed = (
        ((sample_rate & 0xFFFFF) << 44)
        | (((channels - 1) & 0x7) << 41)
        | (((bps - 1) & 0x1F) << 36)
        | (total_samples & 0xFFFFFFFFF)
    )
    streaminfo = bytearray(34)
    streaminfo[10:18] = packed.to_bytes(8, "big")
    header = b"fLaC" + bytes([0x80, 0x00, 0x00, 34]) + bytes(streaminfo) + b"\x00" * 64
    return header


def _create_meeting(
    client: TestClient,
    title: str = "语音转写联调会议",
    scene_type: str = "meeting",
    language: str = "zh",
    participant_ids: list[int] | None = None,
) -> dict[str, Any]:
    resp = client.post(
        "/api/meetings",
        json={
            "title": title,
            "scene_type": scene_type,
            "language": language,
            "target_language": "en" if language == "zh" else "zh",
            "participant_ids": participant_ids or [],
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Pure-Python Audio Metadata & Energy VAD Unit Tests
# ---------------------------------------------------------------------------
def test_inspect_wav_real_duration_and_energy_vad(sample_wav_bytes: bytes) -> None:
    meta = inspect_audio_bytes(sample_wav_bytes, ".wav")
    assert meta.format == "wav"
    assert meta.sample_rate == 16000
    assert meta.channels == 1
    assert meta.sample_width == 2
    assert meta.duration_sec == pytest.approx(3.0, abs=0.05)
    # 3 distinct voiced bursts in sample_wav_bytes: (0.1..0.9), (1.2..2.0), (2.2..2.9)
    assert len(meta.energy_segments) == 3
    assert meta.energy_segments[0][0] == pytest.approx(0.1, abs=0.1)
    assert meta.energy_segments[0][1] == pytest.approx(0.9, abs=0.1)
    assert meta.energy_segments[1][0] == pytest.approx(1.2, abs=0.1)
    assert meta.energy_segments[2][1] == pytest.approx(2.9, abs=0.1)


def test_inspect_wav_8bit_and_silent_and_non_wav_formats() -> None:
    wav_8bit = _make_wav(
        duration_sec=2.0,
        sample_rate=8000,
        channels=2,
        sampwidth=1,
        bursts=[(0.1, 0.7, 300.0), (1.1, 1.8, 500.0)],
    )
    meta_8 = inspect_audio_bytes(wav_8bit, ".wav")
    assert meta_8.duration_sec == pytest.approx(2.0, abs=0.05)
    assert meta_8.channels == 2
    assert len(meta_8.energy_segments) == 2

    silent_wav = _make_wav(duration_sec=2.5, bursts=[])
    meta_silent = inspect_audio_bytes(silent_wav, ".wav")
    assert meta_silent.duration_sec == pytest.approx(2.5, abs=0.05)
    assert meta_silent.energy_segments == []

    # FLAC STREAMINFO exact duration parsing (without ffmpeg)
    flac_bytes = _make_mock_flac(sample_rate=16000, channels=2, total_samples=64000)
    meta_flac = inspect_audio_bytes(flac_bytes, ".flac")
    assert meta_flac.format == "flac"
    assert meta_flac.sample_rate == 16000
    assert meta_flac.channels == 2
    assert meta_flac.duration_sec == pytest.approx(4.0, abs=0.05)

    # MP3 / WebM / M4A / OGG safe parsing without ffmpeg
    for ext in (".mp3", ".webm", ".m4a", ".ogg"):
        meta = inspect_audio_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x11" * 32000, ext)
        assert meta.duration_sec >= 1.0


def test_format_srt_timestamp() -> None:
    assert format_srt_timestamp(0.0) == "00:00:00,000"
    assert format_srt_timestamp(65.25) == "00:01:05,250"
    assert format_srt_timestamp(3661.5) == "01:01:01,500"
    assert format_srt_timestamp(-5.0) == "00:00:00,000"


# ---------------------------------------------------------------------------
# 2. Audio Upload, Persistence, Multi-Tier ASR & Audio Playback API Tests
# ---------------------------------------------------------------------------
def test_upload_wav_audio_transcribe_and_playback(
    client: TestClient, sample_wav_bytes: bytes
) -> None:
    # A participant list must not turn non-speech into attributed dialogue.
    p_resp = client.post(
        "/api/admin/participants",
        json={"name": "林致远", "email": "lin@example.com", "aliases": "林总,Leo"},
    )
    assert p_resp.status_code in (200, 201)
    p_id = p_resp.json()["id"]

    meeting = _create_meeting(client, title="MeetingMind 语音测试会", participant_ids=[p_id])
    mid = meeting["id"]

    # Audio endpoint returns 404 before upload
    assert client.get(f"/api/meetings/{mid}/audio").status_code == 404

    upload_resp = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("demo_meeting.wav", sample_wav_bytes, "audio/wav")},
        data={
            "language": "zh",
            "speaker_hints": "林致远,陈思琪",
            "replace_existing": "false",
        },
    )
    assert upload_resp.status_code == 200, upload_resp.text
    body = upload_resp.json()

    assert body["meeting_id"] == mid
    assert body["audio_duration_sec"] == pytest.approx(3.0, abs=0.05)
    assert body["sample_rate"] == 16000
    assert body["channels"] == 1
    assert body["engine"] == "local_energy_vad"
    assert body["energy_segment_count"] == 3
    assert body["status"] == "audio_only"
    assert body["segment_count"] == 0 and body["segments"] == []

    saved_path = Path(body["audio_file_path"])
    assert saved_path.exists()
    assert saved_path.name.startswith(f"meeting_{mid}_")
    assert saved_path.suffix == ".wav"

    assert client.get(f"/api/meetings/{mid}/transcripts").json() == []
    empty = client.post(f"/api/agent/meetings/{mid}/generate-minutes", json={})
    assert empty.status_code == 400 and "文字稿" in empty.json()["detail"]

    # Verify Meeting audio_file_path & audio_duration_sec updated in DB
    m_detail = client.get(f"/api/meetings/{mid}").json()
    assert m_detail["audio_file_path"] == body["audio_file_path"]
    assert m_detail["audio_duration_sec"] == pytest.approx(3.0, abs=0.05)

    # Verify GET /api/meetings/{id}/audio returns exact uploaded audio bytes
    audio_resp = client.get(f"/api/meetings/{mid}/audio")
    assert audio_resp.status_code == 200
    assert "audio/wav" in audio_resp.headers["content-type"]
    assert audio_resp.content == sample_wav_bytes

    # Replacing text alone is not permission to delete the current recording.
    refused = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("second.wav", sample_wav_bytes, "audio/wav")},
        data={"replace_existing": "true"},
    )
    assert refused.status_code == 409
    assert saved_path.read_bytes() == sample_wav_bytes
    assert list(saved_path.parent.glob(f"meeting_{mid}_*")) == [saved_path]

    manual = client.post(
        f"/api/meetings/{mid}/transcripts/realtime",
        json={"speaker_name": "林总", "text": "需要保留的人工校对稿。"},
    ).json()
    assert manual[0]["participant_id"] == p_id
    replace_resp = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("second.wav", sample_wav_bytes, "audio/wav")},
        data={"replace_audio": "true", "replace_existing": "true", "expected_audio": str(body["audio_file_path"])},
    )
    assert replace_resp.status_code == 200
    assert not replace_resp.json()["replaced_existing"]
    assert client.get(f"/api/meetings/{mid}/transcripts").json() == manual
    assert not saved_path.exists()


def test_audio_only_replacement_requires_decodable_samples(
    client: TestClient, sample_wav_bytes: bytes, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = _create_meeting(client, title="无模型录音替换")["id"]
    base = f"/api/meetings/{mid}"
    upload = base + "/transcripts/upload-audio"
    old = client.post(upload, files={"file": ("old.wav", sample_wav_bytes)}).json()
    path = Path(old["audio_file_path"])
    manual = client.post(base + "/transcripts/import-text", json={"raw_text": "小林：请保留校对稿。"}).json()
    before = client.get(base).json()
    form = {"replace_audio": "true", "replace_existing": "true", "expected_audio": old["audio_file_path"]}
    for name, data in (
        ("bad.wav", b"not a sound file"),
        ("empty.wav", _make_wav(0)),
        ("truncated.wav", sample_wav_bytes[:-2]),
        ("header.flac", _make_mock_flac()),
        ("bad.webm", b"\x1a\x45\xdf\xa3" + bytes(1024)),
        ("bad.mp3", b"ID3" + bytes(32000)),
    ):
        refused = client.post(upload, files={"file": (name, data)}, data=form)
        assert refused.status_code == 409, (name, refused.text)
        assert "原录音和文字稿已保留" in refused.json()["detail"]
        assert list(path.parent.glob(f"meeting_{mid}_*")) == [path]
    assert client.get(base).json() == before
    assert client.get(base + "/audio").content == sample_wav_bytes

    # The minimal build still accepts complete PCM, even without PyAV.
    monkeypatch.setitem(sys.modules, "av", None)
    blocked = client.post(upload, files={"file": ("clip.ogg", b"OggS" + bytes(1024))}, data=form)
    assert blocked.status_code == 409 and "PCM WAV" in blocked.json()["detail"]
    assert path.read_bytes() == sample_wav_bytes
    second = _make_wav(0.4, channels=2, sample_rate=8000, sampwidth=1)
    replaced = client.post(upload, files={"file": ("second.wav", second)}, data=form)
    assert replaced.status_code == 200 and replaced.json()["status"] == "audio_only"
    assert client.get(base + "/audio").content == second
    assert client.get(base + "/transcripts").json() == manual
    assert not path.exists()


@pytest.mark.parametrize("ext, container, codec", [
    ("webm", "webm", "libopus"), ("mp3", "mp3", "libmp3lame"), ("m4a", "mp4", "aac"),
    ("ogg", "ogg", "libopus"), ("flac", "flac", "flac"), ("aac", "adts", "aac"),
    ("opus", "ogg", "libopus"),
])
def test_audio_only_replacement_decodes_compressed_files(
    client: TestClient, sample_wav_bytes: bytes, ext: str, container: str, codec: str,
) -> None:
    av = pytest.importorskip("av")
    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format=container) as output:
        stream = output.add_stream(codec, rate=48000)
        stream.layout = "mono"
        frame = av.AudioFrame(format="s16", layout="mono", samples=12000)
        frame.sample_rate = 48000
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        for packet in stream.encode(frame) + stream.encode(None):
            output.mux(packet)

    mid = _create_meeting(client, title="压缩录音替换")["id"]
    base = f"/api/meetings/{mid}"
    upload = base + "/transcripts/upload-audio"
    old = client.post(upload, files={"file": ("old.wav", sample_wav_bytes)}).json()
    form = {"replace_audio": "true", "expected_audio": old["audio_file_path"]}
    if ext in {"mp3", "m4a"}:
        partial = buffer.getvalue()[:len(buffer.getvalue()) // 2]
        refused = client.post(upload, files={"file": (f"partial.{ext}", partial)}, data=form)
        assert refused.status_code == 409
        assert client.get(base + "/audio").content == sample_wav_bytes
    result = client.post(
        upload, files={"file": (f"clip.{ext}", buffer.getvalue())},
        data=form,
    )
    assert result.status_code == 200, result.text
    assert result.json()["audio_duration_sec"] == pytest.approx(0.25, abs=0.06)
    assert client.get(base + "/audio").content == buffer.getvalue()
    assert not Path(old["audio_file_path"]).exists()


def test_retranscribe_requires_current_confirmation_and_never_appends(
    client: TestClient, sample_wav_bytes: bytes, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = _create_meeting(client, title="重试同一录音")["id"]
    base = f"/api/meetings/{mid}"
    transcripts = base + "/transcripts"
    retry = transcripts + "/retranscribe"
    files = {"file": ("clip.wav", sample_wav_bytes)}
    path = client.post(transcripts + "/upload-audio", files=files).json()["audio_file_path"]
    recognize = Mock(return_value=asr_service.Recognition(
        "local", "transcribed", "识别成功", [{"text": "重新识别结果", "start_time": 0, "end_time": 1}],
    ))
    monkeypatch.setattr("app.services.transcription_service.recognize", recognize)
    first = client.post(retry, data={"expected_audio": path})
    assert first.status_code == 200 and not first.json()["replaced_existing"]
    seg_id = first.json()["segments"][0]["id"]
    version = client.get(base).json()["updated_at"]
    edit = client.put(f"{transcripts}/{seg_id}", json={"text": "保留人工校对稿"})
    assert edit.status_code == 200
    for url in [retry, retry + "?replace_existing=false"]:
        blocked = client.post(url)
        assert blocked.status_code == 409 and "确认" in blocked.json()["detail"]
    confirm = retry + "?replace_existing=true"
    form = {"expected_audio": path, "expected_updated_at": version}
    assert client.post(confirm, data=form).status_code == 409
    assert client.get(transcripts).json() == [edit.json()]
    recognize.assert_called_once()

    form["expected_updated_at"] = client.get(base).json()["updated_at"]
    replaced = client.post(confirm, data=form)
    assert replaced.status_code == 200 and replaced.json()["replaced_existing"]
    assert client.post(confirm, data=form).status_code == 409
    assert client.get(transcripts).json() == replaced.json()["segments"]
    assert client.post(transcripts + "/import-text", json={"raw_text": "小林：追加文本"}).status_code == 200
    added = client.post(transcripts + "/upload-audio", files=files, data={"replace_audio": "true"})
    assert added.status_code == 200 and not added.json()["replaced_existing"]
    assert [row["seq_no"] for row in client.get(transcripts).json()] == [1, 2, 3]


def test_retranscribe_does_not_replace_edits_during_recognition(
    client: TestClient, sample_wav_bytes: bytes, test_db_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = _create_meeting(client, title="识别期间校对")["id"]
    base = f"/api/meetings/{mid}"
    transcripts = base + "/transcripts"
    client.post(transcripts + "/upload-audio", files={"file": ("clip.wav", sample_wav_bytes)})
    seg_id = client.post(transcripts + "/import-text", json={"raw_text": "小林：原文"}).json()[0]["id"]
    version = client.get(base).json()["updated_at"]

    def delayed_result(*args: Any) -> asr_service.Recognition:
        with test_db_env["session_factory"]() as editor:
            seg = editor.get(TranscriptSegment, seg_id)
            update_transcript_segment(editor, seg.meeting, seg, TranscriptSegmentUpdate(text="刚刚校对的发言"))
        return asr_service.Recognition("local", "transcribed", "成功", [{"text": "迟到的识别结果"}])

    monkeypatch.setattr("app.services.transcription_service.recognize", delayed_result)
    result = client.post(
        transcripts + "/retranscribe?replace_existing=true", data={"expected_updated_at": version},
    )
    assert result.status_code == 409
    assert [row["text"] for row in client.get(transcripts).json()] == ["刚刚校对的发言"]
    assert client.get(base + "/audio").content == sample_wav_bytes


def test_upload_non_wav_and_scene_adaptation_and_validation(client: TestClient) -> None:
    classroom = _create_meeting(client, title="大模型系统架构课", scene_type="classroom", language="zh")
    interview = _create_meeting(client, title="Client Interview", scene_type="interview", language="en")

    # Upload non-WAV (.mp3 & .webm) without ffmpeg
    mp3_resp = client.post(
        f"/api/meetings/{classroom['id']}/transcripts/upload-audio",
        files={"file": ("lecture.mp3", b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x22" * 48000, "audio/mpeg")},
    )
    assert mp3_resp.status_code == 200, mp3_resp.text
    mp3_data = mp3_resp.json()
    assert mp3_data["format"] == "mp3"
    assert mp3_data["audio_duration_sec"] >= 2.0
    assert mp3_data["status"] == "audio_only" and not mp3_data["segments"]

    webm_resp = client.post(
        f"/api/meetings/{interview['id']}/transcripts/upload-audio",
        files={"file": ("call.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 40000, "audio/webm")},
        data={"language": "en"},
    )
    assert webm_resp.status_code == 200, webm_resp.text
    assert webm_resp.json()["format"] == "webm"
    assert webm_resp.json()["segments"] == []

    # Invalid extension rejected with 400
    bad_ext = client.post(
        f"/api/meetings/{classroom['id']}/transcripts/upload-audio",
        files={"file": ("malware.exe", b"MZ1234", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Empty audio rejected with 400
    empty_resp = client.post(
        f"/api/meetings/{classroom['id']}/transcripts/upload-audio",
        files={"file": ("empty.wav", b"", "audio/wav")},
    )
    assert empty_resp.status_code == 400

    # Nonexistent meeting returns 404
    missing = client.post(
        "/api/meetings/999999/transcripts/upload-audio",
        files={"file": ("a.wav", b"1234", "audio/wav")},
    )
    assert missing.status_code == 404


def test_changed_speech_destination_never_sends_old_or_new_audio(
    client: TestClient, sample_wav_bytes: bytes, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mid = _create_meeting(client, title="识别地址变更")["id"]
    base = f"/api/meetings/{mid}/transcripts"
    files = {"file": ("voice.wav", sample_wav_bytes, "audio/wav")}
    original = client.post(base + "/upload-audio", files=files, data={"expected_asr_target": "local"})
    assert original.status_code == 200
    old = original.json()["audio_file_path"]
    client.put("/api/admin/settings", json={
        "asr_mode": "whisper_api", "asr_api_key": "test", "asr_base_url": "https://example.invalid/v1",
    })
    monkeypatch.setattr(asr_service, "_cloud", lambda *args: pytest.fail("unexpected cloud call"))
    for target in ("local", "openai_whisper|https://other.invalid/v1"):
        form = {"expected_asr_target": target, "replace_audio": "true", "expected_audio": old}
        assert client.post(base + "/upload-audio", files=files, data=form).status_code == 409
        assert client.post(base + "/retranscribe", data=form).status_code == 409
    assert client.post(base + "/retranscribe", data={"expected_audio": "another.wav"}).status_code == 409
    assert client.get(f"/api/meetings/{mid}/audio").content == sample_wav_bytes


def test_whisper_api_tier_and_graceful_fallback(
    client: TestClient, sample_wav_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    meeting = _create_meeting(client, title="Whisper 多级引擎测试")
    mid = meeting["id"]

    # Configure external Whisper mode in dynamic system_settings
    put_resp = client.put(
        "/api/admin/settings",
        json={
            "asr_mode": "openai_whisper",  # exact value saved by the desktop UI
            "asr_api_key": "sk-test-whisper-key",
            "asr_base_url": "https://mock-whisper.local/v1",
            "asr_model": "whisper-1",
        },
    )
    assert put_resp.status_code == 200

    class _MockOkResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "language": "zh",
                "duration": 3.0,
                "segments": [
                    {"start": 0.0, "end": 1.4, "text": "大家好，这是 Whisper API 真实返回片段一。", "avg_logprob": -0.05},
                    {"start": 1.5, "end": 3.0, "text": "接下来同步项目里程碑。", "avg_logprob": -0.08},
                ],
            }

    orig_post = httpx.Client.post

    def _mock_post_ok(self, url: Any, **kwargs: Any) -> Any:
        if not str(url).startswith("https://mock-whisper.local"):
            return orig_post(self, url, **kwargs)
        assert str(url) == "https://mock-whisper.local/v1/audio/transcriptions"
        uploaded = kwargs["files"]["file"][1]
        assert hasattr(uploaded, "read") and uploaded.read() == sample_wav_bytes
        assert kwargs["data"]["response_format"] == "verbose_json"
        return _MockOkResponse()

    monkeypatch.setattr(httpx.Client, "post", _mock_post_ok)

    ok_resp = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("whisper.wav", sample_wav_bytes, "audio/wav")},
        data={"replace_existing": "true", "expected_asr_target": "openai_whisper|https://mock-whisper.local/v1"},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    ok_data = ok_resp.json()
    assert ok_data["engine"] == "openai_whisper"
    assert len(ok_data["segments"]) == 2
    assert ok_data["segments"][0]["source"] == "whisper"
    assert "Whisper API" in ok_data["segments"][0]["text"]

    assert ok_data["segments"][0]["speaker_name"] == "未标注"
    assert ok_data["status"] == "transcribed"
    assert ok_data["replaced_existing"] is True
    # Retry uses the original recording without a second upload or spurious duplicates.
    retry_url = f"/api/meetings/{mid}/transcripts/retranscribe?replace_existing=true"
    with client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws:
        retry = client.post(retry_url)
        assert retry.status_code == 200, retry.text
        assert retry.json()["audio_file_path"] == ok_data["audio_file_path"]
        assert ws.receive_json()["replace_existing"] is True
        assert ws.receive_json()["replace_existing"] is False
    expected = client.get(f"/api/meetings/{mid}/transcripts").json()
    assert [s["seq_no"] for s in expected] == [1, 2]

    # A network failure must not wipe out an earlier transcription or its recording.
    def _mock_post_fail(self, url: Any, **kwargs: Any) -> Any:
        if not str(url).startswith("https://mock-whisper.local"):
            return orig_post(self, url, **kwargs)
        raise httpx.ConnectError("mock offline")

    monkeypatch.setattr(httpx.Client, "post", _mock_post_fail)

    fb_resp = client.post(retry_url)
    assert fb_resp.status_code == 200
    assert fb_resp.json()["status"] == "unavailable"
    assert not fb_resp.json()["replaced_existing"]
    assert fb_resp.json()["segments"] == []
    conflict = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("fallback.wav", sample_wav_bytes, "audio/wav")},
        data={"replace_existing": "true", "replace_audio": "true"},
    )
    assert conflict.status_code == 409
    assert client.get(f"/api/meetings/{mid}").json()["audio_file_path"] == ok_data["audio_file_path"]
    assert Path(ok_data["audio_file_path"]).is_file()

    def missing_model(*args, **kwargs):
        raise ImportError("no optional engine")

    monkeypatch.setattr(asr_service, "_load_model", missing_model)
    client.put("/api/admin/settings", json={"asr_mode": "faster_whisper"})
    fw_resp = client.post(retry_url)
    assert fw_resp.status_code == 200
    assert fw_resp.json()["status"] == "unavailable"
    assert not fw_resp.json()["segments"]
    assert client.get(f"/api/meetings/{mid}/transcripts").json() == expected


# ---------------------------------------------------------------------------
# 3. Realtime Input, Simulate Stream, Search, Edit, Delete & Export API Tests
# ---------------------------------------------------------------------------
def test_realtime_single_batch_simulate_crud_and_exports(client: TestClient) -> None:
    meeting = _create_meeting(client, title="实时字幕与导出测试会议", scene_type="meeting")
    mid = meeting["id"]

    # 1. Single realtime segment
    r1 = client.post(
        f"/api/meetings/{mid}/transcripts/realtime",
        json={
            "speaker_name": "张三",
            "text": "大家好，我们先确认本周发布计划。",
            "language": "zh",
        },
    )
    assert r1.status_code == 200, r1.text
    s1 = r1.json()
    assert len(s1) == 1
    assert s1[0]["seq_no"] == 1
    assert s1[0]["start_time"] == 0.0
    assert s1[0]["end_time"] > 0.0
    assert s1[0]["source"] == "realtime"

    # 2. Batch list realtime segments
    r2 = client.post(
        f"/api/meetings/{mid}/transcripts/realtime",
        json=[
            {"speaker_name": "李四", "text": "后端接口和数据库已经全部就绪。", "language": "zh"},
            {"speaker_name": "王五", "text": "前端实时同传和导出按钮联调完成。", "language": "zh"},
        ],
    )
    assert r2.status_code == 200, r2.text
    s2 = r2.json()
    assert [x["seq_no"] for x in s2] == [2, 3]
    assert s2[0]["start_time"] >= s1[0]["end_time"]
    assert s2[1]["start_time"] >= s2[0]["end_time"]

    # 3. Simulate stream generates 3-5 segments
    sim_resp = client.post(f"/api/meetings/{mid}/transcripts/simulate-stream")
    assert sim_resp.status_code == 200, sim_resp.text
    sim_segs = sim_resp.json()
    assert 3 <= len(sim_segs) <= 5
    assert sim_segs[0]["seq_no"] == 4
    assert all(x["source"] == "simulate" for x in sim_segs)

    # 4. Query with speaker & keyword filters
    all_segs = client.get(f"/api/meetings/{mid}/transcripts").json()
    assert len(all_segs) == 3 + len(sim_segs)
    assert [s["seq_no"] for s in all_segs] == sorted(s["seq_no"] for s in all_segs)

    by_speaker = client.get(f"/api/meetings/{mid}/transcripts", params={"speaker": "李四"}).json()
    assert len(by_speaker) == 1
    assert by_speaker[0]["speaker_name"] == "李四"

    by_kw = client.get(f"/api/meetings/{mid}/transcripts", params={"q": "发布计划"}).json()
    assert len(by_kw) == 1
    assert by_kw[0]["id"] == s1[0]["id"]

    # 5. Manual edit (PUT)
    seg_id = s1[0]["id"]
    upd_resp = client.put(
        f"/api/meetings/{mid}/transcripts/{seg_id}",
        json={
            "speaker_name": "张三（校对）",
            "text": "大家好，我们先确认本周 v2.0 发布计划。",
            "cleaned_text": "大家好，首先确认本周 v2.0 发布计划。",
            "translated_text": "Hello everyone, let's first confirm this week's v2.0 release plan.",
            "start_time": 0.5,
            "end_time": 6.5,
        },
    )
    assert upd_resp.status_code == 200, upd_resp.text
    updated = upd_resp.json()
    assert updated["speaker_name"] == "张三（校对）"
    assert updated["start_time"] == 0.5
    assert updated["end_time"] == 6.5
    assert updated["cleaned_text"] == "大家好，首先确认本周 v2.0 发布计划。"

    # 6. Export SRT / TXT / JSON
    srt_resp = client.get(f"/api/meetings/{mid}/transcripts/export", params={"format": "srt"})
    assert srt_resp.status_code == 200
    assert f"meeting_{mid}_transcript.srt" in srt_resp.headers["content-disposition"]
    srt_text = srt_resp.text
    assert "1\n00:00:00,500 --> 00:00:06,500\n" in srt_text
    assert "[张三（校对）] 大家好，首先确认本周 v2.0 发布计划。" in srt_text
    assert "Hello everyone, let's first confirm this week's v2.0 release plan." in srt_text

    txt_resp = client.get(f"/api/meetings/{mid}/transcripts/export", params={"format": "txt"})
    assert txt_resp.status_code == 200
    assert "会议标题：实时字幕与导出测试会议" in txt_resp.text
    assert "[00:00 - 00:06] 张三（校对）:" in txt_resp.text
    assert "[译文] Hello everyone" in txt_resp.text

    json_resp = client.get(f"/api/meetings/{mid}/transcripts/export", params={"format": "json"})
    assert json_resp.status_code == 200
    exported_json = json_resp.json()
    assert exported_json["meeting_id"] == mid
    assert exported_json["segment_count"] == len(all_segs)
    assert len(exported_json["segments"]) == len(all_segs)

    bad_fmt = client.get(f"/api/meetings/{mid}/transcripts/export", params={"format": "xml"})
    assert bad_fmt.status_code == 400

    # 7. Delete segment
    del_resp = client.delete(f"/api/meetings/{mid}/transcripts/{seg_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    after_del = client.get(f"/api/meetings/{mid}/transcripts").json()
    assert len(after_del) == len(all_segs) - 1
    assert all(s["id"] != seg_id for s in after_del)
    assert client.delete(f"/api/meetings/{mid}/transcripts/{seg_id}").status_code == 404


# ---------------------------------------------------------------------------
# 4. WebSocket Realtime Bidirectional Streaming & Broadcast Tests
# ---------------------------------------------------------------------------
def test_websocket_realtime_transcript_heartbeat_and_broadcast(client: TestClient) -> None:
    meeting = _create_meeting(client, title="WebSocket 实时同传测试")
    mid = meeting["id"]

    # Nonexistent meeting closes cleanly
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/meetings/999999/transcript") as ws_bad:
            ws_bad.receive_json()

    with client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws1:
        with client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws2:
            # Heartbeat ping -> pong
            ws1.send_json({"type": "ping"})
            pong = ws1.receive_json()
            assert pong["type"] == "pong"
            assert pong["meeting_id"] == mid

            # Send invalid payload -> receives error without closing connection
            ws1.send_json({"type": "transcript", "speaker_name": "测试", "text": "   "})
            err = ws1.receive_json()
            assert err["type"] == "error"

            # Send valid transcript over ws1 -> persisted & broadcast to BOTH ws1 and ws2
            ws1.send_json(
                {
                    "type": "transcript",
                    "speaker_name": "陈思琪",
                    "text": "Hybrid RAG 实时推流通过 WebSocket 写入成功。",
                    "language": "zh",
                }
            )
            msg1 = ws1.receive_json()
            msg2 = ws2.receive_json()
            assert msg1["type"] == "transcript"
            assert msg2["type"] == "transcript"
            assert msg1["segment"]["id"] == msg2["segment"]["id"]
            assert msg1["segment"]["seq_no"] == 1
            assert msg1["segment"]["speaker_name"] == "陈思琪"
            assert msg1["segment"]["end_time"] > msg1["segment"]["start_time"]
            assert msg1["segment"]["source"] == "websocket"

            # REST POST /realtime also broadcasts to connected WebSocket listeners
            rest_resp = client.post(
                f"/api/meetings/{mid}/transcripts/realtime",
                json={"speaker_name": "王昊然", "text": "REST 实时接口同步广播到 WebSocket。"},
            )
            assert rest_resp.status_code == 200
            ws_rest_1 = ws1.receive_json()
            ws_rest_2 = ws2.receive_json()
            assert ws_rest_1["type"] == "transcript"
            assert ws_rest_1["segment"]["seq_no"] == 2
            assert ws_rest_2["segment"]["speaker_name"] == "王昊然"

    # Confirm both messages are durably persisted in SQLite
    persisted = client.get(f"/api/meetings/{mid}/transcripts").json()
    assert len(persisted) == 2
    assert [p["speaker_name"] for p in persisted] == ["陈思琪", "王昊然"]


# ---------------------------------------------------------------------------
# 5. Round 2 Upgrades: Stats, Dialogue Text Import, Sample WAV & Auto-Translate
# ---------------------------------------------------------------------------
def test_transcript_stats_distribution_and_empty_meeting(client: TestClient) -> None:
    meeting = _create_meeting(client, title="发言人统计测试会议")
    mid = meeting["id"]

    # Nonexistent meeting returns 404
    assert client.get("/api/meetings/999999/transcripts/stats").status_code == 404

    # Empty meeting returns clean zeroed stats
    empty_stats = client.get(f"/api/meetings/{mid}/transcripts/stats").json()
    assert empty_stats == {
        "meeting_id": mid,
        "total_segments": 0,
        "total_duration_sec": 0.0,
        "total_chars": 0,
        "avg_confidence": 0.0,
        "languages": [],
        "speakers": [],
    }

    # Push segments with known durations and languages
    r = client.post(
        f"/api/meetings/{mid}/transcripts/realtime",
        json=[
            {
                "speaker_name": "林致远",
                "text": "大家好，今天同步整体产品架构与里程碑安排。",
                "start_time": 0.0,
                "end_time": 10.0,
                "language": "zh",
                "confidence": 0.98,
            },
            {
                "speaker_name": "陈思琪",
                "text": "混合检索与术语纠偏已经完成两轮压测，召回率超过百分之九十二，风险可控。",
                "start_time": 10.0,
                "end_time": 35.0,
                "language": "zh",
                "confidence": 0.96,
            },
            {
                "speaker_name": "陈思琪",
                "text": "Hybrid RAG and BM25 latency stayed well below SLA targets.",
                "start_time": 35.0,
                "end_time": 50.0,
                "language": "en",
                "confidence": 0.94,
            },
        ],
    )
    assert r.status_code == 200, r.text

    stats_resp = client.get(f"/api/meetings/{mid}/transcripts/stats")
    assert stats_resp.status_code == 200, stats_resp.text
    stats = stats_resp.json()

    assert stats["meeting_id"] == mid
    assert stats["total_segments"] == 3
    assert stats["total_duration_sec"] == pytest.approx(50.0, abs=0.05)
    assert stats["total_chars"] > 40
    assert stats["avg_confidence"] == pytest.approx(0.96, abs=0.01)

    # Languages sorted by count descending
    assert stats["languages"] == [
        {"language": "zh", "count": 2},
        {"language": "en", "count": 1},
    ]

    # Speakers sorted by duration_sec descending: 陈思琪 (40s = 0.8) before 林致远 (10s = 0.2)
    assert len(stats["speakers"]) == 2
    top_sp = stats["speakers"][0]
    sec_sp = stats["speakers"][1]
    assert top_sp["speaker_name"] == "陈思琪"
    assert top_sp["segment_count"] == 2
    assert top_sp["duration_sec"] == pytest.approx(40.0, abs=0.05)
    assert top_sp["duration_ratio"] == pytest.approx(0.8, abs=0.01)
    assert top_sp["words_per_min"] > 0
    assert top_sp["avg_confidence"] == pytest.approx(0.95, abs=0.01)

    assert sec_sp["speaker_name"] == "林致远"
    assert sec_sp["duration_sec"] == pytest.approx(10.0, abs=0.05)
    assert sec_sp["duration_ratio"] == pytest.approx(0.2, abs=0.01)
    assert (top_sp["duration_ratio"] + sec_sp["duration_ratio"]) == pytest.approx(1.0, abs=0.01)


def test_import_dialogue_text_formats_replace_and_ws_broadcast(client: TestClient) -> None:
    meeting = _create_meeting(client, title="批量文本稿导入测试")
    mid = meeting["id"]

    raw_dialogue = "\n".join(
        [
            "---",
            "[00:05] 张三：大家好，我们先核对分布式网关限流方案。",
            "[00:18 - 00:30] 李四: 压测显示峰值 QPS 达到两万时出现尾延迟抖动。",
            "王五：我负责周四前补充熔断降级压测报告。",
            "最后一段是不带说话人前缀的纯段落总结内容。",
            "",
        ]
    )

    with client.websocket_connect(f"/ws/meetings/{mid}/transcript") as ws:
        imp_resp = client.post(
            f"/api/meetings/{mid}/transcripts/import-text",
            json={
                "raw_text": raw_dialogue,
                "default_speaker": "记录员",
                "language": "zh",
                "replace_existing": False,
                "auto_translate": True,
            },
        )
        assert imp_resp.status_code == 200, imp_resp.text
        segs = imp_resp.json()
        assert len(segs) == 4

        assert segs[0]["speaker_name"] == "张三"
        assert segs[0]["start_time"] == 5.0
        assert segs[0]["end_time"] > 5.0
        assert segs[0]["source"] == "import"
        assert segs[0]["translated_text"]

        assert segs[1]["speaker_name"] == "李四"
        assert segs[1]["start_time"] == 18.0
        assert segs[1]["end_time"] == 30.0

        assert segs[2]["speaker_name"] == "王五"
        assert segs[2]["start_time"] >= 30.0

        assert segs[3]["speaker_name"] == "记录员"
        assert segs[3]["start_time"] >= segs[2]["end_time"]

        # Verify WebSocket listener received all 4 imported segments
        ws_received = [ws.receive_json() for _ in range(4)]
        assert all(m["type"] == "transcript" for m in ws_received)
        assert [m["segment"]["speaker_name"] for m in ws_received] == ["张三", "李四", "王五", "记录员"]

    # replace_existing=True overwrites previous segments and restarts seq_no at 1
    rep_resp = client.post(
        f"/api/meetings/{mid}/transcripts/import-text",
        json={
            "raw_text": "主持人：覆盖后的第一条发言。\n架构师：覆盖后的第二条发言。",
            "replace_existing": True,
        },
    )
    assert rep_resp.status_code == 200, rep_resp.text
    listed = client.get(f"/api/meetings/{mid}/transcripts").json()
    assert len(listed) == 2
    assert [s["seq_no"] for s in listed] == [1, 2]

    # Blank / divider-only text rejected with 400
    bad_resp = client.post(
        f"/api/meetings/{mid}/transcripts/import-text",
        json={"raw_text": "   \n---\n   "},
    )
    assert bad_resp.status_code == 400


def test_sample_audio_download_and_vad_roundtrip(client: TestClient) -> None:
    meeting = _create_meeting(client, title="高并发分布式网关架构评审会", scene_type="review")
    mid = meeting["id"]

    sample_resp = client.get(f"/api/meetings/{mid}/transcripts/sample-audio")
    assert sample_resp.status_code == 200
    assert "audio/wav" in sample_resp.headers["content-type"]
    assert "meeting_sample.wav" in sample_resp.headers["content-disposition"]
    wav_bytes = sample_resp.content
    assert wav_bytes[:4] == b"RIFF"

    # Real WAV metadata & 3-segment energy VAD verification
    meta = inspect_audio_bytes(wav_bytes, ".wav")
    assert meta.duration_sec == pytest.approx(6.0, abs=0.05)
    assert meta.sample_rate == 16000
    assert meta.channels == 1
    assert len(meta.energy_segments) == 3

    # The test tones contain no words. Retain energy measurements only.
    up_resp = client.post(
        f"/api/meetings/{mid}/transcripts/upload-audio",
        files={"file": ("meeting_sample.wav", wav_bytes, "audio/wav")},
        data={"replace_existing": "true"},
    )
    assert up_resp.status_code == 200, up_resp.text
    up_data = up_resp.json()
    assert up_data["engine"] == "local_energy_vad"
    assert up_data["energy_segment_count"] == 3
    assert up_data["audio_duration_sec"] == pytest.approx(6.0, abs=0.05)
    assert up_data["segment_count"] == 0 and up_data["segments"] == []


def test_realtime_and_ws_auto_translate_and_rich_scene_simulation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib as _importlib

    # 1. Chinese -> English auto_translate via REST & WebSocket
    zh_meeting = _create_meeting(client, title="架构评审同传测试", scene_type="review", language="zh")
    zh_mid = zh_meeting["id"]

    r_tr = client.post(
        f"/api/meetings/{zh_mid}/transcripts/realtime",
        json={
            "speaker_name": "架构师",
            "text": "大家好，我们决定本周五前完成分布式网关压测与术语纠偏验证。",
            "language": "zh",
            "auto_translate": True,
        },
    )
    assert r_tr.status_code == 200, r_tr.text
    seg_zh = r_tr.json()[0]
    assert seg_zh["translated_text"] and seg_zh["translated_text"].strip()

    with client.websocket_connect(f"/ws/meetings/{zh_mid}/transcript") as ws:
        ws.send_json(
            {
                "type": "transcript",
                "speaker_name": "安全负责人",
                "text": "所有待办事项和会议纪要均支持私有化部署。",
                "language": "zh",
                "auto_translate": True,
            }
        )
        ws_msg = ws.receive_json()
        assert ws_msg["type"] == "transcript"
        assert ws_msg["segment"]["translated_text"]

    # 2. Verify graceful fallback when llm_service import fails (must NEVER raise)
    orig_import = _importlib.import_module

    def _fail_llm_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "app.services.llm_service":
            raise ImportError("simulated missing llm_service")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr("app.services.transcription_service.importlib.import_module", _fail_llm_import)
    fb_tr = client.post(
        f"/api/meetings/{zh_mid}/transcripts/realtime",
        json={
            "speaker_name": "主持人",
            "text": "大家好，请检查离线降级与实时字幕功能。",
            "auto_translate": True,
        },
    )
    assert fb_tr.status_code == 200, fb_tr.text
    assert fb_tr.json()[0]["translated_text"]
    monkeypatch.undo()

    # 3. English meeting (EN -> ZH) simulation with review & classroom scenes
    en_meeting = _create_meeting(
        client,
        title="International Medical Imaging Seminar",
        scene_type="classroom",
        language="en",
    )
    en_sim = client.post(
        f"/api/meetings/{en_meeting['id']}/transcripts/simulate-stream",
        params={"auto_translate": "true"},
    )
    assert en_sim.status_code == 200, en_sim.text
    en_segs = en_sim.json()
    assert 3 <= len(en_segs) <= 5
    assert all(s["language"] == "en" for s in en_segs)
    assert all(s["translated_text"] for s in en_segs)

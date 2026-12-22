"""Speech transcription, realtime streaming, WebSocket captions, speaker stats, text import, sample audio & export router."""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, Union

import anyio
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import app.core.database as app_database
from app.core.config import get_bundled_demo_wavs_dir, settings, utc_now
from app.core.database import get_db
from app.core.web_origin import is_origin_allowed, local_allowed_ports
from app.models.entities import Meeting, TranscriptSegment
from app.schemas.api_schemas import (
    TranscriptSegmentCreate,
    TranscriptSegmentRead,
    TranscriptSegmentUpdate,
)
from app.services.transcription_service import (
    ALLOWED_AUDIO_EXTENSIONS,
    AUDIO_MEDIA_TYPES,
    AudioConflict,
    append_realtime_segments,
    batch_replace_speaker,
    compute_transcript_stats,
    export_transcripts_content,
    generate_sample_wav_bytes,
    get_meeting_or_none,
    get_uploads_dir,
    import_dialogue_text,
    list_meeting_transcripts,
    merge_segment_with_next,
    normalize_audio_extension,
    resolve_playable_audio_path,
    simulate_realtime_stream,
    transcribe_audio_snippet,
    transcribe_live_audio_chunk,
    transcribe_uploaded_audio,
    update_transcript_segment,
    ws_manager,
)

router = APIRouter(tags=["transcription"])

_UPLOAD_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks


class AudioUploadResponse(BaseModel):
    meeting_id: int
    audio_file_path: str
    audio_duration_sec: float
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    format: str
    engine: str
    status: str
    energy_segment_count: int
    replaced_existing: bool
    segment_count: int
    segments: list[TranscriptSegmentRead]
    message: str


class RealtimeSegmentInput(TranscriptSegmentCreate):
    auto_translate: bool = False


class RealtimeTranscriptBatch(BaseModel):
    segments: list[RealtimeSegmentInput] = Field(..., min_length=1)
    auto_translate: bool = False


RealtimePayload = Union[
    list[RealtimeSegmentInput],
    RealtimeTranscriptBatch,
    RealtimeSegmentInput,
]


class ImportDialogueTextRequest(BaseModel):
    raw_text: str = Field(..., min_length=1)
    default_speaker: str = "发言人"
    language: Optional[str] = None
    replace_existing: bool = False
    auto_translate: bool = False


class LanguageStatItem(BaseModel):
    language: str
    count: int


class SpeakerStatItem(BaseModel):
    speaker_name: str
    segment_count: int
    char_count: int
    duration_sec: float
    duration_ratio: float
    words_per_min: float
    avg_confidence: float


class TranscriptStatsResponse(BaseModel):
    meeting_id: int
    total_segments: int
    total_duration_sec: float
    total_chars: int
    avg_confidence: float
    languages: list[LanguageStatItem]
    speakers: list[SpeakerStatItem]


class LiveAudioChunkResponse(BaseModel):
    status: str
    engine: str
    segments: list[TranscriptSegmentRead]
    message: str
    duration_sec: float = 0.0


class AudioSnippetResponse(BaseModel):
    status: str
    engine: str
    text: str
    segments: list[dict[str, Any]] = Field(default_factory=list)
    message: str
    duration_sec: float = 0.0


class BatchSpeakerReplaceRequest(BaseModel):
    from_speaker: Optional[str] = None
    to_speaker: str = Field(..., min_length=1, max_length=120)
    participant_id: Optional[int] = None
    segment_ids: Optional[list[int]] = None


class BatchSpeakerReplaceResponse(BaseModel):
    updated_count: int
    segments: list[TranscriptSegmentRead]


def _require_meeting(db: Session, meeting_id: int) -> Meeting:
    meeting = get_meeting_or_none(db, meeting_id)
    if meeting is None:
        raise HTTPException(status_code=404, detail=f"未找到会议 ID={meeting_id}")
    return meeting


@contextmanager
def _open_ws_db(websocket: WebSocket) -> Generator[Session, None, None]:
    """Open a short-lived DB session per WebSocket operation (never held idle across socket lifetime)."""
    override = websocket.app.dependency_overrides.get(get_db)
    if override is not None:
        gen = override()
        db = next(gen)
        try:
            yield db
        finally:
            try:
                next(gen)
            except StopIteration:
                pass
            finally:
                gen.close()
        return

    db = app_database.SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 1. Audio Upload (Streaming + Max Size Guard), Sample WAV & Multi-tier ASR
# ---------------------------------------------------------------------------
@router.post(
    "/api/meetings/{meeting_id}/transcripts/upload-audio",
    response_model=AudioUploadResponse,
)
async def upload_audio_and_transcribe(
    meeting_id: int,
    file: UploadFile = File(...),
    language: Optional[str] = Form(default=None),
    speaker_hints: Optional[str] = Form(default=None),
    replace_existing: bool = Form(default=False),
    replace_audio: bool = Form(default=False),
    expected_audio: Optional[str] = Form(default=None),
    expected_asr_target: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
) -> AudioUploadResponse:
    def _check_meeting_exists() -> str | None:
        return _require_meeting(db, meeting_id).audio_file_path

    previous = await anyio.to_thread.run_sync(_check_meeting_exists)

    filename = file.filename or "recording.wav"
    ext = normalize_audio_extension(filename, file.content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的音频格式 '{ext}'，支持格式：{', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}",
        )

    if file.size == 0:
        raise HTTPException(status_code=400, detail="上传的音频文件为空")
    if previous and not replace_audio:
        raise HTTPException(status_code=409, detail="会议已有录音。请先确认替换，或新建会议。")
    if expected_audio and previous != expected_audio:
        raise HTTPException(status_code=409, detail="录音已更新，请刷新后重新确认。")
    max_bytes = max(1, int(settings.max_audio_upload_mb)) * 1024 * 1024
    uploads_dir = get_uploads_dir()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"meeting_{meeting_id}_{uuid.uuid4().hex[:12]}{ext}"
    target_path = uploads_dir / safe_name

    total_bytes = 0
    try:
        with target_path.open("wb") as out_fh:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    out_fh.close()
                    target_path.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=413,
                        detail=f"音频文件大小超过限制（最大允许 {settings.max_audio_upload_mb} MB）",
                    )
                await anyio.to_thread.run_sync(out_fh.write, chunk)
    except HTTPException:
        raise
    except Exception as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"保存上传音频失败：{exc}") from exc

    if total_bytes == 0:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="上传的音频文件为空")

    def _run_transcribe() -> dict[str, Any]:
        meeting = _require_meeting(db, meeting_id)
        if meeting.audio_file_path != previous:
            raise AudioConflict("上传期间录音已更新，请刷新后重试。")
        return transcribe_uploaded_audio(
            db=db,
            meeting=meeting,
            filename=filename,
            content_type=file.content_type,
            language=language,
            speaker_hints=speaker_hints,
            replace_existing=replace_existing,
            replace_audio=replace_audio,
            saved_audio_path=target_path,
            expected_asr_target=expected_asr_target,
        )

    try:
        result = await anyio.to_thread.run_sync(_run_transcribe)
    except AudioConflict as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        target_path.unlink(missing_ok=True)
        raise
    except Exception:
        target_path.unlink(missing_ok=True)
        raise

    await ws_manager.broadcast_segments(meeting_id, result["segments"], result["replaced_existing"])
    return AudioUploadResponse(**result)


@router.post(
    "/api/meetings/{meeting_id}/transcripts/live-chunk",
    response_model=LiveAudioChunkResponse,
)
async def upload_live_audio_chunk(
    meeting_id: int,
    file: UploadFile = File(...),
    speaker_name: str = Form(default="发言人"),
    language: Optional[str] = Form(default=None),
    auto_translate: bool = Form(default=True),
    offset_sec: Optional[float] = Form(default=None),
    db: Session = Depends(get_db),
) -> LiveAudioChunkResponse:
    """Recognize an incremental microphone audio chunk for near-realtime simultaneous interpretation."""
    await anyio.to_thread.run_sync(_require_meeting, db, meeting_id)
    filename = file.filename or "live_chunk.wav"
    ext = normalize_audio_extension(filename, file.content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"不支持的音频格式 '{ext}'")

    uploads_dir = get_uploads_dir()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = uploads_dir / f"tmp_live_{meeting_id}_{uuid.uuid4().hex[:12]}{ext}"
    max_chunk_bytes = 25 * 1024 * 1024
    total_bytes = 0
    try:
        with tmp_path.open("wb") as out_fh:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_chunk_bytes:
                    raise HTTPException(status_code=413, detail="实时音频分片超过 25 MB 上限")
                await anyio.to_thread.run_sync(out_fh.write, chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="上传的音频分片为空")

        def _run_chunk() -> dict[str, Any]:
            meeting = _require_meeting(db, meeting_id)
            return transcribe_live_audio_chunk(
                db=db,
                meeting=meeting,
                saved_chunk_path=tmp_path,
                filename=filename,
                content_type=file.content_type,
                speaker_name=speaker_name,
                language=language,
                auto_translate=auto_translate,
                offset_sec=offset_sec,
            )

        res = await anyio.to_thread.run_sync(_run_chunk)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)

    if res["segments"]:
        await ws_manager.broadcast_segments(meeting_id, res["segments"], False)
    return LiveAudioChunkResponse(**res)


@router.post("/api/asr/transcribe-snippet", response_model=AudioSnippetResponse)
async def transcribe_voice_snippet_api(
    file: UploadFile = File(...),
    language: Optional[str] = Form(default="zh"),
    db: Session = Depends(get_db),
) -> AudioSnippetResponse:
    """Standalone speech-to-text endpoint for Voice Q&A microphone input."""
    filename = file.filename or "voice_question.wav"
    ext = normalize_audio_extension(filename, file.content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"不支持的音频格式 '{ext}'")

    uploads_dir = get_uploads_dir()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = uploads_dir / f"tmp_qa_{uuid.uuid4().hex[:12]}{ext}"
    max_bytes = 25 * 1024 * 1024
    total_bytes = 0
    try:
        with tmp_path.open("wb") as out_fh:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise HTTPException(status_code=413, detail="语音片段超过 25 MB 上限")
                await anyio.to_thread.run_sync(out_fh.write, chunk)
        if total_bytes == 0:
            raise HTTPException(status_code=400, detail="上传的语音片段为空")

        res = await anyio.to_thread.run_sync(
            lambda: transcribe_audio_snippet(
                db=db,
                saved_chunk_path=tmp_path,
                filename=filename,
                content_type=file.content_type,
                language=language,
            )
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        tmp_path.unlink(missing_ok=True)

    return AudioSnippetResponse(**res)


class TtsSynthesizeRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2500)
    language: Optional[str] = Field(default="zh")
    voice: Optional[str] = Field(default=None)
    rate: Optional[str] = Field(default="+5%")


@router.post("/api/asr/tts")
async def synthesize_speech_tts(
    payload: TtsSynthesizeRequest,
    db: Session = Depends(get_db),
) -> Response:
    """High-quality neural TTS endpoint powered by edge-tts (returns MP3 audio bytes)."""
    cleaned = payload.text.replace("#", "").replace("*", "").replace("`", "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="待合成文本不能为空")
    try:
        import edge_tts  # type: ignore
    except ImportError as exc:
        raise HTTPException(status_code=503, detail="当前环境未安装 edge-tts，请使用浏览器内置语音播报") from exc

    from app.core.config import get_runtime_settings

    runtime = get_runtime_settings(db)
    lang = (payload.language or "zh").lower()
    default_voice = (
        "en-US-JennyNeural"
        if lang.startswith("en")
        else ("ja-JP-NanamiNeural" if lang.startswith("ja") else (runtime.get("tts_voice") or "zh-CN-XiaoxiaoNeural"))
    )
    voice = (payload.voice or "").strip() or default_voice
    rate = (payload.rate or "+5%").strip() or "+5%"

    audio_chunks: list[bytes] = []
    try:
        communicate = edge_tts.Communicate(cleaned[:1800], voice=voice, rate=rate)
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio_chunks.append(bytes(chunk["data"]))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"神经网络语音合成暂时不可用：{exc}") from exc

    audio_bytes = b"".join(audio_chunks)
    if not audio_bytes:
        raise HTTPException(status_code=502, detail="语音合成未返回音频数据")
    return Response(content=audio_bytes, media_type="audio/mpeg")


@router.post("/api/meetings/{meeting_id}/transcripts/retranscribe", response_model=AudioUploadResponse)
async def retranscribe_current_audio(
    meeting_id: int,
    replace_existing: bool = Query(default=False),
    expected_audio: Optional[str] = Form(default=None),
    expected_asr_target: Optional[str] = Form(default=None),
    expected_updated_at: Optional[datetime] = Form(default=None),
    db: Session = Depends(get_db),
) -> AudioUploadResponse:
    """Retry the recording attached to this meeting with the current ASR settings."""
    def _retry() -> dict[str, Any]:
        meeting = _require_meeting(db, meeting_id)
        if expected_audio and expected_audio != meeting.audio_file_path:
            raise AudioConflict("当前录音已变更，请刷新后重新确认。")
        if expected_updated_at is not None and expected_updated_at != meeting.updated_at:
            raise AudioConflict("确认期间会议内容已更改，原文字稿已保留，请刷新后重新确认。")
        path = resolve_playable_audio_path(meeting.audio_file_path)
        if path is None:
            raise HTTPException(status_code=404, detail="当前会议没有可用于识别的录音。")
        return transcribe_uploaded_audio(
            db, meeting, path.name, path, retry=True, replace_existing=replace_existing,
            expected_asr_target=expected_asr_target,
        )

    try:
        result = await anyio.to_thread.run_sync(_retry)
    except AudioConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await ws_manager.broadcast_segments(meeting_id, result["segments"], result["replaced_existing"])
    return AudioUploadResponse(**result)


@router.get("/api/meetings/{meeting_id}/transcripts/sample-audio")
async def download_sample_wav_audio(
    meeting_id: int,
    db: Session = Depends(get_db),
) -> Response:
    """Generate and return a real ~6s PCM-16 WAV audio sample with 3 voiced pulses for upload & VAD testing."""

    def _build_sample() -> bytes:
        _require_meeting(db, meeting_id)
        return generate_sample_wav_bytes(duration_sec=6.0, sample_rate=16000)

    wav_bytes = await anyio.to_thread.run_sync(_build_sample)
    return Response(
        content=wav_bytes,
        media_type="audio/wav",
        headers={
            "Content-Disposition": 'attachment; filename="meeting_sample.wav"',
        },
    )


# ---------------------------------------------------------------------------
# 2. Realtime Text / Speech Input, Batch Text Import & Stream Simulation
# ---------------------------------------------------------------------------
@router.post(
    "/api/meetings/{meeting_id}/transcripts/realtime",
    response_model=list[TranscriptSegmentRead],
)
async def push_realtime_transcripts(
    meeting_id: int,
    payload: RealtimePayload,
    auto_translate: bool = Query(default=False, description="是否自动同步双语翻译"),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentRead]:
    batch_auto_tr = auto_translate
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, RealtimeTranscriptBatch):
        items = payload.segments
        batch_auto_tr = batch_auto_tr or payload.auto_translate
    else:
        items = [payload]
        batch_auto_tr = batch_auto_tr or payload.auto_translate

    if not items:
        raise HTTPException(status_code=400, detail="实时转写内容不能为空")

    def _persist() -> list[TranscriptSegmentRead]:
        meeting = _require_meeting(db, meeting_id)
        return append_realtime_segments(
            db,
            meeting,
            items,
            default_source="realtime",
            auto_translate=batch_auto_tr,
        )

    created = await anyio.to_thread.run_sync(_persist)
    if not created:
        raise HTTPException(status_code=400, detail="没有有效的转写文本内容")

    await ws_manager.broadcast_segments(meeting_id, created)
    return created


@router.post(
    "/api/meetings/{meeting_id}/transcripts/import-text",
    response_model=list[TranscriptSegmentRead],
)
async def import_transcript_text(
    meeting_id: int,
    payload: ImportDialogueTextRequest,
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentRead]:
    """Parse multi-line dialogue text into timestamped segments, persist, and broadcast via WebSocket."""

    def _run_import() -> list[TranscriptSegmentRead]:
        meeting = _require_meeting(db, meeting_id)
        return import_dialogue_text(
            db=db,
            meeting=meeting,
            raw_text=payload.raw_text,
            default_speaker=payload.default_speaker,
            language=payload.language,
            replace_existing=payload.replace_existing,
            auto_translate=payload.auto_translate,
        )

    try:
        created = await anyio.to_thread.run_sync(_run_import)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await ws_manager.broadcast_segments(meeting_id, created, payload.replace_existing)
    return created


@router.post(
    "/api/meetings/{meeting_id}/transcripts/simulate-stream",
    response_model=list[TranscriptSegmentRead],
)
async def simulate_meeting_stream(
    meeting_id: int,
    auto_translate: bool = Query(default=False, description="是否顺带填充双语译文"),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentRead]:
    def _run_sim() -> list[TranscriptSegmentRead]:
        meeting = _require_meeting(db, meeting_id)
        return simulate_realtime_stream(db, meeting, auto_translate=auto_translate)

    created = await anyio.to_thread.run_sync(_run_sim)
    await ws_manager.broadcast_segments(meeting_id, created)
    return created


# ---------------------------------------------------------------------------
# 3. Speaker Stats, Transcript Query, Proofreading, Audio Playback & Export
# ---------------------------------------------------------------------------
@router.get(
    "/api/meetings/{meeting_id}/transcripts/stats",
    response_model=TranscriptStatsResponse,
)
def get_meeting_transcript_stats(
    meeting_id: int,
    db: Session = Depends(get_db),
) -> TranscriptStatsResponse:
    """Return speaker speaking-time distribution, speaking rate, confidence, and language stats."""
    _require_meeting(db, meeting_id)
    stats = compute_transcript_stats(db, meeting_id)
    return TranscriptStatsResponse(**stats)


@router.get(
    "/api/meetings/{meeting_id}/transcripts",
    response_model=list[TranscriptSegmentRead],
)
def get_meeting_transcripts(
    meeting_id: int,
    speaker: Optional[str] = Query(default=None, description="按说话人筛选"),
    q: Optional[str] = Query(default=None, description="关键词搜索"),
    keyword: Optional[str] = Query(default=None, description="关键词搜索（别名）"),
    source: Optional[str] = Query(default=None, description="按来源筛选"),
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentRead]:
    _require_meeting(db, meeting_id)
    effective_kw = q or keyword
    return list_meeting_transcripts(
        db=db,
        meeting_id=meeting_id,
        speaker=speaker,
        keyword=effective_kw,
        source=source,
    )


@router.get("/api/meetings/{meeting_id}/transcripts/export")
def export_meeting_transcripts(
    meeting_id: int,
    format: str = Query(default="srt", description="导出格式：srt | txt | json"),
    db: Session = Depends(get_db),
) -> Response:
    meeting = _require_meeting(db, meeting_id)
    segments = list_meeting_transcripts(db=db, meeting_id=meeting_id)
    try:
        content, media_type, filename = export_transcripts_content(meeting, segments, format)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.put(
    "/api/meetings/{meeting_id}/transcripts/{seg_id}",
    response_model=TranscriptSegmentRead,
)
def edit_transcript_segment(
    meeting_id: int,
    seg_id: int,
    payload: TranscriptSegmentUpdate,
    db: Session = Depends(get_db),
) -> TranscriptSegmentRead:
    meeting = _require_meeting(db, meeting_id)
    segment = (
        db.query(TranscriptSegment)
        .filter(
            TranscriptSegment.id == seg_id,
            TranscriptSegment.meeting_id == meeting_id,
        )
        .first()
    )
    if segment is None:
        raise HTTPException(
            status_code=404,
            detail=f"会议 ID={meeting_id} 下未找到转写片段 ID={seg_id}",
        )
    return update_transcript_segment(db, meeting, segment, payload)


@router.delete("/api/meetings/{meeting_id}/transcripts/{seg_id}")
def delete_transcript_segment(
    meeting_id: int,
    seg_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    meeting = _require_meeting(db, meeting_id)
    segment = (
        db.query(TranscriptSegment)
        .filter(
            TranscriptSegment.id == seg_id,
            TranscriptSegment.meeting_id == meeting_id,
        )
        .first()
    )
    if segment is None:
        raise HTTPException(
            status_code=404,
            detail=f"会议 ID={meeting_id} 下未找到转写片段 ID={seg_id}",
        )
    db.delete(segment)
    meeting.updated_at = utc_now()
    db.commit()
    return {"deleted": True, "id": seg_id, "meeting_id": meeting_id}


@router.post(
    "/api/meetings/{meeting_id}/transcripts/batch-speaker",
    response_model=BatchSpeakerReplaceResponse,
)
def batch_replace_meeting_speaker(
    meeting_id: int,
    payload: BatchSpeakerReplaceRequest,
    db: Session = Depends(get_db),
) -> BatchSpeakerReplaceResponse:
    meeting = _require_meeting(db, meeting_id)
    try:
        updated_count, segments = batch_replace_speaker(
            db=db,
            meeting=meeting,
            to_speaker=payload.to_speaker,
            from_speaker=payload.from_speaker,
            participant_id=payload.participant_id,
            segment_ids=payload.segment_ids,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return BatchSpeakerReplaceResponse(updated_count=updated_count, segments=segments)


@router.post(
    "/api/meetings/{meeting_id}/transcripts/{seg_id}/merge-next",
    response_model=list[TranscriptSegmentRead],
)
def merge_transcript_segment_next(
    meeting_id: int,
    seg_id: int,
    db: Session = Depends(get_db),
) -> list[TranscriptSegmentRead]:
    meeting = _require_meeting(db, meeting_id)
    try:
        return merge_segment_with_next(db=db, meeting=meeting, seg_id=seg_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/meetings/{meeting_id}/audio")
def get_meeting_audio(
    meeting_id: int,
    db: Session = Depends(get_db),
) -> FileResponse:
    meeting = _require_meeting(db, meeting_id)
    audio_path = resolve_playable_audio_path(meeting.audio_file_path)
    if audio_path is None:
        raise HTTPException(status_code=404, detail=f"会议 ID={meeting_id} 尚未上传录音文件")

    media_type = AUDIO_MEDIA_TYPES.get(audio_path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        path=str(audio_path),
        media_type=media_type,
        filename=audio_path.name,
        content_disposition_type="inline",
    )


# ---------------------------------------------------------------------------
# 4. WebSocket Realtime Captions, Short-Lived DB Sessions & Heartbeat
# ---------------------------------------------------------------------------
@router.websocket("/ws/meetings/{meeting_id}/transcript")
async def websocket_meeting_transcript(
    websocket: WebSocket,
    meeting_id: int,
) -> None:
    origin = websocket.headers.get("origin")
    if origin and not is_origin_allowed(
        origin,
        websocket.headers.get("host"),
        allowed_origins=settings.cors_origins,
        local_ports=local_allowed_ports(settings.backend_port, settings.frontend_port),
    ):
        await websocket.close(code=4403, reason="Origin not allowed")
        return

    def _meeting_exists() -> bool:
        with _open_ws_db(websocket) as db:
            return get_meeting_or_none(db, meeting_id) is not None

    exists = await anyio.to_thread.run_sync(_meeting_exists)
    if not exists:
        await websocket.close(code=4404, reason=f"Meeting {meeting_id} not found")
        return

    await ws_manager.connect(meeting_id, websocket)
    try:
        while True:
            packet = await websocket.receive()
            if packet.get("type") == "websocket.disconnect":
                break

            # Support full-duplex binary audio frames directly over WebSocket
            raw_bytes = packet.get("bytes")
            if raw_bytes is not None:
                if not raw_bytes or len(raw_bytes) > 25 * 1024 * 1024:
                    await websocket.send_json({"type": "error", "message": "音频帧为空或超过 25 MB 上限"})
                    continue

                def _process_ws_binary_audio(payload_bytes: bytes) -> dict[str, Any]:
                    uploads_dir = get_uploads_dir()
                    uploads_dir.mkdir(parents=True, exist_ok=True)
                    tmp_path = uploads_dir / f"tmp_ws_{meeting_id}_{uuid.uuid4().hex[:12]}.wav"
                    try:
                        tmp_path.write_bytes(payload_bytes)
                        with _open_ws_db(websocket) as db:
                            fresh_meeting = get_meeting_or_none(db, meeting_id)
                            if fresh_meeting is None:
                                return {"error": "missing_meeting"}
                            return transcribe_live_audio_chunk(
                                db=db,
                                meeting=fresh_meeting,
                                saved_chunk_path=tmp_path,
                                filename="ws_chunk.wav",
                                content_type="audio/wav",
                                speaker_name="现场发言",
                                language=fresh_meeting.language or "zh",
                                auto_translate=True,
                            )
                    finally:
                        tmp_path.unlink(missing_ok=True)

                res = await anyio.to_thread.run_sync(_process_ws_binary_audio, raw_bytes)
                if res.get("error") == "missing_meeting":
                    await websocket.send_json({"type": "error", "message": "会议不存在或已被删除"})
                    break
                if res.get("segments"):
                    await ws_manager.broadcast_segments(meeting_id, res["segments"], False)
                await websocket.send_json(
                    {
                        "type": "audio_ack",
                        "meeting_id": meeting_id,
                        "engine": res.get("engine"),
                        "status": res.get("status"),
                        "segment_count": res.get("segment_count", 0),
                        "message": res.get("message", ""),
                    }
                )
                continue

            raw_text = packet.get("text")
            if raw_text is None:
                continue
            try:
                message = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "消息格式必须为合法 JSON"})
                continue

            if not isinstance(message, dict):
                await websocket.send_json({"type": "error", "message": "消息体必须为 JSON 对象"})
                continue

            msg_type = str(message.get("type") or "").strip().lower()

            if msg_type == "ping":
                await websocket.send_json(
                    {"type": "pong", "meeting_id": meeting_id, "timestamp": utc_now().isoformat()}
                )
                continue

            if msg_type == "audio_chunk":
                b64_data = str(message.get("audio_base64") or "").strip()
                if not b64_data:
                    await websocket.send_json({"type": "error", "message": "audio_base64 不能为空"})
                    continue
                try:
                    decoded_audio = base64.b64decode(b64_data)
                except Exception:
                    await websocket.send_json({"type": "error", "message": "audio_base64 解码失败"})
                    continue
                ext = normalize_audio_extension(str(message.get("filename") or "ws_chunk.wav"), None)
                if ext not in ALLOWED_AUDIO_EXTENSIONS:
                    ext = ".wav"

                def _process_ws_b64_audio() -> dict[str, Any]:
                    uploads_dir = get_uploads_dir()
                    uploads_dir.mkdir(parents=True, exist_ok=True)
                    tmp_path = uploads_dir / f"tmp_ws_{meeting_id}_{uuid.uuid4().hex[:12]}{ext}"
                    try:
                        tmp_path.write_bytes(decoded_audio)
                        with _open_ws_db(websocket) as db:
                            fresh_meeting = get_meeting_or_none(db, meeting_id)
                            if fresh_meeting is None:
                                return {"error": "missing_meeting"}
                            return transcribe_live_audio_chunk(
                                db=db,
                                meeting=fresh_meeting,
                                saved_chunk_path=tmp_path,
                                filename=f"ws_chunk{ext}",
                                content_type=None,
                                speaker_name=str(message.get("speaker_name") or "现场发言"),
                                language=str(message.get("language") or fresh_meeting.language or "zh"),
                                auto_translate=bool(message.get("auto_translate", True)),
                                offset_sec=message.get("offset_sec"),
                            )
                    finally:
                        tmp_path.unlink(missing_ok=True)

                res = await anyio.to_thread.run_sync(_process_ws_b64_audio)
                if res.get("error") == "missing_meeting":
                    await websocket.send_json({"type": "error", "message": "会议不存在或已被删除"})
                    break
                if res.get("segments"):
                    await ws_manager.broadcast_segments(meeting_id, res["segments"], False)
                await websocket.send_json(
                    {
                        "type": "audio_ack",
                        "meeting_id": meeting_id,
                        "engine": res.get("engine"),
                        "status": res.get("status"),
                        "segment_count": res.get("segment_count", 0),
                        "message": res.get("message", ""),
                    }
                )
                continue

            if msg_type == "transcript":
                text_val = str(message.get("text") or "").strip()
                if not text_val:
                    await websocket.send_json({"type": "error", "message": "转写文本 text 不能为空"})
                    continue

                def _persist_ws_segment() -> tuple[Optional[list[TranscriptSegmentRead]], Optional[str]]:
                    with _open_ws_db(websocket) as db:
                        fresh_meeting = get_meeting_or_none(db, meeting_id)
                        if fresh_meeting is None:
                            return None, "missing_meeting"
                        try:
                            auto_tr = bool(message.get("auto_translate", False))
                            seg_input = RealtimeSegmentInput(
                                speaker_name=str(message.get("speaker_name") or "发言人"),
                                participant_id=message.get("participant_id"),
                                start_time=message.get("start_time"),
                                end_time=message.get("end_time"),
                                text=text_val,
                                translated_text=message.get("translated_text"),
                                language=str(message.get("language") or fresh_meeting.language or "zh"),
                                confidence=float(message.get("confidence", 0.96)),
                                source=str(message.get("source") or "websocket"),
                                auto_translate=auto_tr,
                            )
                            created_segs = append_realtime_segments(
                                db,
                                fresh_meeting,
                                [seg_input],
                                default_source="websocket",
                                auto_translate=auto_tr,
                            )
                            return created_segs, None
                        except Exception as exc:
                            db.rollback()
                            return None, f"写入失败：{exc}"

                created, err_msg = await anyio.to_thread.run_sync(_persist_ws_segment)
                if err_msg == "missing_meeting":
                    await websocket.send_json({"type": "error", "message": "会议不存在或已被删除"})
                    break
                if err_msg is not None:
                    await websocket.send_json({"type": "error", "message": err_msg})
                    continue
                if created:
                    await ws_manager.broadcast_segments(meeting_id, created)
                continue

            await websocket.send_json(
                {"type": "error", "message": f"未知消息类型: {msg_type or '<empty>'}"}
            )
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(meeting_id, websocket)

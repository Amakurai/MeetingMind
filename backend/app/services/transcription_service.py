"""Audio parsing, energy-based VAD segmentation, multi-tier ASR, WebSocket broadcast, stats, import, and export."""

from __future__ import annotations

import importlib
import io
import json
import logging
import math
import re
import struct
import wave
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from fastapi import WebSocket
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

import app.core.config as app_config
from app.core.config import get_runtime_settings, utc_now
from app.services.asr_service import recognition_target, recognize
from app.models.entities import (
    GlossaryTerm,
    Meeting,
    MeetingParticipant,
    Participant,
    TranscriptSegment,
)
from app.schemas.api_schemas import (
    TranscriptSegmentCreate,
    TranscriptSegmentRead,
    TranscriptSegmentUpdate,
)

logger = logging.getLogger("meetingmind.transcription")

ALLOWED_AUDIO_EXTENSIONS: set[str] = {
    ".wav",
    ".mp3",
    ".m4a",
    ".ogg",
    ".webm",
    ".flac",
    ".aac",
    ".opus",
}

AUDIO_MEDIA_TYPES: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
}

CONTENT_TYPE_TO_EXT: dict[str, str] = {
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/flac": ".flac",
    "audio/x-flac": ".flac",
    "audio/aac": ".aac",
    "audio/opus": ".opus",
}


from app.services.audio_io import (
    AudioMetadata,
    _estimate_mp3_metadata,
    _parse_flac_metadata,
    _pcm_window_rms,
    _segment_wav_energy,
    generate_sample_wav_bytes,
    inspect_audio_bytes,
    inspect_audio_file,
    normalize_audio_extension,
)
from app.services.simulation_scripts import (
    BUILTIN_EN_ZH_FALLBACK as _BUILTIN_EN_ZH_FALLBACK,
    BUILTIN_ZH_EN_FALLBACK as _BUILTIN_ZH_EN_FALLBACK,
    SIMULATE_SCRIPTS_EN as _SIMULATE_SCRIPTS_EN,
    SIMULATE_SCRIPTS_ZH as _SIMULATE_SCRIPTS_ZH,
)


# ---------------------------------------------------------------------------
# WebSocket Connection Manager
# ---------------------------------------------------------------------------
class TranscriptConnectionManager:
    """In-memory WebSocket connection registry partitioned by meeting_id."""

    def __init__(self) -> None:
        self._connections: dict[int, set[WebSocket]] = {}

    async def connect(self, meeting_id: int, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.setdefault(meeting_id, set()).add(websocket)

    def disconnect(self, meeting_id: int, websocket: WebSocket) -> None:
        conns = self._connections.get(meeting_id)
        if not conns:
            return
        conns.discard(websocket)
        if not conns:
            self._connections.pop(meeting_id, None)

    def active_count(self, meeting_id: int) -> int:
        return len(self._connections.get(meeting_id, set()))

    async def broadcast_json(self, meeting_id: int, payload: dict[str, Any]) -> int:
        """Broadcast a JSON message to all live WebSocket clients subscribed to a meeting."""
        conns = list(self._connections.get(meeting_id, set()))
        if not conns:
            return 0
        sent = 0
        stale: list[WebSocket] = []
        for ws in conns:
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.disconnect(meeting_id, ws)
        return sent

    async def broadcast_segments(
        self, meeting_id: int, segments: list[TranscriptSegmentRead], replaced_existing: bool = False
    ) -> int:
        """Tell other clients to discard old rows only once, on a successful replacement."""
        total = 0
        for index, seg in enumerate(segments):
            total += await self.broadcast_json(
                meeting_id,
                {
                    "type": "transcript",
                    "meeting_id": meeting_id,
                    "replace_existing": replaced_existing and index == 0,
                    "segment": seg.model_dump(mode="json"),
                },
            )
        return total


ws_manager = TranscriptConnectionManager()


# ---------------------------------------------------------------------------
# Internal Helpers: Scene Detection, Participants, Safe Translation & Paths
# ---------------------------------------------------------------------------
def get_meeting_or_none(db: Session, meeting_id: int) -> Optional[Meeting]:
    return (
        db.query(Meeting)
        .options(
            joinedload(Meeting.host),
            joinedload(Meeting.participant_links).joinedload(MeetingParticipant.participant),
        )
        .filter(Meeting.id == meeting_id)
        .first()
    )


def _resolve_scene_key(meeting: Meeting) -> str:
    """Resolve effective scene bucket among meeting / classroom / interview / review."""
    raw_scene = (meeting.scene_type or "meeting").strip().lower()
    if raw_scene in {"review", "tech_review", "architecture_review", "design_review"}:
        return "review"
    if raw_scene in {"classroom", "lecture", "seminar"}:
        return "classroom"
    if raw_scene in {"interview", "hiring", "customer_interview"}:
        return "interview"
    title_lower = (meeting.title or "").lower()
    if any(k in title_lower for k in ("评审", "架构评审", "网关", "rfc", "design review", "architecture review")):
        return "review"
    return "meeting"


def _split_csv_hints(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,，;；、\n]+", raw)
    seen: set[str] = set()
    result: list[str] = []
    for item in parts:
        cleaned = item.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            result.append(cleaned)
    return result


def _build_participant_lookup(db: Session, meeting: Meeting) -> dict[str, Participant]:
    """Build case-insensitive name & alias lookup table prioritizing meeting participants."""
    lookup: dict[str, Participant] = {}
    all_participants = db.query(Participant).all()

    def _register(p: Participant, overwrite: bool = False) -> None:
        keys = [p.name] + _split_csv_hints(p.aliases)
        for key in keys:
            k = key.strip().lower()
            if k and (overwrite or k not in lookup):
                lookup[k] = p

    for p in all_participants:
        _register(p, overwrite=False)
    for link in meeting.participant_links:
        if link.participant:
            _register(link.participant, overwrite=True)
    if meeting.host:
        _register(meeting.host, overwrite=True)
    return lookup


def resolve_participant_id(
    db: Session,
    meeting: Meeting,
    speaker_name: Optional[str],
    explicit_participant_id: Optional[int] = None,
    lookup: Optional[dict[str, Participant]] = None,
) -> Optional[int]:
    if explicit_participant_id is not None:
        return explicit_participant_id
    if not speaker_name:
        return None
    table = lookup if lookup is not None else _build_participant_lookup(db, meeting)
    matched = table.get(speaker_name.strip().lower())
    return matched.id if matched else None


def _get_meeting_speakers(meeting: Meeting, speaker_hints: Optional[str] = None) -> list[str]:
    """Assemble ordered speaker names from hints, meeting participants, or scene defaults."""
    speakers: list[str] = []
    seen: set[str] = set()

    def _add(name: Optional[str]) -> None:
        if not name:
            return
        cleaned = name.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            speakers.append(cleaned)

    for hint in _split_csv_hints(speaker_hints):
        _add(hint)

    if meeting.host:
        _add(meeting.host.name)

    for link in meeting.participant_links:
        if link.participant:
            _add(link.participant.name)

    if not speakers:
        scene = _resolve_scene_key(meeting)
        is_en = (meeting.language or "zh").strip().lower().startswith("en")
        if scene == "classroom":
            speakers = ["Lecturer", "Assistant", "Attendee"] if is_en else ["主讲人", "助教", "参会成员"]
        elif scene == "interview":
            speakers = ["Interviewer", "Guest"] if is_en else ["访谈主持", "企业客户代表"]
        elif scene == "review":
            speakers = ["Review Chair", "Staff Architect", "Security Lead"] if is_en else ["架构评审主持", "首席架构师", "安全负责人"]
        else:
            speakers = ["Host", "Tech Lead", "Product Manager"] if is_en else ["主持人", "技术负责人", "产品经理"]
    return speakers


def get_uploads_dir() -> Path:
    """Resolve uploads directory dynamically so frozen EXE & test overrides always take effect."""
    return app_config.UPLOADS_DIR


def resolve_audio_file_path(stored_path: Optional[str]) -> Optional[Path]:
    """Resolve stored audio path robustly across absolute, backend-relative, user-uploads, or bundled demo paths."""
    if not stored_path:
        return None
    candidate = Path(stored_path)
    if candidate.is_absolute() and candidate.is_file():
        return candidate
    rel_backend = app_config.BACKEND_DIR / stored_path
    if rel_backend.is_file():
        return rel_backend
    rel_uploads = get_uploads_dir() / candidate.name
    if rel_uploads.is_file():
        return rel_uploads
    bundled_demo = app_config.get_bundled_demo_wavs_dir() / candidate.name
    if bundled_demo.is_file():
        return bundled_demo
    return None


def resolve_playable_audio_path(stored_path: Optional[str]) -> Optional[Path]:
    """Resolve a recording for playback/retry only when it lives inside a managed audio root.

    The stored path comes from the database, so a stale or tampered row must never
    turn the audio endpoint into an arbitrary local-file reader.
    """
    path = resolve_audio_file_path(stored_path)
    if path is None:
        return None
    try:
        resolved = path.resolve()
        roots = (
            get_uploads_dir().resolve(),
            app_config.get_bundled_demo_wavs_dir().resolve(),
        )
        if resolved.is_file() and any(resolved.is_relative_to(root) for root in roots):
            return resolved
    except (OSError, ValueError):
        return None
    return None


def cleanup_uploaded_audio_file(stored_path: Optional[str], meeting_id: Optional[int] = None) -> bool:
    """Safely remove an orphaned uploaded `meeting_*` audio file inside UPLOADS_DIR.

    Never deletes shared `demo_*.wav` assets or any file outside the configured uploads directory.
    When `meeting_id` is given, also require the ``meeting_<id>_`` filename prefix so a
    mis-pointed row cannot delete another meeting's recording.
    """
    if not stored_path:
        return False
    try:
        # Playback may locate a relocated recording by name. Deletion must never
        # guess that another file with the same name belongs to this meeting.
        path = Path(stored_path)
        if not path.is_absolute():
            path = get_uploads_dir() / path if path.parent == Path(".") else app_config.BACKEND_DIR / path
        if (not path.name.startswith("meeting_")
                or (meeting_id is not None and not path.name.startswith(f"meeting_{meeting_id}_"))
                or path.parent.resolve() != get_uploads_dir().resolve()
                or path.is_symlink() or not path.is_file()):
            return False
        path.unlink()
        return True
    except (OSError, ValueError):
        return False


def _estimate_utterance_duration(text: str, language: str = "zh") -> float:
    """Estimate natural spoken duration in seconds for realtime text segments."""
    clean = text.strip()
    if not clean:
        return 2.0
    if (language or "zh").lower().startswith("en"):
        words = max(1, len(clean.split()))
        return round(max(2.0, min(45.0, words / 2.6 + 0.8)), 2)
    chars = len(clean)
    return round(max(2.0, min(45.0, chars / 4.2 + 0.8)), 2)


def _safe_auto_translate_text(
    db: Session,
    meeting: Meeting,
    text: str,
    source_language: str,
) -> Optional[str]:
    """Safely translate a realtime utterance via llm_service or built-in bilingual glossary fallback."""
    clean = (text or "").strip()
    if not clean:
        return None

    src_lang = (source_language or meeting.language or "zh").strip().lower()
    tgt_lang = (meeting.target_language or ("zh" if src_lang.startswith("en") else "en")).strip().lower()
    if tgt_lang == src_lang:
        tgt_lang = "zh" if src_lang.startswith("en") else "en"

    # Load scoped glossary terms for consistent domain translations
    glossary_dicts: list[dict[str, Any]] = []
    try:
        q = db.query(GlossaryTerm)
        if meeting.organization_id is not None:
            q = q.filter(
                (GlossaryTerm.organization_id == meeting.organization_id)
                | (GlossaryTerm.organization_id.is_(None))
            )
        rows = q.limit(60).all()
        glossary_dicts = [
            {
                "source_term": g.source_term,
                "target_term": g.target_term,
                "aliases": g.aliases,
            }
            for g in rows
        ]
    except Exception:
        glossary_dicts = []

    # Primary path: delegate safely to app.services.llm_service.llm_service (works online & offline)
    try:
        llm_mod = importlib.import_module("app.services.llm_service")
        svc = getattr(llm_mod, "llm_service", None)
        if svc is not None and hasattr(svc, "translate_text"):
            translated = svc.translate_text(
                db=db,
                content=clean,
                source_language=src_lang,
                target_language=tgt_lang,
                glossary_terms=glossary_dicts,
                polish=True,
            )
            if translated and str(translated).strip():
                return str(translated).strip()
    except Exception as exc:
        logger.debug("llm_service auto-translate unavailable (%s); using built-in glossary fallback.", exc)

    # Lightweight built-in fallback (zero external dependencies)
    out = clean
    to_en = tgt_lang.startswith("en")
    for g in glossary_dicts:
        src_t = (g.get("source_term") or "").strip()
        tgt_t = (g.get("target_term") or "").strip()
        if not src_t or not tgt_t:
            continue
        if to_en and tgt_t in out:
            out = out.replace(tgt_t, src_t)
        elif not to_en and src_t.lower() in out.lower():
            out = re.sub(re.escape(src_t), f"{src_t}（{tgt_t}）", out, flags=re.IGNORECASE)

    phrase_map = _BUILTIN_ZH_EN_FALLBACK if to_en else _BUILTIN_EN_ZH_FALLBACK
    for k, v in phrase_map:
        if to_en:
            if k in out:
                out = out.replace(k, f" {v} ")
        else:
            if k.lower() in out.lower():
                out = re.sub(re.escape(k), v, out, flags=re.IGNORECASE)

    out = re.sub(r"\s{2,}", " ", out).strip()
    return "[词表参考] " + out if out != clean else "[未翻译，保留原文] " + clean


# ---------------------------------------------------------------------------
# Dialogue Text Parser for Batch Import
# ---------------------------------------------------------------------------
_TS_RANGE_LINE_RE = re.compile(
    r"^\s*[\[\(]?\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*[-–~]\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*[\]\)]?\s*(.+?)\s*$"
)
_TS_SINGLE_LINE_RE = re.compile(
    r"^\s*[\[\(]?\s*(\d{1,2}:\d{2}(?::\d{2})?)\s*[\]\)]?\s+(.+?)\s*$"
)
_SPEAKER_COLON_RE = re.compile(r"^([^\s:：\[\]\(\)]{1,30}(?:\s+[^\s:：\[\]\(\)]{1,18})?)\s*[:：]\s*(.+)$")


def _parse_clock_to_seconds(clock_str: str) -> float:
    parts = [int(p) for p in clock_str.strip().split(":")]
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    if len(parts) == 3:
        return float(parts[0] * 3600 + parts[1] * 60 + parts[2])
    return 0.0


def _split_speaker_and_text(body: str, default_speaker: str) -> tuple[str, str]:
    match = _SPEAKER_COLON_RE.match(body.strip())
    if match:
        candidate = match.group(1).strip()
        rest = match.group(2).strip()
        low = candidate.lower()
        # Guard against URLs, bare numbers, or metadata lines misread as speakers
        if (
            rest
            and not low.startswith(("http", "https", "ftp", "www"))
            and not candidate.isdigit()
        ):
            return candidate, rest
    return default_speaker, body.strip()


def parse_dialogue_text(
    raw_text: str,
    default_speaker: str = "发言人",
    language: str = "zh",
) -> list[TranscriptSegmentCreate]:
    """Parse multi-line transcript text supporting `[MM:SS] Speaker: text`, `Speaker: text`, or plain paragraphs."""
    fallback_speaker = (default_speaker or "发言人").strip() or "发言人"
    parsed_entries: list[dict[str, Any]] = []

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Skip purely decorative dividers like "---" or "==="
        if re.fullmatch(r"[-=_*·•\s]{3,}", line):
            continue

        start_t: Optional[float] = None
        end_t: Optional[float] = None
        remainder = line

        m_range = _TS_RANGE_LINE_RE.match(line)
        if m_range:
            start_t = _parse_clock_to_seconds(m_range.group(1))
            end_t = _parse_clock_to_seconds(m_range.group(2))
            if end_t <= start_t:
                end_t = None
            remainder = m_range.group(3)
        else:
            m_single = _TS_SINGLE_LINE_RE.match(line)
            if m_single:
                start_t = _parse_clock_to_seconds(m_single.group(1))
                remainder = m_single.group(2)

        speaker, text_body = _split_speaker_and_text(remainder, fallback_speaker)
        if not text_body:
            continue

        parsed_entries.append(
            {
                "speaker_name": speaker,
                "text": text_body,
                "start_time": start_t,
                "end_time": end_t,
            }
        )

    # Infer missing end_time smoothly when the next line carries an explicit start_time
    items: list[TranscriptSegmentCreate] = []
    for idx, entry in enumerate(parsed_entries):
        start_t = entry["start_time"]
        end_t = entry["end_time"]
        if start_t is not None and end_t is None:
            est_dur = _estimate_utterance_duration(entry["text"], language)
            next_start = parsed_entries[idx + 1]["start_time"] if idx + 1 < len(parsed_entries) else None
            if next_start is not None and next_start > start_t + 0.5:
                end_t = round(min(start_t + est_dur, next_start - 0.2), 2)
                if end_t <= start_t:
                    end_t = round(start_t + 0.5, 2)
            else:
                end_t = round(start_t + est_dur, 2)

        items.append(
            TranscriptSegmentCreate(
                speaker_name=entry["speaker_name"],
                text=entry["text"],
                start_time=start_t,
                end_time=end_t,
                language=language,
                confidence=0.96,
                source="import",
            )
        )
    return items


# ---------------------------------------------------------------------------
# Service Functions Called by Routers
# ---------------------------------------------------------------------------
class AudioConflict(Exception):
    """The requested upload would replace another recording or a newer edit."""


def _decoded_replacement_duration(audio_path: Path, ext: str) -> float:
    """Require real samples before discarding a recording. Estimates are for display only."""
    if ext == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wav:
                frames = remaining = wav.getnframes()
                frame_bytes = wav.getnchannels() * wav.getsampwidth()
                if not frames or not wav.getframerate() or wav.getsampwidth() not in {1, 2, 3, 4}:
                    raise ValueError("Invalid PCM stream")
                while remaining:
                    count = min(remaining, max(1, 65536 // frame_bytes))
                    if len(wav.readframes(count)) != count * frame_bytes:
                        raise ValueError("Truncated PCM stream")
                    remaining -= count
                return frames / wav.getframerate()
        except wave.Error:
            # Non-PCM WAV needs a codec, just like the compressed formats below.
            pass

    import av  # Optional in the lightweight build.

    demuxer = {".m4a": "mov", ".webm": "matroska", ".opus": "ogg"}.get(ext, ext[1:])
    duration = 0.0
    with av.open(str(audio_path), format=demuxer, options={"err_detect": "explode"}) as container:
        # A truncated container can advertise an audio stream without a decoder.
        if not container.streams.audio or container.streams.audio[0].codec_context is None:
            raise ValueError("No decodable audio stream")
        stream = container.streams.audio[0]
        declared = 0.0
        if stream.duration and stream.time_base:
            declared = float(stream.duration * stream.time_base)
        elif len(container.streams) == 1 and container.duration:
            declared = container.duration / av.time_base
        for packet in container.demux(audio=0):
            if packet.is_corrupt:
                raise ValueError("Corrupt audio packet")
            for frame in packet.decode():
                if frame.is_corrupt or not frame.sample_rate:
                    raise ValueError("Corrupt audio frame")
                duration += frame.samples / frame.sample_rate
    if duration <= 0:
        raise ValueError("No audio samples")
    # Decoders may silently stop at a short final packet. Allow codec padding
    # and timing drift. Raw ADTS only has a bitrate estimate, not a timeline.
    if ext != ".aac" and declared - duration > max(0.1, declared * 0.02):
        raise ValueError("Incomplete audio stream")
    return duration


def transcribe_uploaded_audio(
    db: Session,
    meeting: Meeting,
    filename: str,
    saved_audio_path: Path,
    content_type: Optional[str] = None,
    language: Optional[str] = None,
    speaker_hints: Optional[str] = None,
    replace_existing: bool = False,
    replace_audio: bool = False,
    retry: bool = False,
    expected_asr_target: str | None = None,
) -> dict[str, Any]:
    """Inspect a staged file or retry the current recording without duplicating it."""
    ext = normalize_audio_extension(filename, content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise ValueError("不支持的音频格式")
    audio_path = saved_audio_path.resolve()
    if not audio_path.is_file() or not audio_path.stat().st_size:
        raise ValueError("录音文件为空或已移动")

    meeting_id, previous, version = meeting.id, meeting.audio_file_path, meeting.updated_at
    if previous and not retry and not replace_audio:
        raise AudioConflict("会议已有录音，请先确认是否替换，或新建会议保存这段录音。")
    existing = db.query(TranscriptSegment).filter(TranscriptSegment.meeting_id == meeting_id)
    if retry and not replace_existing and existing.with_entities(TranscriptSegment.id).first():
        raise AudioConflict("已有文字稿。重新识别不会追加发言，请确认是否替换原稿及人工校对内容。")
    lang = (language or meeting.language or "zh").strip()
    runtime = get_runtime_settings(db)
    if expected_asr_target is not None and recognition_target(runtime) != expected_asr_target:
        raise AudioConflict("语音识别模式或地址已变化。未发送录音，请核对更新后的设置再重试。")
    replacing_audio = bool(previous and not retry)
    metadata = inspect_audio_file(audio_path, ext)
    if replacing_audio:
        try:
            metadata.duration_sec = _decoded_replacement_duration(audio_path, ext)
        except Exception as exc:
            logger.warning("Replacement audio verification failed: %s", type(exc).__name__)
            raise AudioConflict(
                "无法完整解码新录音，可能是文件损坏或缺少解码器。原录音和文字稿已保留，请检查文件或转为 PCM WAV 后重试。"
            ) from exc
    result = recognize(audio_path, AUDIO_MEDIA_TYPES[ext], lang, metadata.duration_sec, runtime)
    if replacing_audio and result.status in {"unavailable", "no_speech"}:
        raise AudioConflict(f"{result.detail} 原录音和文字稿已保留，新录音未替换。")

    audio_file_path = previous if retry else audio_path.as_posix()
    duration = round(result.duration or metadata.duration_sec, 3)
    created: list[TranscriptSegment] = []
    replaced = bool(replace_existing and result.segments)
    if not retry or result.segments:
        # Recognition can be slow. Reserve the write only after it finishes.
        # An intervening upload/edit must win over this stale response.
        updated = db.query(Meeting).filter(
            Meeting.id == meeting_id,
            Meeting.updated_at == version,
            Meeting.audio_file_path == previous,
        ).update({
            Meeting.audio_file_path: audio_file_path,
            Meeting.audio_duration_sec: duration,
            Meeting.updated_at: utc_now(),
        }, synchronize_session="fetch")
        if not updated:
            db.rollback()
            raise AudioConflict("处理期间会议内容已更改，请刷新后重试。原有内容未被覆盖。")
        if result.segments:
            if replaced:
                existing.delete(synchronize_session=False)
                first = 1
            else:
                first = int(existing.with_entities(func.max(TranscriptSegment.seq_no)).scalar() or 0) + 1

            # Use provider-supplied speaker diarization when available (e.g. Doubao ASR);
            # otherwise only a single explicitly supplied speaker hint is attributed.
            hints = _split_csv_hints(speaker_hints)
            default_speaker = hints[0] if len(hints) == 1 else "未标注"
            default_pid = resolve_participant_id(db, meeting, default_speaker) if len(hints) == 1 else None
            diarized_map: dict[str, tuple[str, Optional[int]]] = {}
            created = []
            for index, raw_segment in enumerate(result.segments):
                seg_data = dict(raw_segment)
                detected_speaker = str(seg_data.pop("speaker_name", "") or "").strip()
                if detected_speaker:
                    if detected_speaker not in diarized_map:
                        hint_idx = len(diarized_map)
                        mapped_name = hints[hint_idx] if hint_idx < len(hints) else detected_speaker
                        diarized_map[detected_speaker] = (
                            mapped_name,
                            resolve_participant_id(db, meeting, mapped_name),
                        )
                    seg_speaker, seg_pid = diarized_map[detected_speaker]
                else:
                    seg_speaker, seg_pid = default_speaker, default_pid
                created.append(
                    TranscriptSegment(
                        meeting_id=meeting_id,
                        seq_no=first + index,
                        speaker_name=seg_speaker,
                        participant_id=seg_pid,
                        source="whisper",
                        **seg_data,
                    )
                )
            db.add_all(created)
            db.flush()

    # Validate while rollback and removal of the staged file are still safe.
    segments = [TranscriptSegmentRead.model_validate(seg) for seg in created]
    response = {
        "meeting_id": meeting_id,
        "audio_file_path": audio_file_path,
        "audio_duration_sec": duration,
        "sample_rate": metadata.sample_rate,
        "channels": metadata.channels,
        "format": metadata.format,
        "engine": result.engine,
        "status": result.status,
        "energy_segment_count": len(metadata.energy_segments),
        "segment_count": len(segments),
        "segments": segments,
        "replaced_existing": replaced,
        "message": ("已保留当前录音。" if retry else "录音已保存。") + result.detail,
    }
    db.commit()
    if not retry and previous and previous != audio_file_path:
        cleanup_uploaded_audio_file(previous, meeting_id=meeting_id)
    return response


def append_realtime_segments(
    db: Session,
    meeting: Meeting,
    items: list[TranscriptSegmentCreate],
    default_source: str = "realtime",
    auto_translate: bool = False,
) -> list[TranscriptSegmentRead]:
    """Append realtime transcript segments with auto-incremented seq_no, timestamps, and optional translation."""
    if not items:
        return []

    last_row = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.desc(), TranscriptSegment.id.desc())
        .first()
    )
    next_seq = (last_row.seq_no + 1) if last_row else 1
    cursor_time = float(last_row.end_time) if last_row else 0.0

    lookup = _build_participant_lookup(db, meeting)
    created: list[TranscriptSegment] = []

    for item in items:
        text_clean = item.text.strip()
        if not text_clean:
            continue
        lang = (item.language or meeting.language or "zh").strip()
        seq_no = item.seq_no if item.seq_no is not None else next_seq
        next_seq = max(next_seq + 1, seq_no + 1)

        if item.start_time is not None:
            start_t = max(0.0, float(item.start_time))
        else:
            start_t = round(cursor_time + (0.5 if cursor_time > 0 else 0.0), 2)

        if item.end_time is not None:
            end_t = max(start_t + 0.1, float(item.end_time))
        else:
            end_t = round(start_t + _estimate_utterance_duration(text_clean, lang), 2)

        cursor_time = max(cursor_time, end_t)
        speaker_name = (item.speaker_name or "发言人").strip() or "发言人"
        participant_id = resolve_participant_id(
            db, meeting, speaker_name, item.participant_id, lookup=lookup
        )

        item_auto_tr = bool(getattr(item, "auto_translate", False)) or auto_translate
        cleaned_text = (item.cleaned_text or "").strip() or None
        translated_val = item.translated_text
        if not translated_val and item_auto_tr:
            translated_val = _safe_auto_translate_text(db, meeting, cleaned_text or text_clean, lang)

        seg = TranscriptSegment(
            meeting_id=meeting.id,
            seq_no=seq_no,
            speaker_name=speaker_name,
            participant_id=participant_id,
            start_time=round(start_t, 2),
            end_time=round(end_t, 2),
            text=text_clean,
            cleaned_text=cleaned_text,
            translated_text=translated_val,
            language=lang,
            confidence=float(item.confidence if item.confidence is not None else 0.96),
            source=(item.source or default_source).strip() or default_source,
        )
        db.add(seg)
        created.append(seg)

    if not meeting.audio_file_path and meeting.audio_duration_sec < cursor_time:
        meeting.audio_duration_sec = round(cursor_time, 2)
    meeting.updated_at = utc_now()

    db.flush()
    segments = [TranscriptSegmentRead.model_validate(seg) for seg in created]
    db.commit()
    return segments


def import_dialogue_text(
    db: Session,
    meeting: Meeting,
    raw_text: str,
    default_speaker: str = "发言人",
    language: Optional[str] = None,
    replace_existing: bool = False,
    auto_translate: bool = False,
) -> list[TranscriptSegmentRead]:
    """Parse multi-line dialogue text into structured transcript segments and persist to DB."""
    eff_lang = (language or meeting.language or "zh").strip()
    items = parse_dialogue_text(
        raw_text=raw_text,
        default_speaker=default_speaker,
        language=eff_lang,
    )
    if not items:
        raise ValueError("未从导入文本中解析出有效发言内容")

    # Translation may call an external LLM. Resolve it BEFORE deleting the old
    # transcript so the SQLite write lock is only held for the short final write.
    if auto_translate:
        for item in items:
            text_clean = (item.cleaned_text or item.text or "").strip()
            if not text_clean or item.translated_text:
                continue
            item_lang = (item.language or eff_lang or "zh").strip()
            item.translated_text = _safe_auto_translate_text(db, meeting, text_clean, item_lang)

    if replace_existing:
        db.query(TranscriptSegment).filter(TranscriptSegment.meeting_id == meeting.id).delete(
            synchronize_session=False
        )
        db.flush()

    return append_realtime_segments(
        db=db,
        meeting=meeting,
        items=items,
        default_source="import",
        auto_translate=False,
    )


def simulate_realtime_stream(
    db: Session,
    meeting: Meeting,
    auto_translate: bool = False,
) -> list[TranscriptSegmentRead]:
    """Generate 3-5 realistic scene-adapted realtime transcript segments for live demo."""
    scene = _resolve_scene_key(meeting)
    lang = (meeting.language or "zh").strip()
    is_en = lang.lower().startswith("en")

    bank = _SIMULATE_SCRIPTS_EN if is_en else _SIMULATE_SCRIPTS_ZH
    script = bank.get(scene, bank["meeting"])
    meeting_speakers = _get_meeting_speakers(meeting)

    items: list[TranscriptSegmentCreate] = []
    for idx, (role_fallback, text) in enumerate(script):
        speaker = meeting_speakers[idx % len(meeting_speakers)] if meeting_speakers else role_fallback
        items.append(
            TranscriptSegmentCreate(
                speaker_name=speaker,
                text=text,
                language=lang,
                confidence=round(0.94 + (idx % 4) * 0.01, 2),
                source="simulate",
            )
        )
    return append_realtime_segments(
        db,
        meeting,
        items,
        default_source="simulate",
        auto_translate=auto_translate,
    )


def compute_transcript_stats(db: Session, meeting_id: int) -> dict[str, Any]:
    """Compute speaker duration distribution, language breakdown, character counts, and speaking rate."""
    rows = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting_id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc())
        .all()
    )

    total_segments = len(rows)
    if total_segments == 0:
        return {
            "meeting_id": meeting_id,
            "total_segments": 0,
            "total_duration_sec": 0.0,
            "total_chars": 0,
            "avg_confidence": 0.0,
            "languages": [],
            "speakers": [],
        }

    lang_counter: Counter[str] = Counter()
    speaker_buckets: dict[str, dict[str, Any]] = {}
    total_duration = 0.0
    total_chars = 0
    conf_sum = 0.0

    for seg in rows:
        speaker = (seg.speaker_name or "发言人").strip() or "发言人"
        lang = (seg.language or "zh").strip() or "zh"
        body = (seg.cleaned_text or seg.text or "").strip()
        non_ws_chars = len(re.sub(r"\s+", "", body))
        # Use word count for predominantly Latin/English utterances, character count for CJK
        ascii_letters = sum(1 for ch in body if ("a" <= ch.lower() <= "z"))
        unit_count = len(body.split()) if (non_ws_chars > 0 and ascii_letters / non_ws_chars >= 0.6) else non_ws_chars

        dur = max(0.0, float(seg.end_time) - float(seg.start_time))
        conf = float(seg.confidence if seg.confidence is not None else 0.95)

        total_duration += dur
        total_chars += non_ws_chars
        conf_sum += conf
        lang_counter[lang] += 1

        bucket = speaker_buckets.setdefault(
            speaker,
            {
                "speaker_name": speaker,
                "segment_count": 0,
                "char_count": 0,
                "unit_count": 0,
                "duration_sec": 0.0,
                "conf_sum": 0.0,
            },
        )
        bucket["segment_count"] += 1
        bucket["char_count"] += non_ws_chars
        bucket["unit_count"] += unit_count
        bucket["duration_sec"] += dur
        bucket["conf_sum"] += conf

    speakers_list: list[dict[str, Any]] = []
    for bucket in speaker_buckets.values():
        sp_dur = bucket["duration_sec"]
        ratio = round(sp_dur / total_duration, 4) if total_duration > 0 else 0.0
        wpm = round(bucket["unit_count"] / (sp_dur / 60.0), 1) if sp_dur > 0 else 0.0
        avg_c = round(bucket["conf_sum"] / bucket["segment_count"], 3) if bucket["segment_count"] else 0.0
        speakers_list.append(
            {
                "speaker_name": bucket["speaker_name"],
                "segment_count": bucket["segment_count"],
                "char_count": bucket["char_count"],
                "duration_sec": round(sp_dur, 2),
                "duration_ratio": ratio,
                "words_per_min": wpm,
                "avg_confidence": avg_c,
            }
        )

    speakers_list.sort(
        key=lambda item: (-item["duration_sec"], -item["segment_count"], item["speaker_name"])
    )
    languages_list = [
        {"language": lang, "count": count}
        for lang, count in sorted(lang_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return {
        "meeting_id": meeting_id,
        "total_segments": total_segments,
        "total_duration_sec": round(total_duration, 2),
        "total_chars": total_chars,
        "avg_confidence": round(conf_sum / total_segments, 3),
        "languages": languages_list,
        "speakers": speakers_list,
    }


def list_meeting_transcripts(
    db: Session,
    meeting_id: int,
    speaker: Optional[str] = None,
    keyword: Optional[str] = None,
    source: Optional[str] = None,
) -> list[TranscriptSegmentRead]:
    """Query ordered transcript segments for a meeting with optional speaker/keyword/source filters."""
    query = db.query(TranscriptSegment).filter(TranscriptSegment.meeting_id == meeting_id)

    if speaker and speaker.strip():
        sp = f"%{speaker.strip()}%"
        query = query.filter(TranscriptSegment.speaker_name.ilike(sp))

    if keyword and keyword.strip():
        kw = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                TranscriptSegment.text.ilike(kw),
                TranscriptSegment.cleaned_text.ilike(kw),
                TranscriptSegment.translated_text.ilike(kw),
                TranscriptSegment.speaker_name.ilike(kw),
            )
        )

    if source and source.strip():
        query = query.filter(TranscriptSegment.source == source.strip())

    rows = query.order_by(
        TranscriptSegment.seq_no.asc(),
        TranscriptSegment.start_time.asc(),
        TranscriptSegment.id.asc(),
    ).all()
    return [TranscriptSegmentRead.model_validate(row) for row in rows]


def update_transcript_segment(
    db: Session,
    meeting: Meeting,
    segment: TranscriptSegment,
    payload: TranscriptSegmentUpdate,
) -> TranscriptSegmentRead:
    """Manually proofread / update a transcript segment's text, speaker, or timestamps."""
    updates = payload.model_dump(exclude_unset=True)
    # Editors may send all the old fields back. An unchanged cleaned sentence
    # must not obscure a correction to the raw transcript.
    if "text" in updates:
        updates["text"] = (updates["text"] or "").strip() or segment.text
    if "cleaned_text" in updates:
        updates["cleaned_text"] = (updates["cleaned_text"] or "").strip() or None
    new_text = updates.get("text", segment.text)
    if new_text != segment.text and updates.get("cleaned_text", segment.cleaned_text) == segment.cleaned_text:
        updates["cleaned_text"] = None
    before = (segment.cleaned_text or segment.text).strip()
    after = (updates.get("cleaned_text", segment.cleaned_text) or new_text).strip()
    if before != after or updates.get("language", segment.language) != segment.language:
        # A genuinely new translation can be submitted atomically with the correction.
        if updates.get("translated_text", segment.translated_text) == segment.translated_text:
            updates["translated_text"] = None

    if "start_time" in updates and updates["start_time"] is not None:
        updates["start_time"] = max(0.0, round(float(updates["start_time"]), 2))
    if "end_time" in updates and updates["end_time"] is not None:
        updates["end_time"] = max(0.0, round(float(updates["end_time"]), 2))

    new_start = updates.get("start_time", segment.start_time)
    new_end = updates.get("end_time", segment.end_time)
    if new_end < new_start:
        updates["end_time"] = round(new_start + 0.5, 2)

    if "speaker_name" in updates and updates["speaker_name"] is not None:
        cleaned_speaker = updates["speaker_name"].strip()
        if cleaned_speaker:
            updates["speaker_name"] = cleaned_speaker
            if "participant_id" not in updates:
                updates["participant_id"] = resolve_participant_id(db, meeting, cleaned_speaker)
        else:
            updates.pop("speaker_name")

    for field_name, value in updates.items():
        setattr(segment, field_name, value)

    meeting.updated_at = utc_now()
    db.commit()
    db.refresh(segment)
    return TranscriptSegmentRead.model_validate(segment)


def _append_live_wav_recording(db: Session, meeting: Meeting, chunk_path: Path) -> None:
    """Append PCM WAV chunk frames to a meeting's live recording without overwriting an existing uploaded file."""
    live_name = f"meeting_{meeting.id}_live.wav"
    existing_path = (meeting.audio_file_path or "").strip()
    if existing_path and Path(existing_path).name != live_name:
        return  # Never overwrite an already-attached uploaded recording
    try:
        with wave.open(str(chunk_path), "rb") as src_w:
            params = src_w.getparams()
            frames = src_w.readframes(src_w.getnframes())
            if not frames or not params.framerate:
                return
        uploads_dir = get_uploads_dir()
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (uploads_dir / live_name).resolve()
        if dest_path.is_file():
            with wave.open(str(dest_path), "rb") as old_w:
                old_params = old_w.getparams()
                old_frames = old_w.readframes(old_w.getnframes())
            if (
                old_params.nchannels == params.nchannels
                and old_params.sampwidth == params.sampwidth
                and old_params.framerate == params.framerate
            ):
                combined = old_frames + frames
            else:
                combined = frames
        else:
            combined = frames
        tmp_dest = uploads_dir / f".tmp_{live_name}"
        with wave.open(str(tmp_dest), "wb") as out_w:
            out_w.setnchannels(params.nchannels)
            out_w.setsampwidth(params.sampwidth)
            out_w.setframerate(params.framerate)
            out_w.writeframes(combined)
        tmp_dest.replace(dest_path)
        frame_bytes = max(1, params.nchannels * params.sampwidth)
        total_sec = round(len(combined) / (frame_bytes * params.framerate), 2)
        meeting.audio_file_path = dest_path.as_posix()
        meeting.audio_duration_sec = total_sec
        meeting.updated_at = utc_now()
        db.commit()
    except Exception as exc:
        logger.debug("Live WAV append skipped: %s", exc)


def transcribe_live_audio_chunk(
    db: Session,
    meeting: Meeting,
    saved_chunk_path: Path,
    filename: str,
    content_type: Optional[str] = None,
    speaker_name: str = "发言人",
    language: Optional[str] = None,
    auto_translate: bool = True,
    offset_sec: Optional[float] = None,
) -> dict[str, Any]:
    """Recognize an incremental microphone audio chunk and persist live WAV audio when no recording exists."""
    ext = normalize_audio_extension(filename, content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise ValueError("不支持的音频格式")
    chunk_path = saved_chunk_path.resolve()
    if not chunk_path.is_file() or not chunk_path.stat().st_size:
        raise ValueError("音频分片为空")

    metadata = inspect_audio_file(chunk_path, ext)
    if ext == ".wav" and not metadata.energy_segments:
        return {
            "status": "no_speech",
            "engine": "vad_skip",
            "segments": [],
            "message": "静音分片已跳过",
            "duration_sec": metadata.duration_sec,
        }

    lang = (language or meeting.language or "zh").strip()
    runtime = get_runtime_settings(db)
    result = recognize(chunk_path, AUDIO_MEDIA_TYPES[ext], lang, metadata.duration_sec, runtime)
    if result.status != "transcribed" or not result.segments:
        return {
            "status": result.status,
            "engine": result.engine,
            "segments": [],
            "message": result.detail,
            "duration_sec": metadata.duration_sec,
        }

    # Resolve monotonic time base from explicit offset_sec or existing meeting tail
    last_row = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.desc(), TranscriptSegment.id.desc())
        .first()
    )
    tail_end = float(last_row.end_time) if last_row else 0.0
    base_offset = max(float(offset_sec), tail_end) if offset_sec is not None else tail_end

    clean_speaker = (speaker_name or "发言人").strip() or "发言人"
    items: list[TranscriptSegmentCreate] = []
    for seg in result.segments:
        raw_text = str(seg.get("text") or "").strip()
        if not raw_text:
            continue
        seg_start = round(base_offset + max(0.0, float(seg.get("start_time") or 0.0)), 2)
        seg_end = round(
            base_offset + max(float(seg.get("end_time") or 0.1), float(seg.get("start_time") or 0.0) + 0.1),
            2,
        )
        items.append(
            TranscriptSegmentCreate(
                speaker_name=clean_speaker,
                start_time=seg_start,
                end_time=seg_end,
                text=raw_text,
                language=str(seg.get("language") or lang),
                confidence=float(seg.get("confidence") or 0.0),
                source="live_mic",
            )
        )

    created = (
        append_realtime_segments(
            db,
            meeting,
            items,
            default_source="live_mic",
            auto_translate=auto_translate,
        )
        if items
        else []
    )
    if created and ext == ".wav":
        _append_live_wav_recording(db, meeting, chunk_path)
    return {
        "status": "transcribed" if created else "no_speech",
        "engine": result.engine,
        "segments": created,
        "message": result.detail if created else "未识别到有效语音内容",
        "duration_sec": metadata.duration_sec,
    }


def transcribe_audio_snippet(
    db: Session,
    saved_chunk_path: Path,
    filename: str,
    content_type: Optional[str] = None,
    language: Optional[str] = "zh",
) -> dict[str, Any]:
    """Recognize a standalone audio snippet (e.g. for Voice Q&A input) without touching meeting records."""
    ext = normalize_audio_extension(filename, content_type)
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise ValueError("不支持的音频格式")
    chunk_path = saved_chunk_path.resolve()
    if not chunk_path.is_file() or not chunk_path.stat().st_size:
        raise ValueError("音频文件为空")

    metadata = inspect_audio_file(chunk_path, ext)
    runtime = get_runtime_settings(db)
    lang = (language or runtime.get("default_language") or "zh").strip()
    result = recognize(chunk_path, AUDIO_MEDIA_TYPES[ext], lang, metadata.duration_sec, runtime)
    full_text = " ".join(str(seg.get("text") or "").strip() for seg in result.segments if seg.get("text")).strip()
    return {
        "status": result.status,
        "engine": result.engine,
        "text": full_text,
        "segments": result.segments,
        "message": result.detail,
        "duration_sec": metadata.duration_sec,
    }


def batch_replace_speaker(
    db: Session,
    meeting: Meeting,
    *,
    to_speaker: str,
    from_speaker: Optional[str] = None,
    participant_id: Optional[int] = None,
    segment_ids: Optional[list[int]] = None,
) -> tuple[int, list[TranscriptSegmentRead]]:
    """Batch reassign speaker_name and participant_id across matching segments in a meeting."""
    target_name = (to_speaker or "").strip()
    if not target_name:
        raise ValueError("目标说话人名称不能为空")

    query = db.query(TranscriptSegment).filter(TranscriptSegment.meeting_id == meeting.id)
    if segment_ids:
        query = query.filter(TranscriptSegment.id.in_(segment_ids))
    elif from_speaker is not None and from_speaker.strip():
        query = query.filter(TranscriptSegment.speaker_name == from_speaker.strip())
    else:
        raise ValueError("请指定待替换的原说话人或目标片段列表")

    rows = query.all()
    if not rows:
        return 0, list_meeting_transcripts(db, meeting.id)

    resolved_pid = resolve_participant_id(db, meeting, target_name, participant_id)
    for seg in rows:
        seg.speaker_name = target_name
        seg.participant_id = resolved_pid

    meeting.updated_at = utc_now()
    db.commit()
    return len(rows), list_meeting_transcripts(db, meeting.id)


def merge_segment_with_next(
    db: Session,
    meeting: Meeting,
    seg_id: int,
) -> list[TranscriptSegmentRead]:
    """Merge a transcript segment with its immediately following segment and renumber seq_no."""
    rows = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(
            TranscriptSegment.seq_no.asc(),
            TranscriptSegment.start_time.asc(),
            TranscriptSegment.id.asc(),
        )
        .all()
    )
    idx = next((i for i, row in enumerate(rows) if row.id == seg_id), None)
    if idx is None:
        raise LookupError(f"会议 ID={meeting.id} 下未找到转写片段 ID={seg_id}")
    if idx >= len(rows) - 1:
        raise ValueError("当前已是最后一条转写片段，无法向下合并")

    curr = rows[idx]
    nxt = rows[idx + 1]

    def _join_texts(a: Optional[str], b: Optional[str]) -> str:
        left = (a or "").strip()
        right = (b or "").strip()
        if not left:
            return right
        if not right:
            return left
        if re.search(r"[\u4e00-\u9fff]$", left) and re.search(r"^[\u4e00-\u9fff]", right):
            return f"{left}{right}"
        return f"{left} {right}"

    old_raw = curr.text
    old_clean = curr.cleaned_text
    curr.text = _join_texts(old_raw, nxt.text)
    if curr.cleaned_text or nxt.cleaned_text:
        curr.cleaned_text = _join_texts(old_clean or old_raw, nxt.cleaned_text or nxt.text)
    if curr.translated_text and nxt.translated_text:
        curr.translated_text = _join_texts(curr.translated_text, nxt.translated_text)
    else:
        curr.translated_text = None
    curr.end_time = round(max(float(curr.end_time), float(nxt.end_time)), 2)

    db.delete(nxt)
    db.flush()

    remaining = [r for r in rows if r.id != nxt.id]
    for new_seq, seg in enumerate(remaining, start=1):
        if seg.seq_no != new_seq:
            seg.seq_no = new_seq

    meeting.updated_at = utc_now()
    db.commit()
    return list_meeting_transcripts(db, meeting.id)


# ---------------------------------------------------------------------------
# Subtitle & Transcript Exporters (SRT / TXT / JSON)
# ---------------------------------------------------------------------------
def format_srt_timestamp(seconds: float) -> str:
    """Format seconds as standard SubRip timestamp HH:MM:SS,mmm."""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_mmss_timestamp(seconds: float) -> str:
    """Format seconds as MM:SS (or HH:MM:SS if >= 1 hour) for readable TXT export."""
    total_sec = max(0, int(round(float(seconds))))
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def export_transcripts_content(
    meeting: Meeting,
    segments: list[TranscriptSegmentRead],
    fmt: str,
) -> tuple[str, str, str]:
    """Return `(content_str, media_type, download_filename)` for srt, txt, or json export."""
    fmt_clean = (fmt or "srt").strip().lower()
    if fmt_clean not in {"srt", "txt", "json"}:
        raise ValueError("导出格式仅支持 srt、txt 或 json")

    if fmt_clean == "srt":
        blocks: list[str] = []
        for idx, seg in enumerate(segments, start=1):
            start_t = max(0.0, float(seg.start_time))
            end_t = max(start_t + 0.5, float(seg.end_time))
            body = (seg.cleaned_text or seg.text).strip()
            lines = [
                str(idx),
                f"{format_srt_timestamp(start_t)} --> {format_srt_timestamp(end_t)}",
                f"[{seg.speaker_name}] {body}",
            ]
            if seg.translated_text and seg.translated_text.strip():
                lines.append(seg.translated_text.strip())
            blocks.append("\n".join(lines))
        content = "\n\n".join(blocks) + ("\n" if blocks else "")
        return (
            content,
            "application/x-subrip; charset=utf-8",
            f"meeting_{meeting.id}_transcript.srt",
        )

    if fmt_clean == "txt":
        header = [
            f"会议标题：{meeting.title}",
            f"场景类型：{meeting.scene_type} | 语言：{meeting.language} -> {meeting.target_language}",
            f"转写条数：{len(segments)}",
            "-" * 60,
        ]
        body_lines: list[str] = []
        for seg in segments:
            ts = f"[{format_mmss_timestamp(seg.start_time)} - {format_mmss_timestamp(seg.end_time)}]"
            main_text = (seg.cleaned_text or seg.text).strip()
            body_lines.append(f"{ts} {seg.speaker_name}: {main_text}")
            if seg.translated_text and seg.translated_text.strip():
                body_lines.append(f"    [译文] {seg.translated_text.strip()}")
        content = "\n".join(header + body_lines) + "\n"
        return (
            content,
            "text/plain; charset=utf-8",
            f"meeting_{meeting.id}_transcript.txt",
        )

    payload = {
        "meeting_id": meeting.id,
        "meeting_title": meeting.title,
        "scene_type": meeting.scene_type,
        "language": meeting.language,
        "target_language": meeting.target_language,
        "audio_duration_sec": meeting.audio_duration_sec,
        "exported_at": utc_now().isoformat(),
        "segment_count": len(segments),
        "segments": [seg.model_dump(mode="json") for seg in segments],
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2)
    return (
        content,
        "application/json; charset=utf-8",
        f"meeting_{meeting.id}_transcript.json",
    )

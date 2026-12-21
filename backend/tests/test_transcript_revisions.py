"""Editing the source of a subtitle must invalidate only its own stale translation."""
from __future__ import annotations

import pytest

from app.models.entities import GlossaryTerm, Meeting, TranscriptSegment
from app.schemas.api_schemas import TranscriptSegmentUpdate
from app.services import agent_service as agent, transcription_service as speech


def _translated(db):
    meeting = Meeting(title="发布计划", language="zh", target_language="en")
    db.add(meeting)
    db.flush()
    segment = TranscriptSegment(
        meeting_id=meeting.id, text="周一发布", cleaned_text="周一发布。",
        translated_text="Release on Monday.", speaker_name="小王", start_time=0, end_time=2,
    )
    db.add(segment)
    db.commit()
    return meeting, segment


@pytest.mark.parametrize("fields", [
    {"text": "周五发布"},
    {"text": "周五发布", "cleaned_text": "周一发布。", "translated_text": "Release on Monday."},
    {"cleaned_text": "周五发布。"},
    {"text": "周五发布", "cleaned_text": "周五发布。"},
])
def test_revising_subtitles_never_pairs_friday_with_monday(db_session, fields):
    meeting, seg = _translated(db_session)
    updated = speech.update_transcript_segment(db_session, meeting, seg, TranscriptSegmentUpdate(**fields))
    assert updated.translated_text is None
    assert "周五" in (updated.cleaned_text or updated.text)
    for fmt in ("srt", "txt", "json"):
        body, *_ = speech.export_transcripts_content(meeting, [updated], fmt)
        assert "周五" in body and "Monday" not in body
    db_session.expire_all()
    assert seg.translated_text is None


def test_explicit_fresh_translation_and_speaker_edits_survive(db_session):
    meeting, seg = _translated(db_session)
    edit = TranscriptSegmentUpdate(speaker_name="赵经理", start_time=0.1)
    assert speech.update_transcript_segment(db_session, meeting, seg, edit).translated_text == "Release on Monday."
    edit = TranscriptSegmentUpdate(text="周五发布", translated_text="Release on Friday.")
    result = speech.update_transcript_segment(db_session, meeting, seg, edit)
    assert result.cleaned_text is None and result.translated_text == "Release on Friday."
    # Creating an identical cleaned representation should not drop a reviewed translation.
    assert speech.update_transcript_segment(
        db_session, meeting, seg, TranscriptSegmentUpdate(cleaned_text=result.text)
    ).translated_text == result.translated_text


def test_clearing_cleaned_text_changes_the_translation_source(db_session):
    meeting, seg = _translated(db_session)
    seg.cleaned_text = "周四发布"
    result = speech.update_transcript_segment(db_session, meeting, seg, TranscriptSegmentUpdate(cleaned_text=None))
    assert result.cleaned_text is None and result.translated_text is None


def test_automatic_corrections_only_clear_affected_translations(db_session):
    db = db_session
    meeting, seg = _translated(db)
    other = TranscriptSegment(meeting_id=meeting.id, seq_no=2, text="不变。", translated_text="Unchanged.")
    db.add_all([other, GlossaryTerm(source_term="周五", target_term="Friday", aliases="周一")])
    db.commit()
    agent.correct_terminology(db, meeting.id)
    assert seg.cleaned_text == "周五发布。" and seg.translated_text is None
    assert other.translated_text == "Unchanged."
    seg.cleaned_text = "嗯，我们决定周五发布"
    seg.translated_text = "Old translation."
    db.commit()
    agent.organize_transcript(db, meeting.id)
    assert seg.cleaned_text != "嗯，我们决定周五发布" and seg.translated_text is None
    assert other.translated_text == "Unchanged."


def test_realtime_translation_uses_displayed_text(db_session, monkeypatch):
    meeting, _ = _translated(db_session)
    monkeypatch.setattr(speech, "_safe_auto_translate_text", lambda db, m, text, language: f"Translated {text}")
    saved = speech.append_realtime_segments(
        db_session, meeting, [speech.TranscriptSegmentCreate(text="原转写", cleaned_text="修订句")],
        auto_translate=True,
    )
    assert saved[0].translated_text == "Translated 修订句"

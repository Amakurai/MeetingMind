"""Regression cases for the native meeting flow and the card editor."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_edit_summary_leaves_markdown_and_structure_intact():
    from qt_frontend.minutes_editor import apply_cards, read_cards, revision_fields

    body = (
        "# 测试\n\n## 执行摘要\n旧摘要\n\n## 附件\n"
        "> ## 风险点与阻塞项\n\n~~~text\n## 关键决议事项\n保留代码\n~~~\n\n"
        "## 关键决议事项\n1. 试用双语字幕（时间：00:04）\n\n"
        "## 行动待办清单\n| 待办 | 截止 |\n| --- | --- |\n| 测试 | 周五 |\n"
    )
    original = {
        "markdown_content": body, "title": "测试", "summary": "旧摘要",
        "decisions_json": json.dumps([{"decision": "试用双语字幕", "timestamp": "00:04", "owner": "主持人"}]),
    }
    baseline = read_cards(body, original)
    assert baseline["risks"] == "" and "保留代码" not in baseline["decisions"]
    updated = apply_cards(body, baseline, {**baseline, "summary": "新摘要"})
    assert updated == body.replace("旧摘要", "新摘要")
    payload = revision_fields(updated, original)
    assert payload["summary"] == "新摘要"
    assert payload["decisions_json"] == original["decisions_json"]


def test_no_seek_for_unrelated_audio_or_ambiguous_timestamps():
    from qt_frontend.meeting_flow import can_seek, is_seed_audio, source_row

    seg = {"start_time": 12, "end_time": 16, "source": "audio"}
    meeting = {"audio_file_path": "demo_meeting_weekly.wav", "audio_duration_sec": 20, "transcripts": [seg]}
    assert is_seed_audio(meeting) and not can_seek(meeting, seg)
    assert not can_seek(meeting, dict(seg, source="live_mic"))
    assert can_seek(meeting, dict(seg, source="whisper"))
    assert not can_seek(meeting, dict(seg, source="whisper", start_time=33))
    assert source_row([seg, seg], 12) is None
    assert source_row([seg], None) is None
    assert source_row([seg], 12.5) == 0
    assert source_row([seg], 16) is None


def test_live_audio_waits_for_pause_and_flushes_without_losing_order(qtbot):
    from qt_frontend.audio_helper import WavMicRecorder

    recorder = WavMicRecorder()
    chunks = []
    recorder.chunk_ready.connect(lambda data, offset: chunks.append((data, offset)))
    recorder._append_pcm(b"\x00\x10" * 64000)
    recorder._poll_live_audio()
    assert not chunks
    recorder._append_pcm(b"\x00\x00" * 6400)
    recorder._poll_live_audio()
    assert len(chunks) == 1 and chunks[0][0].startswith(b"RIFF") and chunks[0][1] == 0
    recorder._append_pcm(b"\x00\x00" * 48000)
    recorder._poll_live_audio()
    recorder._append_pcm(b"\x00\x10" * 96000)
    recorder._poll_live_audio()
    assert len(chunks) == 2 and chunks[1][1] == pytest.approx(7.4)


def test_demo_check_requires_a_disposable_workspace(tmp_path):
    from desktop_app import parse_args

    args = ["--smoke-test", "--smoke-demo", "--data-dir", str(tmp_path)]
    assert parse_args(args).demo
    (tmp_path / "existing.txt").write_text("do not touch", encoding="utf-8")
    with pytest.raises(SystemExit):
        parse_args(args)
    with pytest.raises(SystemExit):
        parse_args(["--smoke-demo"])


def test_user_guide_sections_and_navigation(qtbot):
    from qt_frontend.dialogs.help_guide import GUIDE_SECTIONS, HelpGuideDialog

    guide = HelpGuideDialog(2)
    qtbot.addWidget(guide)
    assert guide.heading.text() == GUIDE_SECTIONS[2][1]
    assert guide.prev.isEnabled() and guide.next.isEnabled()
    guide.select.setCurrentIndex(0)
    assert not guide.prev.isEnabled() and guide.next.isEnabled()
    guide.select.setCurrentIndex(len(GUIDE_SECTIONS) - 1)
    assert not guide.next.isEnabled() and guide.prev.isEnabled()
    assert "F1" in guide.action.text()
    guide.close()


def test_read_cards_supports_alias_headings_and_structured_json_fallback():
    from qt_frontend.minutes_editor import apply_cards, read_cards, revision_fields

    body = (
        "# 高级后端开发工程师终面评估纪要\n\n"
        "## 执行摘要\n候选人表现扎实。\n\n"
        "## 待核查项\n- 核实离职交接周期。\n"
    )
    original = {
        "title": "高级后端开发工程师终面评估纪要",
        "summary": "候选人表现扎实。",
        "markdown_content": body,
        "sections_json": json.dumps([{"title": "一、技术深度", "bullets": ["分库分表改造"]}], ensure_ascii=False),
        "decisions_json": json.dumps(["一致通过技术终面"], ensure_ascii=False),
        "risks_json": json.dumps(["核实离职交接周期"], ensure_ascii=False),
    }
    cards = read_cards(body, original)
    assert "一、技术深度" in cards["sections"]
    assert "分库分表改造" in cards["sections"]
    assert cards["decisions"] == "一致通过技术终面"
    assert cards["risks"] == "核实离职交接周期。"
    # Editing only summary leaves markdown structure untouched and keeps decisions_json intact.
    updated = apply_cards(body, cards, {**cards, "summary": "候选人表现非常扎实。"})
    assert updated == body.replace("候选人表现扎实。", "候选人表现非常扎实。")
    payload = revision_fields(updated, original)
    assert payload["summary"] == "候选人表现非常扎实。"
    assert payload["decisions_json"] == original["decisions_json"]

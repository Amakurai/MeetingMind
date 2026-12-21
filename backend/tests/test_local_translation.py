"""Boundary tests for local translation without model weights or cloud credentials."""

import re
from pathlib import Path

import pytest

from app.models.entities import Meeting, TranscriptSegment
from app.services import agent_service, offline_translation as mt
from app.services.llm_service import LLMConfig, llm_service


def test_layout_currency_and_glossary_survive(monkeypatch):
    def fake(path, phrases):
        assert path.name == "zh-en"
        assert all("3500" not in phrase and "流量网关" not in phrase for phrase in phrases)
        return ["Check " + " ".join(re.findall(r"ZXQ\d+ZX", phrase)) for phrase in phrases]

    monkeypatch.setattr(mt, "_infer", fake)
    original = (
        "## 执行摘要\n- [00:05] 预算为 3500 元。\n"
        "| 流量网关 | 2026-12-21 |\n| --- | --- |\n"
        "| 请检查流量网关 | \x60source.py\x60 |\n"
        "\x60\x60\x60python\nprint('不要翻译')\n\x60\x60\x60\n"
    )
    result = mt._translate(original, Path("zh-en"), [{"source_term": "Gateway", "target_term": "流量网关"}])
    assert result.startswith("## Summary\n- [00:05] Check 3500 yuan\n")
    assert "| Gateway | 2026-12-21 |" in result and "| Check Gateway |" in result
    assert "print('不要翻译')" in result and "\x60source.py\x60" in result
    assert result.count("|") == original.count("|") and "ZXQ" not in result


def test_generated_heading_preserves_the_meeting_name_both_ways():
    zh = "# Offline recognition smoke test · 内测 - 会议纪要\r\n"
    en = "# Offline recognition smoke test · 内测 - Minutes\r\n"
    assert mt._translate(zh, Path("zh-en"), []) == en
    assert mt._translate(en, Path("en-zh"), []) == zh


def test_english_title_in_summary_and_priority_are_not_reinterpreted(monkeypatch):
    monkeypatch.setattr(mt, "_infer", lambda path, phrases: ["已通过"] * len(phrases))
    document = "# Project Mouse - Minutes\nProject Mouse — Approved\n| medium | 2026-12-25 |"
    result = mt._translate(document, Path("en-zh"), [])
    assert result == "# Project Mouse - 会议纪要\n《Project Mouse》已通过\n| 中 | 2026-12-25 |"


@pytest.mark.parametrize("value", ["$15", "ZXQ0ZX ZXQ0ZX", "ZXQ1ZX", "", "unwanted | column"])
def test_corrupt_or_missing_protected_fields_keep_original(monkeypatch, value):
    monkeypatch.setattr(mt, "_infer", lambda path, phrases: [value] * len(phrases))
    assert mt._translate("预算为 3500 元。", Path("zh-en"), []) == "[Check original] 预算为 3500 元。"


def test_long_report_is_complete_and_duplicates_only_translated_once(monkeypatch):
    seen = []

    def infer(path, phrases):
        seen.extend(phrases)
        return ["X" * len(text) for text in phrases]

    monkeypatch.setattr(mt, "_infer", infer)
    body = ("汇报。" * 3000) + "测试" * 400
    result = mt._translate(body, Path("zh-en"), [])
    assert result.count("X") == len(body)
    assert max(map(len, seen)) <= 220
    assert seen.count("汇报。") == 1


def test_remote_prompt_limit_does_not_drop_last_paragraph(monkeypatch):
    calls = []

    def reply(messages, **kwargs):
        calls.append(messages[1]["content"])
        return "End" if "THE LAST PARAGRAPH" in calls[-1] else "Start"

    monkeypatch.setattr(llm_service, "chat_completion_sync", reply)
    config = LLMConfig(api_key="mock", base_url="https://example.invalid", model="test")
    translated = llm_service.translate_text(None, "测试" * 3000 + "\nTHE LAST PARAGRAPH", llm_config=config)
    assert len(calls) == 2 and translated == "Start\nEnd"


def test_missing_model_cannot_overwrite_existing_translation(db_session):
    db = db_session
    meeting = Meeting(title="校订测试", language="zh", target_language="en")
    db.add(meeting)
    db.flush()
    db.add(TranscriptSegment(meeting_id=meeting.id, text="需要检查。", translated_text="Reviewed text"))
    db.commit()
    with pytest.raises(ValueError, match="已保留"):
        agent_service.translate_and_polish(db, meeting.id)
    assert not db.dirty
    assert db.query(TranscriptSegment).one().translated_text == "Reviewed text"


def test_unavailable_language_does_not_store_relabelled_source(db_session):
    db = db_session
    meeting = Meeting(title="翻译测试", language="zh", target_language="en")
    db.add(meeting)
    db.flush()
    db.add(TranscriptSegment(meeting_id=meeting.id, text="需要检查。"))
    db.commit()
    with pytest.raises(ValueError, match="中英互译"):
        agent_service.translate_and_polish(db, meeting.id, target_language="ja")
    assert not db.dirty and meeting.target_language == "en"
    assert db.query(TranscriptSegment).one().translated_text is None

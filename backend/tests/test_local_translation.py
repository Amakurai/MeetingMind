"""Translation boundary tests without model weights or cloud credentials."""

import re
from pathlib import Path

import httpx
import pytest

from app.models.entities import Meeting, MinutesDocument, TranscriptSegment
from app.services import agent_service, offline_translation as mt
from app.services.llm_service import LLMConfig, llm_service


REMOTE = LLMConfig(api_key="mock", base_url="https://example.invalid", model="test")


def _mock_completions(monkeypatch, *choices):
    calls = []

    def post(self, url, *, json, **kwargs):
        if len(calls) >= len(choices):
            pytest.fail("Unexpected extra completion request")
        choice = choices[len(calls)]
        calls.append(json["messages"][-1]["content"])
        if isinstance(choice, Exception):
            raise choice
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [choice]})

    monkeypatch.setattr(httpx.Client, "post", post)
    return calls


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
    translated = llm_service.translate_text(None, "测试" * 3000 + "\nTHE LAST PARAGRAPH", llm_config=REMOTE)
    assert len(calls) == 2 and translated == "Start\nEnd"


def test_length_retry_translates_only_the_affected_source_in_order(monkeypatch):
    calls = _mock_completions(
        monkeypatch,
        {"finish_reason": "length", "message": {"content": "Discard this partial text"}},
        {"finish_reason": "stop", "message": {"content": "First"}},
        {"finish_reason": "length", "message": {"content": None}},
        {"message": {"content": "Second"}},  # Compatible provider without finish_reason
        {"finish_reason": "stop", "message": {"content": "Third"}},
        {"finish_reason": "stop", "message": {"content": "End"}},
    )
    first, second, third, tail = "甲" * 2999 + "\n", "乙" * 1499 + "。", "丙" * 1500, "尾声"
    result = llm_service.translate_text(
        None, first + second + third + tail, llm_config=REMOTE,
        glossary_terms=[{"source_term": "甲", "target_term": "First"}],
    )
    assert result == "First\nSecond\nThird\nEnd"
    expected = [first + second + third, first, second + third, second, third, tail]
    for prompt, source in zip(calls, expected, strict=True):
        assert "甲 => First" in prompt
        assert prompt.endswith(f"\n{source}\n\nTranslated output:")


@pytest.mark.parametrize("source, expected_calls", [("甲", 1), ("甲" * 6000, 4)], ids=["one-char", "bounded"])
def test_repeated_length_limit_fails_without_unbounded_retries(monkeypatch, source, expected_calls):
    truncated = {"finish_reason": "length", "message": {"content": "partial"}}
    calls = _mock_completions(monkeypatch, *([truncated] * expected_calls))
    with pytest.raises(ValueError, match="长度限制.*已保留"):
        llm_service.translate_text(None, source, llm_config=REMOTE)
    assert len(calls) == expected_calls


@pytest.mark.parametrize("choice", [
    {"finish_reason": "content_filter", "message": {"content": "partial"}},
    {"finish_reason": "tool_calls", "message": {"content": "partial"}},
    {"finish_reason": "unknown", "message": {"content": "partial"}},
    {"finish_reason": None, "message": {"content": "not final"}},
    {"finish_reason": "stop", "message": {"content": "sorry", "refusal": "declined"}},
    {"finish_reason": "stop", "message": {"content": " "}},
    {},
])
def test_incomplete_cloud_replies_are_not_translations(monkeypatch, choice):
    calls = _mock_completions(monkeypatch, choice)
    with pytest.raises(ValueError, match="未返回完整译文"):
        llm_service.translate_text(None, "需要检查。", llm_config=REMOTE)
    assert len(calls) == 1


def test_unreachable_cloud_falls_back_once_for_whole_report(monkeypatch):
    calls = _mock_completions(monkeypatch, httpx.ConnectError("offline"))
    local = []
    monkeypatch.setattr(llm_service, "_offline_translate", lambda text, *args: local.append(text) or "Local")
    source = "翻译" * 3500
    assert llm_service.translate_text(None, source, llm_config=REMOTE) == "Local"
    assert len(calls) == 1 and local == [source]


def test_interrupted_retry_keeps_reviewed_minutes_and_segments(db_session, monkeypatch):
    monkeypatch.setattr(agent_service, "get_llm_config", lambda db: REMOTE)
    calls = _mock_completions(
        monkeypatch,
        {"finish_reason": "stop", "message": {"content": "New segment"}},
        {"finish_reason": "length", "message": {"content": "Incomplete minutes"}},
        {"finish_reason": "stop", "message": {"content": "First half"}},
        httpx.ConnectError("offline during retry"),
    )
    db = db_session
    meeting = Meeting(title="校订测试", language="zh", target_language="en")
    meeting.transcripts = [TranscriptSegment(text="会议开始。", translated_text="Reviewed segment")]
    meeting.minutes = MinutesDocument(
        title="纪要", markdown_content="第一部分。\n第二部分。", translated_markdown="Reviewed minutes",
    )
    db.add(meeting)
    db.commit()
    with pytest.raises(ValueError, match="翻译中断.*已保留"):
        agent_service.translate_and_polish(db, meeting.id, target_language="fr")
    assert len(calls) == 4 and not db.dirty
    db.expire_all()
    assert meeting.target_language == "en"
    assert meeting.transcripts[0].translated_text == "Reviewed segment"
    assert meeting.minutes.translated_markdown == "Reviewed minutes"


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

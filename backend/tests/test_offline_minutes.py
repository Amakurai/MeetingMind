"""Pure unit checks for transcript-grounded offline minutes."""

import re
from datetime import datetime

import pytest

from app.services.llm_service import LLMService, parse_due_date

MONDAY = datetime(2026, 12, 14, 9, 30)


def test_unknown_speakers_and_context_do_not_create_claims():
    service = LLMService()
    segments = [
        {"speaker_name": "未标注", "text": "今天的会议决定,下周三下午三点发布新版本。", "start_time": 1},
        {"speaker_name": "未标注", "text": "请王经理准备好测试报告。", "start_time": 7},
    ]
    decisions = service._offline_extract_decisions(segments)
    assert decisions == [
        {"decision": segments[0]["text"], "owner": "", "rationale": "", "timestamp": "00:01"}
    ]
    summary = service._offline_generate_summary(
        "发布计划", "meeting", segments, ["李明"], "参考材料", decisions, [],
    )
    assert "发布计划" in summary
    assert all(s["text"] in summary for s in segments)
    assert not any(term in summary for term in ["未标注", "李明", "校验", "共同参与", "指出"])
    sections = service._offline_generate_sections("meeting", segments, [{"title": "前端工作台"}])
    assert all(not section["speakers"] for section in sections)
    assert "前端" not in str(sections) and "未标注" not in str(sections)
    tasks = service._offline_extract_action_items(segments, [], MONDAY)
    assert len(tasks) == 1
    assert tasks[0]["assignee_name"] == "王经理"
    assert tasks[0]["assignee_id"] is None and tasks[0]["due_date"] is None
    assert tasks[0]["source_timestamp"] == 7


def test_english_sentences_stay_separate_and_keep_figures():
    service = LLMService()
    decision = "We agreed to release v2.3 on Wednesday at 3 in the afternoon."
    request = "Please send the test report by Friday."
    segments = [{"speaker_name": "Unknown", "text": f"{decision} {request} We already sent the draft."}]
    summary = service._offline_generate_summary(
        "Release", "meeting", segments, [], "", [], [], language="en",
    )
    assert not re.search(r"[\u4e00-\u9fff]", summary)
    assert decision in summary and request in summary
    assert summary.index(decision) < summary.index(request)
    sections = service._offline_generate_sections("meeting", segments, [], language="en")
    assert "Unknown" not in str(sections)
    assert not re.search(r"[\u4e00-\u9fff]", str(sections))
    assert [d["decision"] for d in service._offline_extract_decisions(segments)] == [decision]
    tasks = service._offline_extract_action_items(segments, [], MONDAY)
    assert len(tasks) == 1
    assert tasks[0]["description"] == request
    assert tasks[0]["due_date"] == "2026-12-18"
    assert tasks[0]["assignee_name"] == "待分配" and tasks[0]["assignee_id"] is None


@pytest.mark.parametrize("text", [
    "建议下周接入新系统。我们通过邮件沟通。这个方案尚未决定。我们是否决定明天提交？我们需要作出决定。",
    "周五已经提交项目报告。请不要再发送材料。我们还没决定周四是否发布。",
    "We have not yet decided to release. The budget was not approved. Can we send this tomorrow?",
    "We completed the review on Friday. Please don't send another copy. We will not submit it.",
])
def test_tentative_negative_and_completed_statements_do_not_create_work(text):
    service = LLMService()
    segments = [{"text": text, "speaker_name": "Alex"}]
    assert service._offline_extract_decisions(segments) == []
    assert service._offline_extract_action_items(segments, [], MONDAY) == []


def test_risks_need_evidence_and_do_not_invent_owners_or_mitigations():
    service = LLMService()
    segments = [
        {"text": "请注意安全合规要求。没有发现风险。阻塞已解除。There are no blockers."},
        {"text": "零件短缺可能导致延期。", "speaker_name": "赵敏", "start_time": 73},
    ]
    risks = service._offline_extract_risks(segments)
    assert risks == [
        {"risk": "零件短缺可能导致延期。", "owner": "", "mitigation": "", "severity": "medium", "timestamp": "01:13"}
    ]
    summary = service._offline_generate_summary("交付", "meeting", segments, [], "", [], risks)
    assert "已明确" not in summary and "延期" in summary


def test_assignment_requires_explicit_role_not_speaker_or_recipient():
    service = LLMService()
    participants = [
        {"id": 1, "name": "张华", "aliases": "小张,负责人"},
        {"id": 2, "name": "沈林", "aliases": "小沈,负责人"},
        {"id": 3, "name": "Pat"},
    ]
    segments = [
        {"speaker_name": "张华", "text": "请明天发给小沈。请小沈周五前提交预算。"},
        {"speaker_name": "张华", "text": "我负责补充报告并发给沈林。请负责人提交预算。"},
        {"speaker_name": "Speaker 1", "text": "I will send the report to Pat. Pat, please review it."},
    ]
    tasks = service._offline_extract_action_items(segments, participants, MONDAY)
    assert [(task["assignee_name"], task["assignee_id"]) for task in tasks] == [
        ("待分配", None), ("沈林", 2), ("张华", 1),
        ("待分配", None), ("待分配", None), ("Pat", 3),
    ]
    assert tasks[0]["due_date"] == "2026-12-15"
    assert tasks[1]["due_date"] == "2026-12-18"


def test_chapters_preserve_turn_order_and_use_cleaned_text():
    segments = [
        {"text": "原始文本", "cleaned_text": f"讨论第{i}项。", "start_time": i * 2, "end_time": i * 2 + 1}
        for i in range(20)
    ]
    sections = LLMService()._offline_generate_sections("meeting", segments, [])
    assert 2 <= len(sections) <= 6
    points = [point for section in sections for point in section["points"]]
    assert len(points) == len(segments)
    assert all(point.endswith(seg["cleaned_text"]) for point, seg in zip(points, segments))
    assert sections[0]["timestamp"].startswith("00:00") and sections[-1]["timestamp"].endswith("00:39")


def test_mixed_statements_keep_only_the_relevant_clauses():
    service = LLMService()
    segments = [
        {"text": "我们决定使用 v2.1；新报价尚未决定。"},
        {"text": "可能有延期风险，我负责整理材料。请发给王经理。", "speaker_name": "张莉"},
    ]
    assert [d["decision"] for d in service._offline_extract_decisions(segments)] == ["我们决定使用 v2.1"]
    tasks = service._offline_extract_action_items(segments, [], MONDAY)
    assert [t["assignee_name"] for t in tasks] == ["张莉", "待分配"]
    assert tasks[0]["description"] == "我负责整理材料。"


@pytest.mark.parametrize(("text", "due"), [
    ("下周三前提交", "2026-12-23"),
    ("by next Wednesday", "2026-12-23"),
    ("by Monday", "2026-12-14"),
    ("the day after tomorrow", "2026-12-16"),
    ("2028年2月29日", "2028-02-29"),
    ("2026-02-29", None),
    ("11月31日", None),
    ("下周安排评审", None),
    ("next week", None),
])
def test_due_dates_respect_calendar_and_precision(text, due):
    assert parse_due_date(text, MONDAY) == due

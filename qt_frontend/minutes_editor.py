"""Edit the named parts of the original Markdown without rebuilding the whole report."""

from __future__ import annotations

import json
import re
from typing import Any

from markdown_it import MarkdownIt


_HEADINGS = {
    "summary": ("执行摘要", "摘要", "课程摘要", "summary", "executive summary"),
    "sections": ("核心议题与章节要点", "核心议题", "核心知识框架", "topics"),
    "decisions": ("关键决议事项", "关键决议", "核心决议", "decisions", "key decisions"),
    "risks": ("风险点与阻塞项", "风险与阻塞", "风险与待跟进问题", "risks and blockers", "risks"),
}
_EMPTY = {
    "文字稿中未识别到明确决议。", "文字稿中未识别到明确风险。",
    "No explicit decisions identified in the transcript.", "No explicit risks identified in the transcript.",
}
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _spans(body: str) -> dict[str, tuple[int, int]]:
    """Only top-level headings count, never quoted headings or code fences."""
    tokens = MarkdownIt("js-default").parse(body)
    spans = {}
    pending = None
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level or not token.map or token.tag not in ("h1", "h2"):
            continue
        start, end = token.map
        if pending:
            spans[pending[0]] = (pending[1], start)
            pending = None
        if token.tag == "h2":
            heading = tokens[i + 1].content.strip().casefold()
            for key, names in _HEADINGS.items():
                if heading in names and key not in spans:
                    pending = (key, end)
                    break
    if pending:
        spans[pending[0]] = (pending[1], len(body.splitlines()))
    return spans


def read_cards(body: str, original: dict[str, Any]) -> dict[str, str]:
    spans = _spans(body)
    lines = body.splitlines()
    fields = {k: "" for k in _HEADINGS}
    fields["title"] = str(original.get("title") or "")
    if lines and lines[0].startswith("# "):
        fields["title"] = lines[0][2:].strip()
    if "summary" not in spans and "summary" not in _spans(original.get("markdown_content") or ""):
        fields["summary"] = str(original.get("summary") or "")
    for key, (start, end) in spans.items():
        rows = lines[start:end]
        if key in ("decisions", "risks"):
            rows = [_BULLET.sub("", line).strip() for line in rows]
            rows = [line for line in rows if line and line not in _EMPTY]
        fields[key] = "\n".join(rows).strip()
    return fields


def apply_cards(body: str, previous: dict[str, str], edited: dict[str, str]) -> str:
    spans = _spans(body)
    lines = body.splitlines(keepends=True)
    replacements = []
    for key, names in _HEADINGS.items():
        value = edited[key].strip()
        if value == previous[key]:
            continue
        if key in ("decisions", "risks"):
            values = [_BULLET.sub("", row).strip() for row in value.splitlines() if row.strip()]
            value = "\n".join(f"{n}. {row}" if key == "decisions" else f"- {row}"
                              for n, row in enumerate(values, 1))
        if key in spans:
            replacements.append((*spans[key], value))
        elif value:
            lines.append(f"\n\n## {names[0]}\n{value}\n")
    for start, end, value in sorted(replacements, reverse=True):
        if start and not lines[start - 1].endswith("\n"):
            lines[start - 1] += "\n"
        lines[start:end] = [value + "\n\n"]
    if edited["title"].strip() != previous["title"] and edited["title"].strip():
        heading = "# " + edited["title"].strip() + "\n"
        if lines and lines[0].startswith("# "):
            lines[0] = heading
        else:
            lines.insert(0, heading + "\n")
    return "".join(lines)


def _topics(content: str) -> list[dict[str, Any]]:
    topics = []
    for part in re.split(r"(?m)^###\s+", content):
        if not part.strip():
            continue
        heading, _, text = part.strip().partition("\n")
        title, _, stamp = heading.partition(" `(")
        topics.append({
            "title": title, "timestamp": stamp.rstrip(")`"),
            "summary": " ".join(row[2:] for row in text.splitlines() if row.startswith("> ")),
            "points": [_BULLET.sub("", row) for row in text.splitlines() if row.strip() and not row.startswith("> ")],
        })
    return topics


def revision_fields(body: str, original: dict[str, Any]) -> dict[str, Any]:
    """Keep all unedited structured metadata, including timestamps and speakers."""
    old = read_cards(original.get("markdown_content") or "", original)
    new = read_cards(body, original)
    payload = {"markdown_content": body, "title": original.get("title") or "", "summary": original.get("summary") or ""}
    for key in ("title", "summary"):
        if new[key] != old[key]:
            payload[key] = new[key]
    for key in ("sections", "decisions", "risks"):
        raw = original.get(key + "_json") or "[]"
        if new[key] != old[key]:
            if key == "sections":
                items = _topics(new[key])
            else:
                # Preserve unchanged objects, including fields omitted in the report.
                prior = dict(zip(old[key].splitlines(), json.loads(raw)))
                name = "decision" if key == "decisions" else "risk"
                items = [prior.get(line, {name: line}) for line in new[key].splitlines() if line]
            raw = json.dumps(items, ensure_ascii=False)
        payload[key + "_json"] = raw
    return payload

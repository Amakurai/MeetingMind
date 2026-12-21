"""Keep the editable fields and the generated Markdown in the same revision."""
from __future__ import annotations

from markdown_it import MarkdownIt

from app.models.entities import MinutesDocument, MinutesVersion


def summary_span(body: str) -> tuple[int, int] | None:
    """Body line range of a top-level summary, excluding fences and nested quotes."""
    if "摘要" not in body and "summary" not in body.lower():
        return None
    tokens = MarkdownIt("js-default").parse(body)
    start = None
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level or not token.map:
            continue
        if start is not None:
            return start, token.map[0]
        if token.tag == "h2" and tokens[i + 1].content.strip().casefold() in {
            "执行摘要", "摘要", "summary", "executive summary",
        }:
            start = token.map[1]
    return (start, len(body.splitlines())) if start is not None else None


def _section(body: str, span: tuple[int, int] | None) -> str | None:
    if span is None:
        return None
    return "".join(body.splitlines(keepends=True)[slice(*span)]).strip()


def apply_text_revision(
    doc: MinutesDocument, *, title: str | None, summary: str | None,
    markdown_content: str | None, translated_markdown: str | None,
    draft_base: MinutesVersion | None = None,
) -> bool:
    """Apply an edit from either editor. Only synchronize fields embedded in the report."""
    # On explicit "save my draft as a new version", distinguish field changes
    # against the original draft, not against a concurrent regeneration.
    base = draft_base or doc
    old = base.markdown_content or ""
    body = doc.markdown_content if markdown_content is None else markdown_content
    next_title = doc.title if title is None else title
    next_summary = doc.summary if summary is None else summary
    if (next_title, next_summary, body) == (doc.title, doc.summary, doc.markdown_content):
        if translated_markdown is not None:
            doc.translated_markdown = translated_markdown
        return False

    # Only synchronize the document heading when the old heading actually mirrors
    # the title. A user-authored first chapter may have an unrelated heading.
    lines = body.splitlines(keepends=True)
    if lines and lines[0].startswith("# ") and old.partition("\n")[0].rstrip() == f"# {base.title}":
        embedded = lines[0][2:].strip()
        if embedded and embedded != base.title:
            if next_title not in (embedded, base.title):
                raise ValueError("纪要标题和正文标题均已修改，请将两处标题改为一致后再保存。")
            next_title = embedded
        elif next_title != base.title:
            lines[0] = f"# {next_title}" + lines[0][len(lines[0].rstrip("\r\n")):]
    span = summary_span(body)
    if span is not None:
        embedded = _section(body, span)
        previous = _section(old, summary_span(old))
        if embedded != previous:
            if next_summary != base.summary and next_summary.strip() != embedded:
                raise ValueError("执行摘要和正文中的摘要均已修改，请将两处摘要改为一致后再保存。")
            next_summary = embedded or ""
        elif next_summary != base.summary:
            start, end = span
            newline = "\r\n" if "\r\n" in body else "\n"
            if start and not lines[start - 1].endswith(("\r", "\n")):
                lines[start - 1] += newline
            lines[start:end] = [next_summary.strip() + newline + newline]
    elif body.strip() and next_summary == base.summary and _section(old, summary_span(old)) == base.summary.strip():
        # A removed generated section must not reappear through its old mirror.
        next_summary = ""

    body = "".join(lines)
    doc.title = next_title
    doc.summary = next_summary
    if body != doc.markdown_content:
        doc.markdown_content = body
        if translated_markdown == doc.translated_markdown:
            translated_markdown = None
        doc.translated_markdown = translated_markdown
    elif translated_markdown is not None:
        doc.translated_markdown = translated_markdown
    return True

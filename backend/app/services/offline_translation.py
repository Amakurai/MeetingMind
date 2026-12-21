"""Optional OPUS-MT translation. Model loading is local and lazy, never a download."""

from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from app.core.config import get_bundle_dir

logger = logging.getLogger("meetingmind.translation")
_lock = Lock()
_PAIRS = {"zh-en", "en-zh"}
_CJK = re.compile(r"[\u3400-\u9fff]")
_NUMBER = r"\d+(?:[,.]\d+)*"
_LITERAL = (
    r"https?://[^\s|，。]+|[\w.+-]+@[\w.-]+\.\w+|"
    r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}(?::\d{2})?|"
    rf"(?:[$¥￥€£]|USD|CNY|RMB|EUR|GBP)\s*{_NUMBER}|"
    rf"{_NUMBER}\s*(?:[万亿千百]?(?:美元|日元|人民币|元|欧元|英镑)|dollars?\b|yuan\b|USD\b|CNY\b|[%％])"
)
_MARKER = re.compile(r"ZXQ(\d+)ZX", re.I)
_STRUCTURE = re.compile(
    r"(^[ \t]*(?:#{1,6}|>|[*+-]|\d+\.)[ \t]+|[|]|\x60[^\x60]*\x60|\[\d{1,2}:\d{2}(?::\d{2})?\]|\*\*"
    r"|《[^》\n]+》|（时间：\d{1,2}:\d{2}(?::\d{2})?）|\(Time: \d{1,2}:\d{2}(?::\d{2})?\))",
    re.M,
)
_LABELS = {
    "执行摘要": "Summary", "核心议题与章节要点": "Topics", "关键决议事项": "Decisions",
    "风险点与阻塞项": "Risks and blockers", "行动待办清单": "Action items",
    "待办事项": "Task", "负责人": "Owner", "优先级": "Priority", "截止日期": "Due",
    "待分配": "Unassigned", "待定": "TBD", "文字稿中未识别到明确风险。": "No explicit risks identified in the transcript.",
    "文字稿中未识别到明确决议。": "No explicit decisions identified in the transcript.",
}
_REVERSE_LABELS = {v: k for k, v in _LABELS.items()}
_PRIORITY = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}


def model_path(source: str, target: str) -> Path | None:
    direction = "-".join(lang.lower().replace("_", "-").split("-")[0] for lang in (source, target))
    if direction not in _PAIRS:
        return None
    root = os.getenv("MEETINGMIND_TRANSLATION_DIR", "").strip()
    path = (Path(root).expanduser() if root else get_bundle_dir() / "translation") / direction
    return path if (path / "model.bin").is_file() else None


@lru_cache(maxsize=1)
def _load(path: Path):
    import ctranslate2
    import sentencepiece

    translator = ctranslate2.Translator(str(path), device="cpu", compute_type="int8", intra_threads=4)
    # Load bytes to handle Unicode folder names on Windows.
    src, tgt = (sentencepiece.SentencePieceProcessor(model_proto=(path / f"{name}.spm").read_bytes())
                for name in ("source", "target"))
    return translator, src, tgt


def _infer(path: Path, phrases: list[str]) -> list[str]:
    if not phrases:
        return []
    with _lock:
        translator, src, tgt = _load(path)
        prefix = [">>cmn_Hans<<"] if path.name == "en-zh" else []
        batches = [prefix + src.encode(phrase, out_type=str) for phrase in phrases]
        results = translator.translate_batch(
            batches, beam_size=3, replace_unknowns=True, max_batch_size=12,
            max_input_length=0, max_decoding_length=384,
        )
        return [tgt.decode(r.hypotheses[0]).strip() for r in results]


def _terms(glossary: list[dict[str, Any]], to_en: bool) -> dict[str, str]:
    terms = {}
    for item in glossary[:100]:
        source = str(item.get("source_term") or "").strip()
        target = str(item.get("target_term") or "").strip()
        if not source or not target or len(source) > 120 or len(target) > 120:
            continue
        if bool(_CJK.search(source)) != to_en and bool(_CJK.search(target)) == to_en:
            source, target = target, source
        if bool(_CJK.search(source)) == to_en:
            terms.setdefault(source.casefold(), target)
    return terms


def _chunks(text: str):
    # OPUS-MT expects sentence-sized inputs. In particular, an entire summary
    # as one input can lose its last sentence even below the token limit.
    for sentence in re.split(r"(?<=[。！？])|(?<=[.!?])(?=\s+[A-Z])", text):
        yield from _bounded_chunks(sentence)


def _bounded_chunks(text: str):
    while len(text) > 220:
        cut = max(text.rfind(c, 0, 220) for c in "。；！？.?! \t，,") + 1
        cut = cut if cut >= 60 else 220
        yield text[:cut]
        text = text[cut:]
    yield text


def _translate(content: str, path: Path, glossary: list[dict[str, Any]]) -> str:
    to_en = path.name == "zh-en"
    labels = _LABELS if to_en else _REVERSE_LABELS
    terms = _terms(glossary, to_en)
    patterns = [_LITERAL]
    for term in sorted(terms, key=len, reverse=True):
        literal = re.escape(term)
        patterns.append(literal if _CJK.search(term) else rf"(?<![a-z0-9]){literal}(?![a-z0-9])")
    protected = re.compile("|".join(patterns), re.I)
    parts: list[str] = []
    placeholders: list[tuple[int, str, str, list[str]]] = []
    fence = ""
    meeting_name = ""
    suffix, replacement = (" - 会议纪要", " - Minutes") if to_en else (" - Minutes", " - 会议纪要")

    for line in content.splitlines(keepends=True):
        # Meeting names can be mixed-language proper nouns. Only localize
        # the system suffix of the generated top-level heading.
        heading = line.rstrip("\r\n")
        if not fence and heading.startswith("# ") and heading.endswith(suffix):
            meeting_name = heading[2:-len(suffix)]
            parts.append(heading.removesuffix(suffix) + replacement + line[len(heading):])
            continue
        start = line.lstrip()[:3]
        if fence or start in ("\x60\x60\x60", "~~~"):
            parts.append(line)
            if not fence:
                fence = start
            elif start == fence:
                fence = ""
            continue
        if meeting_name and not to_en and line.startswith(meeting_name + " — "):
            parts.append(f"《{meeting_name}》")
            line = line[len(meeting_name) + 3:]
        is_table = line.lstrip().startswith("|")
        for i, fragment in enumerate(_STRUCTURE.split(line)):
            if i % 2:
                if fragment.startswith("（时间："):
                    fragment = " (Time: " + fragment[4:-1] + ")"
                elif fragment.startswith("(Time: "):
                    fragment = "（时间：" + fragment[7:-1] + "）"
                parts.append(fragment)
                continue
            for chunk in _chunks(fragment):
                text = chunk.strip()
                if not text:
                    if chunk:
                        parts.append(chunk)
                    continue
                leading = chunk[:len(chunk) - len(chunk.lstrip())]
                trailing = chunk[len(chunk.rstrip()):]
                if leading:
                    parts.append(leading)
                if is_table and text in _PRIORITY:
                    parts.append(text if to_en else _PRIORITY[text])
                elif text in labels:
                    parts.append(labels[text])
                elif text.casefold() in terms:
                    parts.append(terms[text.casefold()])
                elif _MARKER.search(text):
                    parts.append(text)
                else:
                    values: list[str] = []

                    def mask(match: re.Match) -> str:
                        raw = match.group()
                        value = terms.get(raw.casefold(), raw)
                        if to_en and re.fullmatch(_NUMBER + r"\s*元", raw):
                            value = raw[:-1].strip() + " yuan"
                        elif not to_en and raw.lower().endswith("yuan"):
                            value = raw[:-4].strip() + "元"
                        values.append(value)
                        return f" ZXQ{len(values) - 1}ZX "

                    masked = protected.sub(mask, text).strip()
                    remaining = _MARKER.sub("", masked)
                    needs_translation = _CJK.search(remaining) if to_en else re.search("[A-Za-z]", remaining)
                    if needs_translation:
                        placeholders.append((len(parts), text, masked, values))
                        parts.append(text)
                    else:
                        parts.append(protected.sub(lambda m: terms.get(m.group().casefold(), m.group()), text))
                if trailing:
                    parts.append(trailing)

    phrases = list(dict.fromkeys(masked for _, _, masked, _ in placeholders))
    outputs = dict(zip(phrases, _infer(path, phrases), strict=True))
    for idx, original, masked, values in placeholders:
        translated = outputs[masked]
        # Reject lost, duplicated or fabricated placeholders instead of guessing
        # which currency, date or glossary entry belongs in the result.
        marker_ids = sorted(int(m) for m in _MARKER.findall(translated))
        if (marker_ids != list(range(len(values))) or not translated or len(translated) > 12 * len(original) + 80
                or "|" in translated):
            parts[idx] = ("[Check original] " if to_en else "[请核对原文] ") + original
            continue
        translated = _MARKER.sub(lambda m: values[int(m[1])], translated)
        if to_en and idx > 0 and parts[idx - 1].endswith(("。", ".", "!", "?", "》")):
            translated = " " + translated
        parts[idx] = translated
    return "".join(parts)


def translate_local(content: str, source: str, target: str, glossary: list[dict[str, Any]]) -> str | None:
    path = model_path(source, target)
    if path is None:
        return None
    try:
        return _translate(content, path, glossary)
    except Exception as exc:
        logger.warning("Local translation unavailable (%s)", type(exc).__name__)
        return None

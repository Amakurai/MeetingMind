"""Hybrid RAG retrieval engine and unified 5-source meeting knowledge service.

Pure-Python implementation (no C-extension dependencies) combining:
- Chinese/English mixed tokenizer (protected technical terms, camelCase splitting,
  lightweight English stemming, CJK bigrams + filtered unigrams)
- Markdown-heading & paragraph-aware chunker with configurable overlap & provenance
- Hybrid scoring: BM25 (0.55) + TF-IDF cosine similarity (0.45), with optional
  OpenAI-compatible Embedding API reranking when configured in runtime settings
- Unified indexing across all 5 meeting knowledge sources:
  1. project_doc        (KnowledgeDocument with category != 'historical_minutes')
  2. historical_minutes (KnowledgeDocument category='historical_minutes' + published MinutesDocument)
  3. glossary           (GlossaryTerm)
  4. participant        (Participant)
  5. template           (MeetingTemplate)
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Optional
import unicodedata

import httpx
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload

from app.core.config import get_runtime_settings, utc_now
from app.models.entities import (
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingTemplate,
    MinutesDocument,
    Organization,
    Participant,
    TranscriptSegment,
)

logger = logging.getLogger("meetingmind.rag")

ALL_KNOWLEDGE_CATEGORIES: tuple[str, ...] = (
    "project_doc",
    "historical_minutes",
    "glossary",
    "participant",
    "template",
)

SCENE_KEYWORDS: dict[str, str] = {
    "meeting": "企业会议 周会 技术评审 研发对齐 meeting",
    "classroom": "高校课堂 课程 教学 讲座 笔记 classroom",
    "interview": "客户访谈 需求调研 用户访谈 投研 interview",
}

BUILTIN_PROTECTED_TERMS: tuple[str, ...] = (
    "hybrid rag",
    "text-to-sql",
    "tf-idf",
    "kv cache",
    "speaker diarization",
    "prompt engineering",
    "flashattention",
    "meetingmind",
    "fastapi",
    "websocket",
    "sqlite",
    "postgresql",
    "whisper",
    "bm25",
    "sse",
    "vad",
    "asr",
    "rag",
    "llm",
    "poc",
    "sla",
    "prd",
    "api",
    "wav",
    "srt",
    "react",
    "typescript",
    "pagedattention",
)

EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)

ZH_SINGLE_STOPWORDS: frozenset[str] = frozenset(
    {
        "的",
        "了",
        "在",
        "是",
        "我",
        "有",
        "和",
        "就",
        "不",
        "都",
        "一",
        "个",
        "上",
        "也",
        "很",
        "到",
        "说",
        "要",
        "去",
        "你",
        "着",
        "没",
        "看",
        "这",
        "那",
        "与",
        "及",
        "等",
        "为",
        "之",
        "把",
        "被",
        "让",
        "从",
        "对",
        "以",
        "或",
        "而",
        "并",
        "但",
        "如",
        "将",
        "已",
        "可",
        "于",
        "呢",
        "吗",
        "吧",
        "啊",
        "嗯",
        "哦",
        "嘛",
    }
)

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*")
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ALIAS_SPLIT_RE = re.compile(r"[,，;；|/\n]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?\n])\s*")


def _is_ascii_alnum(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9")


def _normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def _split_aliases(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    items: list[str] = []
    for part in _ALIAS_SPLIT_RE.split(raw):
        cleaned = part.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            items.append(cleaned)
    return items


def _stem_en(word: str) -> str:
    """Lightweight deterministic English stemmer without external dependencies."""
    w = word.lower()
    if len(w) <= 3 or any(ch.isdigit() for ch in w):
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("sses") and len(w) > 5:
        return w[:-2]
    if w.endswith("ing") and len(w) > 5:
        stem = w[:-3]
        if len(stem) >= 3 and stem[-1] == stem[-2] and stem[-1] not in "lsz":
            stem = stem[:-1]
        return stem
    if w.endswith("ed") and len(w) > 4:
        stem = w[:-2]
        if len(stem) >= 3 and stem[-1] == stem[-2] and stem[-1] not in "lsz":
            stem = stem[:-1]
        return stem
    if w.endswith("tion") and len(w) > 6:
        return w[:-3]
    if w.endswith("ment") and len(w) > 6:
        return w[:-4]
    if w.endswith("ness") and len(w) > 6:
        return w[:-4]
    if w.endswith("es") and len(w) > 4 and w[-3] in ("s", "x", "z", "h"):
        return w[:-2]
    if w.endswith("s") and not w.endswith("ss") and not w.endswith("us") and len(w) > 3:
        return w[:-1]
    return w


@lru_cache(maxsize=2048)
def _build_term_pattern(term: str) -> re.Pattern[str]:
    """Compile case-insensitive regex with smart ASCII boundaries around ASCII edges (LRU-cached)."""
    escaped = re.escape(term)
    prefix = r"(?<![A-Za-z0-9])" if term and _is_ascii_alnum(term[0]) else ""
    suffix = r"(?![A-Za-z0-9])" if term and _is_ascii_alnum(term[-1]) else ""
    return re.compile(f"{prefix}{escaped}{suffix}", re.IGNORECASE)


def tokenize(
    text: str,
    protected_terms: Optional[set[str]] = None,
) -> list[str]:
    """Tokenize mixed Chinese-English text with protected domain terms, stemming, and CJK n-grams."""
    if not text:
        return []

    norm = _normalize_text(text)
    lower = norm.lower()
    tokens: list[str] = []

    # 1. Protected technical / domain terms (emit normalized phrase token)
    candidates = protected_terms if protected_terms is not None else set(BUILTIN_PROTECTED_TERMS)
    for term in candidates:
        if len(term) < 2:
            continue
        if term in lower:
            if _build_term_pattern(term).search(norm):
                tokens.append(f"__term__:{term}")

    # 2. English & alphanumeric tokens (with hyphen/dot subparts, camelCase split, and stemming)
    for match in _ASCII_WORD_RE.finditer(norm):
        raw_word = match.group(0)
        low_word = raw_word.lower()
        if low_word in EN_STOPWORDS:
            continue

        # Emit full normalized token
        if len(low_word) >= 2 or low_word.isdigit():
            tokens.append(low_word)
            stemmed = _stem_en(low_word)
            if stemmed != low_word and len(stemmed) >= 2:
                tokens.append(stemmed)

        # Split compound words on ._ -
        if any(sep in raw_word for sep in ("-", "_", ".")):
            for part in re.split(r"[-_.]", raw_word):
                p_low = part.lower()
                if len(p_low) >= 2 and p_low not in EN_STOPWORDS and p_low != low_word:
                    tokens.append(p_low)
                    p_stem = _stem_en(p_low)
                    if p_stem != p_low and len(p_stem) >= 2:
                        tokens.append(p_stem)

        # Split CamelCase identifiers (e.g. FlashAttention -> flash, attention)
        camel_parts = _CAMEL_SPLIT_RE.findall(raw_word)
        if len(camel_parts) > 1:
            for cp in camel_parts:
                c_low = cp.lower()
                if len(c_low) >= 2 and c_low not in EN_STOPWORDS and c_low != low_word:
                    tokens.append(c_low)
                    c_stem = _stem_en(c_low)
                    if c_stem != c_low and len(c_stem) >= 2:
                        tokens.append(c_stem)

    # 3. Chinese CJK runs: bigrams + filtered unigrams
    for run in _CJK_RUN_RE.findall(norm):
        length = len(run)
        if length == 1:
            if run not in ZH_SINGLE_STOPWORDS:
                tokens.append(run)
            continue
        # Bigrams capture almost all Chinese lexical semantics cleanly
        for i in range(length - 1):
            tokens.append(run[i : i + 2])
        # Filtered unigrams handle single-char queries and surnames
        for ch in run:
            if ch not in ZH_SINGLE_STOPWORDS:
                tokens.append(ch)

    return tokens


def chunk_text(
    text: str,
    chunk_size: int = 450,
    overlap: int = 80,
) -> list[dict[str, Any]]:
    """Split text into paragraph/heading-aware overlapping chunks with provenance offsets."""
    cleaned = _normalize_text(text).replace("\r\n", "\n").strip()
    if not cleaned:
        return []

    chunk_size = max(120, chunk_size)
    overlap = max(0, min(overlap, chunk_size // 2))

    # Parse into structured heading-tagged blocks while keeping character offsets
    lines = cleaned.split("\n")
    blocks: list[dict[str, Any]] = []
    current_heading = ""
    buf_lines: list[str] = []
    buf_start = 0
    cursor = 0

    def _flush_buf(end_pos: int) -> None:
        if not buf_lines:
            return
        body = "\n".join(buf_lines).strip()
        if body:
            blocks.append(
                {
                    "heading": current_heading,
                    "text": body,
                    "char_start": buf_start,
                    "char_end": end_pos,
                }
            )
        buf_lines.clear()

    for line in lines:
        line_len = len(line)
        heading_match = _HEADING_RE.match(line.strip())
        if heading_match:
            _flush_buf(cursor)
            current_heading = heading_match.group(2).strip()
            buf_start = cursor
            buf_lines.append(line.strip())
        elif not line.strip():
            _flush_buf(cursor)
            buf_start = cursor + line_len + 1
        else:
            if not buf_lines:
                buf_start = cursor
            buf_lines.append(line)
        cursor += line_len + 1
    _flush_buf(len(cleaned))

    if not blocks:
        return [
            {
                "chunk_index": 0,
                "total_chunks": 1,
                "text": cleaned,
                "section_heading": "",
                "char_start": 0,
                "char_end": len(cleaned),
            }
        ]

    # Pack blocks into chunks respecting heading transitions and chunk_size with overlap
    raw_chunks: list[dict[str, Any]] = []
    acc_parts: list[str] = []
    acc_heading = blocks[0]["heading"]
    acc_start = blocks[0]["char_start"]
    acc_end = blocks[0]["char_end"]
    acc_len = 0

    def _emit_acc() -> None:
        nonlocal acc_len
        if not acc_parts:
            return
        joined = "\n\n".join(acc_parts).strip()
        if joined:
            raw_chunks.append(
                {
                    "text": joined,
                    "section_heading": acc_heading,
                    "char_start": acc_start,
                    "char_end": acc_end,
                }
            )
        acc_parts.clear()
        acc_len = 0

    for blk in blocks:
        blk_text = blk["text"]
        blk_heading = blk["heading"]

        # If heading changes and accumulated text is substantial, start a fresh chunk
        if acc_parts and blk_heading != acc_heading and acc_len >= chunk_size // 2:
            prev_tail = ("\n\n".join(acc_parts))[-overlap:].strip() if overlap > 0 else ""
            _emit_acc()
            acc_heading = blk_heading
            acc_start = blk["char_start"]
            if prev_tail and len(blk_text) + len(prev_tail) <= chunk_size:
                acc_parts.append(prev_tail)
                acc_len = len(prev_tail)

        # If single block exceeds chunk_size, split by sentences with overlap
        if len(blk_text) > chunk_size:
            if acc_parts:
                _emit_acc()
            sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(blk_text) if s.strip()]
            if not sentences:
                sentences = [blk_text]

            sub_buf = ""
            sub_offset = blk["char_start"]
            for sent in sentences:
                # Hard slice ultra-long sentence without punctuation
                if len(sent) > chunk_size:
                    if sub_buf:
                        raw_chunks.append(
                            {
                                "text": sub_buf.strip(),
                                "section_heading": blk_heading,
                                "char_start": sub_offset,
                                "char_end": min(blk["char_end"], sub_offset + len(sub_buf)),
                            }
                        )
                        sub_offset += max(1, len(sub_buf) - overlap)
                        sub_buf = ""
                    step = max(1, chunk_size - overlap)
                    for pos in range(0, len(sent), step):
                        piece = sent[pos : pos + chunk_size].strip()
                        if piece:
                            raw_chunks.append(
                                {
                                    "text": piece,
                                    "section_heading": blk_heading,
                                    "char_start": min(blk["char_end"], sub_offset + pos),
                                    "char_end": min(blk["char_end"], sub_offset + pos + len(piece)),
                                }
                            )
                        if pos + chunk_size >= len(sent):
                            break
                    sub_offset = min(blk["char_end"], sub_offset + len(sent))
                    continue

                if sub_buf and len(sub_buf) + 1 + len(sent) > chunk_size:
                    raw_chunks.append(
                        {
                            "text": sub_buf.strip(),
                            "section_heading": blk_heading,
                            "char_start": sub_offset,
                            "char_end": min(blk["char_end"], sub_offset + len(sub_buf)),
                        }
                    )
                    tail = sub_buf[-overlap:].strip() if overlap > 0 else ""
                    sub_offset += max(1, len(sub_buf) - len(tail))
                    sub_buf = f"{tail} {sent}".strip() if tail else sent
                else:
                    sub_buf = f"{sub_buf} {sent}".strip() if sub_buf else sent

            if sub_buf.strip():
                raw_chunks.append(
                    {
                        "text": sub_buf.strip(),
                        "section_heading": blk_heading,
                        "char_start": sub_offset,
                        "char_end": blk["char_end"],
                    }
                )
            acc_heading = blk_heading
            acc_start = blk["char_end"]
            acc_end = blk["char_end"]
            continue

        # Standard block accumulation
        if acc_parts and acc_len + len(blk_text) + 2 > chunk_size:
            prev_text = "\n\n".join(acc_parts)
            prev_tail = prev_text[-overlap:].strip() if overlap > 0 else ""
            _emit_acc()
            acc_heading = blk_heading
            acc_start = blk["char_start"]
            if prev_tail and prev_tail != blk_text and len(prev_tail) + len(blk_text) + 2 <= chunk_size:
                acc_parts.append(prev_tail)
                acc_len = len(prev_tail)

        if not acc_parts:
            acc_heading = blk_heading
            acc_start = blk["char_start"]
        acc_parts.append(blk_text)
        acc_len += len(blk_text) + 2
        acc_end = blk["char_end"]

    _emit_acc()

    total = len(raw_chunks)
    for idx, ch in enumerate(raw_chunks):
        ch["chunk_index"] = idx
        ch["total_chunks"] = total
    return raw_chunks


@dataclass
class _IndexedChunk:
    chunk_key: str
    source_type: str  # project_doc | historical_minutes | glossary | participant | template
    origin: str  # knowledge_document | minutes_document | glossary_term | participant | meeting_template
    source_id: int
    title: str
    text: str
    search_text: str
    organization_id: Optional[int]
    full_content_preview: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    tokens: list[str] = field(default_factory=list)
    tf: Counter[str] = field(default_factory=Counter)
    title_tokens: set[str] = field(default_factory=set)
    alias_phrases: list[str] = field(default_factory=list)
    tfidf_vec: dict[str, float] = field(default_factory=dict)
    content_hash: str = ""


def _make_full_preview(text: str, max_len: int = 1200) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len].rstrip() + "..."


MAX_EMBEDDING_CACHE_SIZE = 2048


class HybridKnowledgeIndex:
    """In-memory hybrid BM25 + TF-IDF (+ optional Embedding) index across 5 knowledge sources."""

    def __init__(self, max_embedding_cache_size: int = MAX_EMBEDDING_CACHE_SIZE) -> None:
        self._lock = threading.RLock()
        self.chunks: list[_IndexedChunk] = []
        self.postings: dict[str, list[int]] = defaultdict(list)
        self.df: dict[str, int] = {}
        self.bm25_idf: dict[str, float] = {}
        self.tfidf_idf: dict[str, float] = {}
        self.avg_doc_len: float = 1.0
        self.protected_terms: set[str] = set(BUILTIN_PROTECTED_TERMS)
        self.fingerprint: Optional[tuple[Any, ...]] = None
        self._cache_version: int = 0
        self._built_version: int = -1
        self.indexed_at: Optional[str] = None
        self.entity_counts: dict[str, int] = {c: 0 for c in ALL_KNOWLEDGE_CATEGORIES}
        self.chunk_counts: dict[str, int] = {c: 0 for c in ALL_KNOWLEDGE_CATEGORIES}
        self.hot_tags: list[dict[str, Any]] = []
        self.glossary_by_category: list[dict[str, Any]] = []
        self.template_by_scene: list[dict[str, Any]] = []
        self.avg_chunk_length: float = 0.0
        # Bounded LRU cache for external embeddings keyed by (model, content_hash)
        self._max_embedding_cache_size: int = max(1, max_embedding_cache_size)
        self._embedding_cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()

    def compute_db_fingerprint(self, db: Session) -> tuple[Any, ...]:
        """Compute lightweight metadata fingerprint (single scalar query + monotonic cache version)."""
        bind = db.get_bind()
        bind_sig = (id(bind), str(getattr(bind, "url", "")))

        meta_row = db.execute(
            select(
                select(func.count(KnowledgeDocument.id)).scalar_subquery(),
                select(func.max(KnowledgeDocument.id)).scalar_subquery(),
                select(func.max(KnowledgeDocument.updated_at)).scalar_subquery(),
                select(func.count(MinutesDocument.id)).scalar_subquery(),
                select(
                    func.coalesce(
                        func.sum(case((MinutesDocument.status == "published", 1), else_=0)),
                        0,
                    )
                ).scalar_subquery(),
                select(func.max(MinutesDocument.id)).scalar_subquery(),
                select(func.max(MinutesDocument.updated_at)).scalar_subquery(),
                select(func.count(GlossaryTerm.id)).scalar_subquery(),
                select(func.max(GlossaryTerm.id)).scalar_subquery(),
                select(func.count(Participant.id)).scalar_subquery(),
                select(func.max(Participant.id)).scalar_subquery(),
                select(func.count(MeetingTemplate.id)).scalar_subquery(),
                select(func.max(MeetingTemplate.id)).scalar_subquery(),
            )
        ).first()

        return (
            self._cache_version,
            bind_sig,
            tuple(meta_row or ()),
        )

    def ensure_fresh(self, db: Session) -> None:
        with self._lock:
            fp = self.compute_db_fingerprint(db)
            if (
                self._built_version != self._cache_version
                or self.fingerprint != fp
                or self.indexed_at is None
            ):
                self.rebuild(db, precomputed_fingerprint=fp)

    def invalidate(self) -> int:
        """Advance monotonic cache version so equal-length & cross-router edits rebuild immediately."""
        with self._lock:
            self._cache_version += 1
            self.fingerprint = None
            return self._cache_version

    def rebuild(
        self,
        db: Session,
        precomputed_fingerprint: Optional[tuple[Any, ...]] = None,
    ) -> dict[str, Any]:
        """Rebuild the full hybrid index from SQLite across all 5 knowledge sources."""
        with self._lock:
            # Load all 5 knowledge sources
            docs = (
                db.query(KnowledgeDocument)
                .options(joinedload(KnowledgeDocument.organization))
                .order_by(KnowledgeDocument.id.asc())
                .all()
            )
            published_minutes = (
                db.query(MinutesDocument)
                .options(joinedload(MinutesDocument.meeting))
                .filter(MinutesDocument.status == "published")
                .order_by(MinutesDocument.id.asc())
                .all()
            )
            glossary_terms = (
                db.query(GlossaryTerm)
                .options(joinedload(GlossaryTerm.organization))
                .order_by(GlossaryTerm.id.asc())
                .all()
            )
            participants = (
                db.query(Participant)
                .options(joinedload(Participant.organization))
                .order_by(Participant.id.asc())
                .all()
            )
            templates = db.query(MeetingTemplate).order_by(MeetingTemplate.id.asc()).all()

            # Build dynamic protected term vocabulary from built-in terms + glossary + participant names
            protected = set(BUILTIN_PROTECTED_TERMS)
            for term in glossary_terms:
                if term.source_term and len(term.source_term.strip()) >= 2:
                    protected.add(_normalize_text(term.source_term).strip().lower())
                if term.target_term and len(term.target_term.strip()) >= 2:
                    protected.add(_normalize_text(term.target_term).strip().lower())
                for alias in _split_aliases(term.aliases):
                    if len(alias) >= 2:
                        protected.add(_normalize_text(alias).lower())
            for p in participants:
                if p.name and len(p.name.strip()) >= 2:
                    protected.add(_normalize_text(p.name).strip().lower())
                for alias in _split_aliases(p.aliases):
                    if len(alias) >= 2:
                        protected.add(_normalize_text(alias).lower())

            new_chunks: list[_IndexedChunk] = []
            entity_counts = {c: 0 for c in ALL_KNOWLEDGE_CATEGORIES}
            chunk_counts = {c: 0 for c in ALL_KNOWLEDGE_CATEGORIES}
            tag_counter: Counter[str] = Counter()
            glossary_cat_counter: Counter[str] = Counter()
            template_scene_counter: Counter[str] = Counter()

            def _add_chunk(chunk: _IndexedChunk) -> None:
                chunk.tokens = tokenize(chunk.search_text, protected)
                chunk.tf = Counter(chunk.tokens)
                chunk.title_tokens = set(tokenize(chunk.title, protected))
                chunk.content_hash = hashlib.sha1(chunk.search_text.encode("utf-8")).hexdigest()[:16]
                if not chunk.full_content_preview:
                    chunk.full_content_preview = _make_full_preview(chunk.text, max_len=1200)
                new_chunks.append(chunk)
                chunk_counts[chunk.source_type] += 1

            # 1 & 2a. KnowledgeDocuments -> project_doc / historical_minutes
            for doc in docs:
                source_type = (
                    "historical_minutes" if doc.category == "historical_minutes" else "project_doc"
                )
                entity_counts[source_type] += 1
                for tg in _split_aliases(doc.tags):
                    tag_counter[tg] += 1
                org_name = doc.organization.name if doc.organization else None
                raw_body = (doc.content or "").strip() or doc.title
                full_preview = _make_full_preview(raw_body, max_len=1200)
                doc_chunks = chunk_text(raw_body, chunk_size=450, overlap=80)
                if not doc_chunks:
                    doc_chunks = [
                        {
                            "chunk_index": 0,
                            "total_chunks": 1,
                            "text": doc.title,
                            "section_heading": "",
                            "char_start": 0,
                            "char_end": len(doc.title),
                        }
                    ]
                for ch in doc_chunks:
                    heading_prefix = f"{ch['section_heading']}\n" if ch["section_heading"] else ""
                    search_text = "\n".join(
                        part
                        for part in [
                            doc.title,
                            doc.tags,
                            heading_prefix.strip(),
                            ch["text"],
                            doc.source_filename or "",
                        ]
                        if part
                    )
                    _add_chunk(
                        _IndexedChunk(
                            chunk_key=f"kb_doc:{doc.id}:c{ch['chunk_index']}",
                            source_type=source_type,
                            origin="knowledge_document",
                            source_id=doc.id,
                            title=doc.title,
                            text=ch["text"],
                            search_text=search_text,
                            organization_id=doc.organization_id,
                            full_content_preview=full_preview,
                            metadata={
                                "origin": "knowledge_document",
                                "doc_category": doc.category,
                                "organization_id": doc.organization_id,
                                "organization_name": org_name,
                                "meeting_id": doc.meeting_id,
                                "tags": doc.tags,
                                "source_filename": doc.source_filename,
                                "section_heading": ch["section_heading"],
                                "chunk_index": ch["chunk_index"],
                                "total_chunks": ch["total_chunks"],
                                "char_start": ch["char_start"],
                                "char_end": ch["char_end"],
                            },
                            alias_phrases=_split_aliases(doc.tags),
                        )
                    )

            # 2b. Published MinutesDocument -> historical_minutes (skip meetings already archived in knowledge_documents)
            archived_meeting_ids = {
                d.meeting_id
                for d in docs
                if d.category == "historical_minutes" and d.meeting_id is not None
            }
            for mdoc in published_minutes:
                if mdoc.meeting_id in archived_meeting_ids:
                    continue
                entity_counts["historical_minutes"] += 1
                meeting = mdoc.meeting
                org_id = meeting.organization_id if meeting else None
                meeting_title = meeting.title if meeting else mdoc.title

                body_parts = []
                if mdoc.summary:
                    body_parts.append(f"摘要：{mdoc.summary}")
                if mdoc.markdown_content:
                    body_parts.append(mdoc.markdown_content)
                else:
                    for label, raw_json in (
                        ("决议事项", mdoc.decisions_json),
                        ("风险点", mdoc.risks_json),
                    ):
                        try:
                            items = json.loads(raw_json or "[]")
                            if items:
                                body_parts.append(f"{label}：" + "；".join(str(x) for x in items))
                        except Exception:
                            pass
                full_body = "\n\n".join(body_parts).strip() or mdoc.title
                full_preview = _make_full_preview(full_body, max_len=1200)
                min_chunks = chunk_text(full_body, chunk_size=450, overlap=80)
                if not min_chunks:
                    min_chunks = [
                        {
                            "chunk_index": 0,
                            "total_chunks": 1,
                            "text": full_body,
                            "section_heading": "",
                            "char_start": 0,
                            "char_end": len(full_body),
                        }
                    ]
                for ch in min_chunks:
                    search_text = "\n".join(
                        part for part in [mdoc.title, meeting_title, ch["section_heading"], ch["text"]] if part
                    )
                    _add_chunk(
                        _IndexedChunk(
                            chunk_key=f"minutes_doc:{mdoc.id}:c{ch['chunk_index']}",
                            source_type="historical_minutes",
                            origin="minutes_document",
                            source_id=mdoc.id,
                            title=mdoc.title,
                            text=ch["text"],
                            search_text=search_text,
                            organization_id=org_id,
                            full_content_preview=full_preview,
                            metadata={
                                "origin": "minutes_document",
                                "minutes_id": mdoc.id,
                                "meeting_id": mdoc.meeting_id,
                                "meeting_title": meeting_title,
                                "version": mdoc.current_version,
                                "status": mdoc.status,
                                "organization_id": org_id,
                                "section_heading": ch["section_heading"],
                                "chunk_index": ch["chunk_index"],
                                "total_chunks": ch["total_chunks"],
                                "char_start": ch["char_start"],
                                "char_end": ch["char_end"],
                            },
                        )
                    )

            # 3. GlossaryTerm -> glossary
            for term in glossary_terms:
                entity_counts["glossary"] += 1
                glossary_cat_counter[(term.category or "").strip() or "通用"] += 1
                aliases = _split_aliases(term.aliases)
                title = (
                    f"{term.source_term} ({term.target_term})"
                    if term.target_term
                    else term.source_term
                )
                text_lines = [f"标准术语：{term.source_term}"]
                if term.target_term:
                    text_lines.append(f"中文/译词：{term.target_term}")
                if aliases:
                    text_lines.append(f"常见误识别别名：{', '.join(aliases)}")
                if term.category:
                    text_lines.append(f"分类：{term.category}")
                if term.description:
                    text_lines.append(f"释义：{term.description}")
                display_text = " | ".join(text_lines)
                search_text = "\n".join(
                    [
                        term.source_term,
                        term.target_term,
                        " ".join(aliases),
                        term.category,
                        term.description,
                    ]
                )
                _add_chunk(
                    _IndexedChunk(
                        chunk_key=f"glossary:{term.id}:c0",
                        source_type="glossary",
                        origin="glossary_term",
                        source_id=term.id,
                        title=title,
                        text=display_text,
                        search_text=search_text,
                        organization_id=term.organization_id,
                        metadata={
                            "origin": "glossary_term",
                            "source_term": term.source_term,
                            "target_term": term.target_term,
                            "aliases": aliases,
                            "category": term.category,
                            "description": term.description,
                            "organization_id": term.organization_id,
                            "chunk_index": 0,
                            "total_chunks": 1,
                        },
                        alias_phrases=[term.source_term, term.target_term, *aliases],
                    )
                )

            # 4. Participant -> participant
            for p in participants:
                entity_counts["participant"] += 1
                aliases = _split_aliases(p.aliases)
                org_name = p.organization.name if p.organization else ""
                title = f"{p.name} · {p.role_title}" if p.role_title else p.name
                parts = [f"姓名：{p.name}"]
                if p.department:
                    parts.append(f"部门：{p.department}")
                if p.role_title:
                    parts.append(f"职位：{p.role_title}")
                if aliases:
                    parts.append(f"别名：{', '.join(aliases)}")
                if p.expertise:
                    parts.append(f"专长：{p.expertise}")
                if p.email:
                    parts.append(f"邮箱：{p.email}")
                display_text = " | ".join(parts)
                search_text = "\n".join(
                    [p.name, " ".join(aliases), p.role_title, p.department, p.expertise, p.email, org_name]
                )
                _add_chunk(
                    _IndexedChunk(
                        chunk_key=f"participant:{p.id}:c0",
                        source_type="participant",
                        origin="participant",
                        source_id=p.id,
                        title=title,
                        text=display_text,
                        search_text=search_text,
                        organization_id=p.organization_id,
                        metadata={
                            "origin": "participant",
                            "name": p.name,
                            "email": p.email,
                            "role_title": p.role_title,
                            "department": p.department,
                            "aliases": aliases,
                            "expertise": p.expertise,
                            "organization_id": p.organization_id,
                            "organization_name": org_name or None,
                            "chunk_index": 0,
                            "total_chunks": 1,
                        },
                        alias_phrases=[p.name, *aliases],
                    )
                )

            # 5. MeetingTemplate -> template
            for tpl in templates:
                entity_counts["template"] += 1
                template_scene_counter[(tpl.scene_type or "").strip() or "meeting"] += 1
                parsed_sections: list[Any] = []
                try:
                    raw_sec = json.loads(tpl.sections_schema or "[]")
                    if isinstance(raw_sec, list):
                        parsed_sections = raw_sec
                except Exception:
                    parsed_sections = []

                section_strs: list[str] = []
                for sec in parsed_sections:
                    if isinstance(sec, dict):
                        stitle = str(sec.get("title") or sec.get("key") or "").strip()
                        sdesc = str(sec.get("description") or "").strip()
                        if stitle:
                            section_strs.append(f"{stitle}({sdesc})" if sdesc else stitle)
                    elif sec:
                        section_strs.append(str(sec))

                scene_hint = SCENE_KEYWORDS.get(tpl.scene_type, tpl.scene_type)
                parts = [f"模板：{tpl.name}", f"适用场景：{tpl.scene_type}"]
                if tpl.description:
                    parts.append(f"说明：{tpl.description}")
                if section_strs:
                    parts.append(f"章节结构：{'、'.join(section_strs)}")
                if tpl.prompt_instructions:
                    parts.append(f"提示词要求：{tpl.prompt_instructions}")
                display_text = " | ".join(parts)
                search_text = "\n".join(
                    [
                        tpl.name,
                        tpl.scene_type,
                        scene_hint,
                        tpl.description,
                        " ".join(section_strs),
                        tpl.prompt_instructions,
                    ]
                )
                _add_chunk(
                    _IndexedChunk(
                        chunk_key=f"template:{tpl.id}:c0",
                        source_type="template",
                        origin="meeting_template",
                        source_id=tpl.id,
                        title=tpl.name,
                        text=display_text,
                        search_text=search_text,
                        organization_id=None,
                        metadata={
                            "origin": "meeting_template",
                            "scene_type": tpl.scene_type,
                            "sections": parsed_sections,
                            "prompt_instructions": tpl.prompt_instructions,
                            "is_default": tpl.is_default,
                            "organization_id": None,
                            "chunk_index": 0,
                            "total_chunks": 1,
                        },
                        alias_phrases=[tpl.name, tpl.scene_type],
                    )
                )

            # Build inverted index, BM25 IDF, and L2-normalized TF-IDF vectors
            postings: dict[str, list[int]] = defaultdict(list)
            df: dict[str, int] = {}
            n_docs = len(new_chunks)
            total_len = 0

            for idx, ch in enumerate(new_chunks):
                total_len += len(ch.tokens)
                for tok in ch.tf:
                    postings[tok].append(idx)

            for tok, doc_ids in postings.items():
                df[tok] = len(doc_ids)

            avg_doc_len = (total_len / n_docs) if n_docs > 0 else 1.0
            bm25_idf = {
                tok: math.log((n_docs - freq + 0.5) / (freq + 0.5) + 1.0)
                for tok, freq in df.items()
            }
            tfidf_idf = {
                tok: math.log((n_docs + 1.0) / (freq + 1.0)) + 1.0
                for tok, freq in df.items()
            }

            for ch in new_chunks:
                raw_vec: dict[str, float] = {}
                norm_sq = 0.0
                for tok, count in ch.tf.items():
                    w = (1.0 + math.log(count)) * tfidf_idf[tok]
                    raw_vec[tok] = w
                    norm_sq += w * w
                norm = math.sqrt(norm_sq) if norm_sq > 0 else 1.0
                ch.tfidf_vec = {tok: w / norm for tok, w in raw_vec.items()}

            self.chunks = new_chunks
            self.postings = postings
            self.df = df
            self.bm25_idf = bm25_idf
            self.tfidf_idf = tfidf_idf
            self.avg_doc_len = max(1.0, avg_doc_len)
            self.protected_terms = protected
            self.entity_counts = entity_counts
            self.chunk_counts = chunk_counts
            self.hot_tags = [
                {"tag": tag, "count": cnt}
                for tag, cnt in sorted(tag_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:12]
            ]
            self.glossary_by_category = [
                {"category": cat, "count": cnt}
                for cat, cnt in sorted(glossary_cat_counter.items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            self.template_by_scene = [
                {"scene_type": scene, "count": cnt}
                for scene, cnt in sorted(template_scene_counter.items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            self.avg_chunk_length = (
                round(sum(len(ch.text) for ch in new_chunks) / len(new_chunks), 1)
                if new_chunks
                else 0.0
            )
            self.fingerprint = (
                precomputed_fingerprint
                if precomputed_fingerprint is not None
                else self.compute_db_fingerprint(db)
            )
            self._built_version = self._cache_version
            self.indexed_at = utc_now().isoformat() + "Z"

            return self.get_stats_dict(db)

    def get_stats_dict(self, db: Optional[Session] = None) -> dict[str, Any]:
        with self._lock:
            runtime = get_runtime_settings(db) if db is not None else {}
            embedding_enabled = bool((runtime.get("embedding_api_key") or "").strip())
            total_docs = sum(self.entity_counts.values())
            total_chunks = len(self.chunks)
            scoring_mode = (
                "hybrid_bm25_tfidf_embedding" if embedding_enabled else "hybrid_bm25_tfidf"
            )
            return {
                "status": "ok",
                "total_documents": total_docs,
                "total_chunks": total_chunks,
                "vocabulary_size": len(self.df),
                "by_category": dict(self.entity_counts),
                "chunks_by_category": dict(self.chunk_counts),
                "counts": dict(self.entity_counts),
                "hot_tags": list(self.hot_tags),
                "glossary_by_category": list(self.glossary_by_category),
                "template_by_scene": list(self.template_by_scene),
                "avg_chunk_length": self.avg_chunk_length,
                "scoring_mode": scoring_mode,
                "embedding_enabled": embedding_enabled,
                "indexed_at": self.indexed_at,
            }

    def _fetch_embeddings(
        self,
        texts: list[str],
        hashes: list[str],
        runtime_settings: dict[str, str],
    ) -> Optional[list[list[float]]]:
        """Optionally fetch dense embeddings from OpenAI-compatible API with graceful fallback."""
        api_key = (runtime_settings.get("embedding_api_key") or "").strip()
        if not api_key:
            return None
        base_url = (
            (runtime_settings.get("embedding_base_url") or "").strip()
            or (runtime_settings.get("llm_base_url") or "").strip()
            or "https://api.openai.com/v1"
        ).rstrip("/")
        model = (runtime_settings.get("embedding_model") or "").strip() or "text-embedding-3-small"

        missing_indices: list[int] = []
        missing_texts: list[str] = []
        for idx, h in enumerate(hashes):
            cache_key = (model, h)
            if cache_key in self._embedding_cache:
                self._embedding_cache.move_to_end(cache_key)
            else:
                missing_indices.append(idx)
                missing_texts.append(texts[idx][:2000])

        if missing_texts:
            try:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.post(
                        f"{base_url}/embeddings",
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                        json={"model": model, "input": missing_texts},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                    if len(items) != len(missing_indices):
                        return None
                    for local_i, item in enumerate(items):
                        vec = [float(v) for v in item["embedding"]]
                        orig_idx = missing_indices[local_i]
                        cache_key = (model, hashes[orig_idx])
                        self._embedding_cache[cache_key] = vec
                        self._embedding_cache.move_to_end(cache_key)
            except Exception as exc:
                logger.warning("Embedding API unavailable, using local BM25+TF-IDF hybrid: %s", exc)
                return None

        result: list[list[float]] = []
        for h in hashes:
            cache_key = (model, h)
            vec = self._embedding_cache.get(cache_key)
            if vec is None:
                return None
            self._embedding_cache.move_to_end(cache_key)
            result.append(vec)
        while len(self._embedding_cache) > self._max_embedding_cache_size:
            self._embedding_cache.popitem(last=False)
        return result


_INDEX = HybridKnowledgeIndex()


def _cosine_dense(v1: list[float], v2: list[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    # Clamp cosine to [0, 1] for hybrid ranking fusion
    return max(0.0, min(1.0, dot / (n1 * n2)))


def _get_allowed_org_ids(db: Session, organization_id: Optional[int]) -> Optional[set[int]]:
    """Return {organization_id, ancestor_ids...} so child orgs inherit HQ knowledge."""
    if organization_id is None:
        return None
    allowed: set[int] = set()
    cur_id: Optional[int] = organization_id
    guard = 0
    while cur_id is not None and cur_id not in allowed and guard < 16:
        allowed.add(cur_id)
        org = db.get(Organization, cur_id)
        cur_id = org.parent_id if org is not None else None
        guard += 1
    return allowed


def _extract_matched_terms(
    query: str,
    chunk: _IndexedChunk,
    query_tokens: list[str],
) -> list[str]:
    """Extract clean human-readable matched keywords/phrases for snippet highlighting."""
    norm_text = _normalize_text(chunk.title + "\n" + chunk.text)
    lower_text = norm_text.lower()
    norm_query = _normalize_text(query).strip()
    found: list[str] = []
    seen_lower: set[str] = set()

    def _add(term: str) -> None:
        t = term.strip()
        if not t or len(t) < 2 and not _CJK_RUN_RE.fullmatch(t):
            return
        tl = t.lower()
        if tl not in seen_lower:
            seen_lower.add(tl)
            found.append(t)

    # 1. Exact full query if short
    if 2 <= len(norm_query) <= 32 and norm_query.lower() in lower_text:
        _add(norm_query)

    # 2. Matched protected terms
    for tok in query_tokens:
        if tok.startswith("__term__:") and tok in chunk.tf:
            phrase = tok.split(":", 1)[1]
            m = _build_term_pattern(phrase).search(norm_text)
            _add(m.group(0) if m else phrase)

    # 3. Matched aliases/names explicitly
    lower_query = norm_query.lower()
    for alias in chunk.alias_phrases:
        al = alias.strip()
        if len(al) >= 2 and al.lower() in lower_query:
            _add(al)

    # 4. Matched ASCII words from query
    for m in _ASCII_WORD_RE.finditer(norm_query):
        w = m.group(0)
        wl = w.lower()
        if wl in EN_STOPWORDS or len(wl) < 2:
            continue
        if wl in chunk.tf or _stem_en(wl) in chunk.tf:
            _add(w)

    # 5. Contiguous matched CJK substrings from query (merge overlapping bigrams)
    for run in _CJK_RUN_RE.findall(norm_query):
        if len(run) >= 2 and run in norm_text:
            _add(run)
            continue
        # Find longest matching substrings of length >= 2 inside run
        i = 0
        while i < len(run) - 1:
            best_len = 0
            for end in range(len(run), i + 1, -1):
                sub = run[i:end]
                if sub in norm_text:
                    best_len = len(sub)
                    _add(sub)
                    break
            if best_len > 0:
                i += best_len
            else:
                i += 1

    # Fallback: matched bigrams
    if not found:
        for tok in query_tokens:
            if not tok.startswith("__term__:") and tok in chunk.tf and len(tok) >= 2:
                _add(tok)

    # Sort longer, more informative phrases first
    found.sort(key=lambda s: (-len(s), s))
    return found[:8]


def _extract_snippet(text: str, matched_terms: list[str], max_len: int = 240) -> str:
    """Extract a clean snippet centered around the best query match window."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_len:
        return clean

    lower_clean = clean.lower()
    best_pos = -1
    for term in matched_terms:
        idx = lower_clean.find(term.lower())
        if idx != -1:
            best_pos = idx
            break

    if best_pos == -1 or best_pos < max_len // 2:
        return clean[:max_len].rstrip() + "..."

    start = max(0, best_pos - max_len // 3)
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return f"{prefix}{clean[start:end].strip()}{suffix}"


def _category_matches(chunk: _IndexedChunk, allowed_categories: Optional[set[str]]) -> bool:
    if not allowed_categories:
        return True
    if chunk.source_type in allowed_categories:
        return True
    doc_cat = chunk.metadata.get("doc_category")
    if doc_cat and doc_cat in allowed_categories:
        return True
    return False


def search_knowledge_with_meta(
    db: Session,
    query: str,
    categories: Optional[list[str]] = None,
    organization_id: Optional[int] = None,
    top_k: int = 8,
) -> dict[str, Any]:
    """Run hybrid BM25 + TF-IDF (+ optional Embedding) search and return hits with statistics."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return {
            "query": "",
            "total": 0,
            "hits": [],
            "category_counts": {},
            "scoring_mode": "hybrid_bm25_tfidf",
        }

    _INDEX.ensure_fresh(db)
    allowed_categories = (
        {c.strip() for c in categories if c and c.strip()} if categories else None
    )
    allowed_org_ids = _get_allowed_org_ids(db, organization_id)

    with _INDEX._lock:
        if not _INDEX.chunks:
            return {
                "query": cleaned_query,
                "total": 0,
                "hits": [],
                "category_counts": {},
                "scoring_mode": "hybrid_bm25_tfidf",
            }

        query_tokens = tokenize(cleaned_query, _INDEX.protected_terms)
        query_tf = Counter(query_tokens)
        norm_query_lower = _normalize_text(cleaned_query).lower()

        # Build query L2-normalized TF-IDF vector
        q_raw_vec: dict[str, float] = {}
        q_norm_sq = 0.0
        for tok, count in query_tf.items():
            idf = _INDEX.tfidf_idf.get(tok)
            if idf is None:
                continue
            w = (1.0 + math.log(count)) * idf
            q_raw_vec[tok] = w
            q_norm_sq += w * w
        q_norm = math.sqrt(q_norm_sq) if q_norm_sq > 0 else 1.0
        q_tfidf_vec = {tok: w / q_norm for tok, w in q_raw_vec.items()}

        # Collect candidate chunk indices from postings + exact substring matches
        candidate_indices: set[int] = set()
        for tok in query_tf:
            for idx in _INDEX.postings.get(tok, ()):
                candidate_indices.add(idx)

        # Fallback substring scan for short/unseen terms or aliases
        if len(candidate_indices) < top_k * 2:
            for idx, ch in enumerate(_INDEX.chunks):
                if norm_query_lower in _normalize_text(ch.search_text).lower():
                    candidate_indices.add(idx)

        # Filter candidates by category and organization scope
        filtered_indices: list[int] = []
        for idx in candidate_indices:
            ch = _INDEX.chunks[idx]
            if not _category_matches(ch, allowed_categories):
                continue
            if allowed_org_ids is not None and ch.organization_id is not None:
                if ch.organization_id not in allowed_org_ids:
                    continue
            filtered_indices.append(idx)

        if not filtered_indices:
            return {
                "query": cleaned_query,
                "total": 0,
                "hits": [],
                "category_counts": {},
                "scoring_mode": "hybrid_bm25_tfidf",
            }

        # Score candidates using BM25 + TF-IDF cosine + field/phrase boosts
        k1 = 1.5
        b = 0.75
        avg_dl = _INDEX.avg_doc_len
        q_token_set = set(query_tokens)

        scored_raw: list[dict[str, Any]] = []
        max_bm25 = 0.0

        for idx in filtered_indices:
            ch = _INDEX.chunks[idx]
            doc_len = max(1, len(ch.tokens))

            # BM25 score
            bm25 = 0.0
            for tok, q_freq in query_tf.items():
                tf = ch.tf.get(tok, 0)
                if tf == 0:
                    continue
                idf = _INDEX.bm25_idf.get(tok, 0.0)
                # Upweight protected technical phrases; downweight single CJK chars vs bigrams/words
                if tok.startswith("__term__:"):
                    tok_weight = 1.6
                elif len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
                    tok_weight = 0.35
                else:
                    tok_weight = 1.0
                num = tf * (k1 + 1.0)
                den = tf + k1 * (1.0 - b + b * (doc_len / avg_dl))
                bm25 += tok_weight * idf * (num / den) * (1.0 + 0.1 * (q_freq - 1))

            # TF-IDF cosine similarity in [0, 1]
            tfidf_cos = 0.0
            if q_tfidf_vec:
                for tok, qw in q_tfidf_vec.items():
                    dw = ch.tfidf_vec.get(tok)
                    if dw is not None:
                        tfidf_cos += qw * dw
                tfidf_cos = max(0.0, min(1.0, tfidf_cos))

            # Exact phrase / title / alias bonus (bounded)
            bonus = 0.0
            lower_title = _normalize_text(ch.title).lower()
            lower_search = _normalize_text(ch.search_text).lower()

            if len(norm_query_lower) >= 2:
                if norm_query_lower == lower_title:
                    bonus += 0.30
                elif norm_query_lower in lower_title:
                    bonus += 0.18
                elif norm_query_lower in lower_search:
                    bonus += 0.10

            # Alias exact match bonus (critical for ASR misrecognition / participant aliases)
            for alias in ch.alias_phrases:
                al = _normalize_text(alias).strip().lower()
                if len(al) >= 2 and (al == norm_query_lower or al in norm_query_lower):
                    bonus += 0.22
                    break

            # Title token overlap bonus
            if q_token_set and ch.title_tokens:
                overlap_ratio = len(q_token_set & ch.title_tokens) / max(1, len(q_token_set))
                bonus += 0.12 * overlap_ratio

            # Organization exact-match preference over parent/global
            org_boost = (
                1.08
                if (organization_id is not None and ch.organization_id == organization_id)
                else 1.0
            )

            if bm25 <= 0.0 and tfidf_cos <= 0.0 and bonus <= 0.0:
                continue

            if bm25 > max_bm25:
                max_bm25 = bm25

            scored_raw.append(
                {
                    "idx": idx,
                    "chunk": ch,
                    "bm25": bm25,
                    "tfidf": tfidf_cos,
                    "bonus": bonus,
                    "org_boost": org_boost,
                }
            )

        if not scored_raw:
            return {
                "query": cleaned_query,
                "total": 0,
                "hits": [],
                "category_counts": {},
                "scoring_mode": "hybrid_bm25_tfidf",
            }

        # Normalize BM25 smoothly combining relative peak & saturation so absolute quality is preserved
        bm25_scale = max(max_bm25, 1e-6)
        for item in scored_raw:
            rel_bm25 = item["bm25"] / bm25_scale
            sat_bm25 = item["bm25"] / (item["bm25"] + 3.5)
            norm_bm25 = 0.65 * rel_bm25 + 0.35 * sat_bm25
            item["norm_bm25"] = norm_bm25
            base_hybrid = 0.55 * norm_bm25 + 0.45 * item["tfidf"]
            item["lexical_score"] = (base_hybrid + item["bonus"]) * item["org_boost"]

        # Pre-sort by lexical hybrid score and shortlist top candidates for optional embedding rerank
        scored_raw.sort(key=lambda x: x["lexical_score"], reverse=True)

        # Deduplicate chunks per underlying entity (keep highest-scoring chunk per entity)
        deduped: list[dict[str, Any]] = []
        seen_entities: dict[tuple[str, str, int], dict[str, Any]] = {}
        for item in scored_raw:
            ch = item["chunk"]
            entity_key = (ch.source_type, ch.origin, ch.source_id)
            if entity_key not in seen_entities:
                item["matched_chunks_count"] = 1
                seen_entities[entity_key] = item
                deduped.append(item)
            else:
                seen_entities[entity_key]["matched_chunks_count"] += 1

        # Optional OpenAI-compatible Embedding API reranking on top candidates
        scoring_mode = "hybrid_bm25_tfidf"
        runtime = get_runtime_settings(db)
        if (runtime.get("embedding_api_key") or "").strip():
            rerank_pool = deduped[: max(top_k * 2, 16)]
            texts_to_embed = [cleaned_query] + [it["chunk"].search_text for it in rerank_pool]
            hashes_to_embed = [
                hashlib.sha1(cleaned_query.encode("utf-8")).hexdigest()[:16]
            ] + [it["chunk"].content_hash for it in rerank_pool]
            vectors = _INDEX._fetch_embeddings(texts_to_embed, hashes_to_embed, runtime)
            if vectors and len(vectors) == len(texts_to_embed):
                scoring_mode = "hybrid_bm25_tfidf_embedding"
                q_emb = vectors[0]
                for idx_r, it in enumerate(rerank_pool):
                    emb_cos = _cosine_dense(q_emb, vectors[idx_r + 1])
                    it["embedding_score"] = emb_cos
                    fused = (
                        0.40 * it["norm_bm25"]
                        + 0.25 * it["tfidf"]
                        + 0.35 * emb_cos
                        + it["bonus"]
                    ) * it["org_boost"]
                    it["final_score"] = fused
                for it in deduped[len(rerank_pool) :]:
                    it["embedding_score"] = None
                    it["final_score"] = it["lexical_score"]
            else:
                for it in deduped:
                    it["embedding_score"] = None
                    it["final_score"] = it["lexical_score"]
        else:
            for it in deduped:
                it["embedding_score"] = None
                it["final_score"] = it["lexical_score"]

        deduped.sort(key=lambda x: x["final_score"], reverse=True)

        # Normalize final display score cleanly into (0, 1.0] while preserving exact ordering
        top_items = deduped[:top_k]
        hits: list[dict[str, Any]] = []
        category_counts: dict[str, int] = Counter()

        for it in top_items:
            ch = it["chunk"]
            matched_terms = _extract_matched_terms(cleaned_query, ch, query_tokens)
            snippet = _extract_snippet(ch.text, matched_terms, max_len=240)
            # Soft cap into (0, 0.9999] so UI bars & numeric scores stay intuitive
            raw_score = it["final_score"]
            display_score = round(min(0.9999, raw_score / (1.0 + 0.15 * max(0.0, raw_score - 0.85))), 4)
            meta = dict(ch.metadata)
            meta["bm25_score"] = round(it["bm25"], 4)
            meta["tfidf_score"] = round(it["tfidf"], 4)
            meta["embedding_score"] = (
                round(it["embedding_score"], 4) if it["embedding_score"] is not None else None
            )
            meta["matched_chunks_count"] = it["matched_chunks_count"]
            full_preview = ch.full_content_preview or _make_full_preview(ch.text, max_len=1200)
            meta["full_content_preview"] = full_preview

            hits.append(
                {
                    "source_type": ch.source_type,
                    "source_id": ch.source_id,
                    "title": ch.title,
                    "snippet": snippet,
                    "full_content_preview": full_preview,
                    "score": display_score,
                    "matched_terms": matched_terms,
                    "highlights": matched_terms,
                    "metadata": meta,
                }
            )
            category_counts[ch.source_type] += 1

        return {
            "query": cleaned_query,
            "total": len(hits),
            "hits": hits,
            "category_counts": dict(category_counts),
            "scoring_mode": scoring_mode,
        }


def search_knowledge(
    db: Session,
    query: str,
    categories: Optional[list[str]] = None,
    organization_id: Optional[int] = None,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """Search across all 5 meeting knowledge sources using Hybrid RAG (BM25 + TF-IDF).

    Returns a ranked list of dicts, each containing:
    `source_type`, `source_id`, `title`, `snippet`, `score`, `matched_terms`, `highlights`, `metadata`.
    """
    result = search_knowledge_with_meta(
        db=db,
        query=query,
        categories=categories,
        organization_id=organization_id,
        top_k=top_k,
    )
    return result["hits"]


def find_glossary_matches(
    db: Session,
    text: str,
    organization_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Find glossary terms and ASR misrecognized aliases appearing in `text`.

    Matches longest phrases first without overlapping spans, respecting ASCII word boundaries
    so short abbreviations (e.g. POC, SLA, VAD) do not trigger false positives inside English words.
    """
    if not text or not text.strip():
        return []

    norm_text = _normalize_text(text)
    allowed_org_ids = _get_allowed_org_ids(db, organization_id)

    query = db.query(GlossaryTerm)
    terms = query.order_by(GlossaryTerm.id.asc()).all()
    if allowed_org_ids is not None:
        terms = [
            t for t in terms if t.organization_id is None or t.organization_id in allowed_org_ids
        ]

    if not terms:
        return []

    # Build candidate patterns: (pattern_text, match_type, term, alias_label)
    candidates: list[tuple[str, str, GlossaryTerm, Optional[str]]] = []
    for term in terms:
        canonical = _normalize_text(term.source_term).strip()
        target = _normalize_text(term.target_term).strip()
        aliases = _split_aliases(term.aliases)
        for alias in aliases:
            al_norm = _normalize_text(alias).strip()
            if not al_norm:
                continue
            # If alias is identical to canonical (exact case), skip as alias (handled by source_term)
            if al_norm == canonical:
                continue
            candidates.append((al_norm, "alias", term, alias))
        if canonical:
            candidates.append((canonical, "source_term", term, None))
        if target and target.lower() != canonical.lower():
            candidates.append((target, "target_term", term, None))

    # Prefer longer patterns first; on equal length prefer alias corrections over canonical
    priority = {"alias": 0, "source_term": 1, "target_term": 2}
    candidates.sort(key=lambda item: (-len(item[0]), priority[item[1]], item[2].id))

    occupied_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        for s, e in occupied_spans:
            if start < e and end > s:
                return True
        return False

    # Aggregate matches per (term.id, matched_pattern_lower, match_type)
    grouped: dict[tuple[int, str, str], dict[str, Any]] = {}

    for pat_text, match_type, term, alias_label in candidates:
        regex = _build_term_pattern(pat_text)
        for m in regex.finditer(norm_text):
            s, e = m.start(), m.end()
            if _overlaps(s, e):
                continue
            matched_substr = m.group(0)

            # Skip exact-case canonical match when the pattern came from a lowercase-only alias
            if match_type == "alias" and matched_substr == term.source_term:
                continue

            occupied_spans.append((s, e))
            needs_correction = match_type == "alias" or (
                match_type == "source_term" and matched_substr != term.source_term
            )

            key = (term.id, matched_substr, match_type)
            if key not in grouped:
                grouped[key] = {
                    "term_id": term.id,
                    "source_term": term.source_term,
                    "target_term": term.target_term,
                    "category": term.category,
                    "description": term.description,
                    "organization_id": term.organization_id,
                    "matched_text": matched_substr,
                    "matched_alias": alias_label if match_type == "alias" else None,
                    "match_type": match_type,
                    "needs_correction": needs_correction,
                    "suggested_replacement": term.source_term,
                    "positions": [{"start": s, "end": e}],
                    "occurrences": 1,
                }
            else:
                grouped[key]["positions"].append({"start": s, "end": e})
                grouped[key]["occurrences"] += 1

    results = list(grouped.values())
    # Sort by first appearance in text
    results.sort(key=lambda item: item["positions"][0]["start"])
    return results


def get_meeting_rag_context(
    db: Session,
    meeting_id: int,
    query_text: str,
    top_k: int = 10,
) -> dict[str, Any]:
    """Assemble structured multi-source RAG context & citations for a specific meeting."""
    meeting = (
        db.query(Meeting)
        .options(
            joinedload(Meeting.organization),
            joinedload(Meeting.template),
            joinedload(Meeting.participant_links).joinedload(MeetingParticipant.participant),
        )
        .filter(Meeting.id == meeting_id)
        .first()
    )

    organization_id = meeting.organization_id if meeting else None
    meeting_title = meeting.title if meeting else ""
    scene_type = meeting.scene_type if meeting else "meeting"

    effective_query = (query_text or "").strip()
    if not effective_query:
        effective_query = meeting_title or "会议纪要 项目资料 术语"
    elif meeting_title and len(effective_query) < 12:
        effective_query = f"{effective_query} {meeting_title}"

    # 1. Run unified hybrid search scoped to meeting's organization (+ ancestors/global)
    search_res = search_knowledge_with_meta(
        db=db,
        query=effective_query,
        categories=None,
        organization_id=organization_id,
        top_k=max(top_k, 10),
    )
    hits: list[dict[str, Any]] = search_res["hits"]

    # 2. Run direct glossary alias/term detection on query_text
    glossary_matches = find_glossary_matches(
        db=db,
        text=query_text or meeting_title,
        organization_id=organization_id,
    )

    # 3. Group hits by 5 knowledge sources
    grouped: dict[str, list[dict[str, Any]]] = {cat: [] for cat in ALL_KNOWLEDGE_CATEGORIES}
    for hit in hits:
        st = hit["source_type"]
        if st in grouped:
            grouped[st].append(hit)

    # Ensure meeting's directly assigned template is always present in templates context
    if meeting and meeting.template:
        tpl = meeting.template
        if not any(item["source_id"] == tpl.id for item in grouped["template"]):
            parsed_sec: list[Any] = []
            try:
                parsed_sec = json.loads(tpl.sections_schema or "[]")
            except Exception:
                parsed_sec = []
            grouped["template"].insert(
                0,
                {
                    "source_type": "template",
                    "source_id": tpl.id,
                    "title": tpl.name,
                    "snippet": f"{tpl.description} | 提示词要求：{tpl.prompt_instructions}".strip(" |"),
                    "score": 1.0,
                    "matched_terms": [tpl.name],
                    "highlights": [tpl.name],
                    "metadata": {
                        "origin": "meeting_template",
                        "scene_type": tpl.scene_type,
                        "sections": parsed_sec,
                        "prompt_instructions": tpl.prompt_instructions,
                        "is_default": tpl.is_default,
                        "assigned_to_meeting": True,
                    },
                },
            )

    # Ensure meeting's directly linked participants are present in participants context
    if meeting and meeting.participant_links:
        existing_pids = {item["source_id"] for item in grouped["participant"]}
        for link in meeting.participant_links:
            p = link.participant
            if p and p.id not in existing_pids:
                existing_pids.add(p.id)
                grouped["participant"].append(
                    {
                        "source_type": "participant",
                        "source_id": p.id,
                        "title": f"{p.name} · {p.role_title}" if p.role_title else p.name,
                        "snippet": f"姓名：{p.name} | 部门：{p.department} | 职位：{p.role_title} | 专长：{p.expertise}",
                        "score": 0.95,
                        "matched_terms": [p.name],
                        "highlights": [p.name],
                        "metadata": {
                            "origin": "participant",
                            "name": p.name,
                            "email": p.email,
                            "role_title": p.role_title,
                            "department": p.department,
                            "aliases": _split_aliases(p.aliases),
                            "expertise": p.expertise,
                            "attendance_role": link.attendance_role,
                            "linked_to_meeting": True,
                        },
                    }
                )

    # Ensure glossary terms matched directly in query_text appear in glossary context
    existing_gids = {item["source_id"] for item in grouped["glossary"]}
    for gm in glossary_matches:
        if gm["term_id"] not in existing_gids:
            existing_gids.add(gm["term_id"])
            grouped["glossary"].append(
                {
                    "source_type": "glossary",
                    "source_id": gm["term_id"],
                    "title": f"{gm['source_term']} ({gm['target_term']})"
                    if gm["target_term"]
                    else gm["source_term"],
                    "snippet": f"标准术语：{gm['source_term']} | 译词：{gm['target_term']} | 释义：{gm['description']}",
                    "score": 0.98,
                    "matched_terms": [gm["matched_text"]],
                    "highlights": [gm["matched_text"]],
                    "metadata": {
                        "origin": "glossary_term",
                        "source_term": gm["source_term"],
                        "target_term": gm["target_term"],
                        "category": gm["category"],
                        "description": gm["description"],
                        "matched_alias": gm["matched_alias"],
                    },
                }
            )

    # Build normalized citations list
    citations = [
        {
            "source_type": h["source_type"],
            "source_id": h["source_id"],
            "title": h["title"],
            "snippet": h["snippet"],
            "full_content_preview": h.get("full_content_preview") or h["snippet"],
            "score": h["score"],
            "matched_terms": h.get("matched_terms", []),
            "metadata": h.get("metadata", {}),
        }
        for h in hits[:top_k]
    ]

    # Render concise structured Markdown context for LLM prompt injection
    sections_md: list[str] = []
    label_map = (
        ("project_doc", "项目资料与参考文档"),
        ("historical_minutes", "历史会议纪要"),
        ("glossary", "专业术语表"),
        ("participant", "相关参会人信息"),
        ("template", "适用会议模板"),
    )
    for key, label in label_map:
        items = grouped[key]
        if not items:
            continue
        lines = [f"### {label}"]
        for item in items[:5]:
            lines.append(f"- [{item['title']}] (相关度 {item['score']:.2f}): {item['snippet']}")
        sections_md.append("\n".join(lines))

    context_text = "\n\n".join(sections_md) if sections_md else "暂无匹配的知识库参考上下文。"

    return {
        "meeting_id": meeting_id,
        "meeting_title": meeting_title,
        "scene_type": scene_type,
        "organization_id": organization_id,
        "query": effective_query,
        "scoring_mode": search_res["scoring_mode"],
        "hits": hits[:top_k],
        "citations": citations,
        "project_docs": grouped["project_doc"],
        "historical_minutes": grouped["historical_minutes"],
        "glossary": grouped["glossary"],
        "participants": grouped["participant"],
        "templates": grouped["template"],
        "glossary_matches": glossary_matches,
        "grouped": grouped,
        "category_counts": {k: len(v) for k, v in grouped.items()},
        "context_text": context_text,
    }


def rebuild_index(db: Session) -> dict[str, Any]:
    """Force full rebuild of the in-memory hybrid RAG index and return statistics."""
    invalidate_rag_cache()
    return _INDEX.rebuild(db)


def get_index_stats(db: Session) -> dict[str, Any]:
    """Ensure the index is fresh and return current index & knowledge source statistics."""
    _INDEX.ensure_fresh(db)
    return _INDEX.get_stats_dict(db)


def invalidate_rag_cache() -> None:
    """Thread-safely increment monotonic RAG cache version so the next search rebuilds immediately."""
    _INDEX.invalidate()


def invalidate_index() -> None:
    """Backward-compatible alias for `invalidate_rag_cache()`."""
    invalidate_rag_cache()


# ---------------------------------------------------------------------------
# Smart Glossary Term Mining & One-Click Suggestion Engine
# ---------------------------------------------------------------------------
_KNOWN_TECH_TERMS: dict[str, tuple[str, str, str]] = {
    "rag": ("检索增强生成", "AI算法", "R A G,拉格,rag"),
    "hybrid rag": ("混合检索增强生成", "AI算法", "海布瑞德RAG,混合拉格,hybrid rag"),
    "graphrag": ("图谱增强检索生成", "AI算法", "图RAG,格拉夫RAG,graph rag"),
    "grpc": ("高性能远程过程调用框架", "后端架构", "G R P C,吉RPC,g rpc,grpc"),
    "oauth2": ("开放授权协议 2.0", "安全合规", "OAuth 2.0,欧奥斯2,oauth2"),
    "oauth": ("开放授权协议", "安全合规", "O Auth,欧奥斯,oauth"),
    "transformer": ("Transformer 自注意力神经网络架构", "AI算法", "川斯佛默,变形金刚架构,transformer"),
    "kubernetes": ("云原生容器编排平台", "云原生架构", "K8s,库伯内提斯,kubernetes"),
    "k8s": ("Kubernetes 容器编排集群", "云原生架构", "K 8 S,K八S,k8s"),
    "redis": ("高性能内存键值缓存数据库", "后端工程", "瑞迪斯,雷迪斯,redis"),
    "kafka": ("分布式高吞吐事件流消息队列", "分布式系统", "卡夫卡,kafka"),
    "webrtc": ("实时音视频通信协议", "语音技术", "韦伯RTC,web rtc,webrtc"),
    "vllm": ("高吞吐大模型推理服务引擎", "AI系统架构", "V L L M,微LLM,vllm"),
    "lora": ("低秩自适应参数高效微调", "AI算法", "劳拉微调,罗拉微调,lora"),
    "qlora": ("量化低秩自适应微调", "AI算法", "Q劳拉,量化LoRA,qlora"),
    "pagedattention": ("分页注意力显存管理算法", "AI系统架构", "分页注意力,paged attention"),
    "continuous batching": ("连续动态批处理调度", "AI系统架构", "连续批处理,动态批处理"),
    "prometheus": ("云原生时序监控与告警系统", "云原生架构", "普罗米修斯,prometheus"),
    "opentelemetry": ("云原生分布式链路可观测性框架", "云原生架构", "OTel,可观测性框架,opentelemetry"),
    "dicom": ("医学数字成像与通信标准", "医学影像", "戴康,医学影像格式,dicom"),
    "mtls": ("双向传输层安全认证", "安全合规", "M T L S,双向TLS,mtls"),
    "rbac": ("基于角色的访问控制", "安全合规", "R B A C,阿巴克,rbac"),
    "jwt": ("JSON 网络认证令牌", "安全合规", "J W T,杰WT,jwt"),
    "qps": ("每秒查询请求吞吐量", "性能指标", "Q P S,每秒请求数,qps"),
    "tps": ("每秒事务处理量", "性能指标", "T P S,每秒事务数,tps"),
    "p99": ("99分位尾延迟指标", "性能指标", "P九九,99线延迟,p99"),
    "ttft": ("大模型首字输出延迟", "性能指标", "T T F T,首Token延迟,ttft"),
    "hipaa": ("医疗健康数据隐私合规法案", "医疗合规", "希帕法案,hipaa"),
    "gdpr": ("欧盟通用数据保护条例", "安全合规", "G D P R,欧盟隐私条例,gdpr"),
    "zero trust": ("零信任安全架构", "安全合规", "零信任,zero trust"),
    "service mesh": ("微服务网格治理架构", "云原生架构", "服务网格,service mesh"),
    "istio": ("云原生服务网格控制面", "云原生架构", "伊斯提奥,istio"),
    "envoy": ("高性能云原生边缘与服务代理", "云原生架构", "恩沃伊,envoy"),
    "mcp": ("模型上下文协议", "AI Agent", "M C P,模型上下文,mcp"),
    "langgraph": ("图状态机 Agent 编排框架", "AI Agent", "朗格拉夫,lang graph"),
    "langchain": ("大模型应用编排框架", "AI Agent", "朗链,lang chain"),
    "tensorrt": ("NVIDIA 深度学习推理加速引擎", "AI系统架构", "腾森RT,tensor rt"),
    "cuda": ("GPU 通用并行计算架构", "AI系统架构", "库达,cuda"),
    "pytorch": ("PyTorch 深度学习框架", "AI算法", "派托奇,pytorch"),
    "onnx": ("开放神经网络交换格式", "AI算法", "欧尼克斯,onnx"),
    "docker": ("轻量级应用容器引擎", "云原生架构", "多克,道客,docker"),
    "postgresql": ("企业级开源关系型数据库", "后端工程", "PG数据库,波斯特SQL,postgres"),
    "elasticsearch": ("分布式全文检索引擎", "信息检索", "ES检索引擎,elastic search"),
    "graphql": ("强类型图查询 API 规范", "前后端通信", "格拉夫QL,graph ql"),
    "typescript": ("静态类型 JavaScript 超集", "前端工程", "TS语言,type script"),
    "react": ("声明式前端用户界面框架", "前端工程", "瑞艾克特,react"),
    "fastapi": ("FastAPI 异步 Web 框架", "后端工程", "法斯特API,fast api,fastapi"),
    "sqlite": ("SQLite 嵌入式关系数据库", "后端工程", "西口莱特,S Q Lite,sqlite"),
    "websocket": ("全双工实时通信协议", "前后端通信", "韦伯索克特,web socket,websocket"),
    "sse": ("服务器推送事件流", "前后端通信", "S S E,爱思爱思E,sse"),
    "sla": ("服务等级协议", "企业交付", "S L A,服务可用性协议,sla"),
    "poc": ("概念验证试点部署", "企业交付", "P O C,皮欧西,poc"),
    "asr": ("自动语音识别技术", "语音技术", "A S R,语音转文字,asr"),
    "vad": ("语音活动检测", "语音技术", "V A D,端点检测,vad"),
    "llm": ("大语言模型", "AI算法", "L L M,大模型,llm"),
    "vlm": ("视觉语言多模态大模型", "AI算法", "V L M,视觉大模型,vlm"),
    "rlhf": ("基于人类反馈的强化学习对齐", "AI算法", "R L H F,人类反馈强化学习,rlhf"),
    "dpo": ("直接偏好优化对齐算法", "AI算法", "D P O,偏好优化,dpo"),
    "moe": ("混合专家模型架构", "AI算法", "M O E,混合专家,moe"),
    "vit": ("视觉 Transformer 神经网络", "医学影像", "V i T,视觉变换器,vit"),
    "fp8": ("8位浮点低精度推理量化", "AI系统架构", "F P 8,8位浮点,fp8"),
    "bf16": ("Brain Float 16 混合精度格式", "AI系统架构", "B F 16,脑浮点16,bf16"),
    "hbm3": ("第三代高带宽显存", "AI系统架构", "H B M 3,高带宽显存,hbm3"),
    "ci/cd": ("持续集成与持续交付流水线", "云原生架构", "C I C D,持续集成,cicd"),
    "circuit breaker": ("分布式微服务熔断器模式", "云原生架构", "熔断器,circuit breaker"),
    "rate limiting": ("高并发接口限流保护机制", "后端架构", "接口限流,令牌桶限流"),
    "quantization": ("大模型权重量化压缩技术", "AI算法", "模型量化,INT4量化,quantization"),
    "distillation": ("大模型知识蒸馏技术", "AI算法", "知识蒸馏,模型蒸馏,distillation"),
    "hallucination": ("大模型事实幻觉现象", "AI算法", "模型幻觉,事实幻觉,hallucination"),
    "embedding": ("稠密语义向量嵌入表示", "信息检索", "向量嵌入,词向量,embedding"),
    "reranker": ("检索结果交叉编码精排模型", "信息检索", "精排模型,重排序,reranker"),
    "okr": ("目标与关键成果管理体系", "研发管理", "O K R,okr"),
    "kpi": ("关键绩效考核指标", "研发管理", "K P I,kpi"),
    "roi": ("投资回报率指标", "商业与金融", "R O I,投入产出比,roi"),
    "sso": ("企业级单点登录认证", "安全合规", "S S O,单点登录,sso"),
    "oidc": ("OpenID Connect 身份认证层", "安全合规", "O I D C,oidc"),
    "waf": ("Web 应用安全防火墙", "安全合规", "W A F,应用防火墙,waf"),
    "cdn": ("全球内容分发加速网络", "云原生架构", "C D N,内容分发网络,cdn"),
    "ecapa-tdnn": ("声纹识别与说话人嵌入模型", "语音技术", "ECAPA,声纹模型,ecapa tdnn"),
}

_SUGGEST_EN_EXCLUDED: frozenset[str] = frozenset(
    {
        "the", "this", "that", "these", "those", "with", "from", "into", "over", "under",
        "about", "after", "before", "between", "during", "through", "where", "which",
        "while", "when", "what", "who", "whom", "whose", "there", "here", "then", "than",
        "have", "has", "had", "will", "would", "should", "could", "might", "must", "shall",
        "been", "being", "also", "very", "just", "only", "more", "most", "some", "such",
        "each", "every", "both", "other", "another", "first", "second", "third", "next",
        "last", "good", "great", "best", "high", "low", "new", "old", "big", "small",
        "hello", "everyone", "thanks", "thank", "please", "sorry", "welcome", "today",
        "tomorrow", "yesterday", "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday", "january", "february", "march", "april", "june", "july",
        "august", "september", "october", "november", "december", "week", "month", "year",
        "meeting", "summary", "report", "update", "notes", "note", "team", "project",
        "system", "plan", "task", "item", "action", "issue", "risk", "decision", "status",
        "ok", "yes", "no", "id", "vs", "am", "pm", "mr", "ms", "mrs", "dr", "prof",
        "alpha", "beta", "final", "draft", "version", "demo", "test", "user", "admin",
        "data", "file", "code", "time", "part", "step", "list", "view", "page", "mode",
        "true", "false", "null", "none", "http", "https", "www", "com", "cn", "org",
    }
)

_EN_TERM_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Multi-word capitalized technical phrases (e.g., Continuous Batching, Zero Trust, Service Mesh)
    re.compile(
        r"(?<![A-Za-z0-9])(?:[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,2})(?![A-Za-z0-9])"
    ),
    # Hyphenated / slashed technical compounds (e.g., Text-to-SQL, CI/CD, ECAPA-TDNN, Llama-3)
    re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)+(?![A-Za-z0-9])"
    ),
    # CamelCase / PascalCase / mixed-case tech names (e.g., gRPC, FastAPI, vLLM, PyTorch, GraphRAG, OAuth2, mTLS)
    re.compile(
        r"(?<![A-Za-z0-9])(?:[a-z]{1,4}[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z][A-Za-z]*\d+[A-Za-z0-9]*)(?![A-Za-z0-9])"
    ),
    # Uppercase acronyms (2-10 chars, e.g., RAG, SLA, QPS, DICOM, HIPAA, RBAC, JWT, MCP)
    re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,10}(?![A-Za-z0-9])"),
    # Capitalized standalone tech words (e.g., Transformer, Kubernetes, Prometheus, Redis, Kafka, Quantization)
    re.compile(r"(?<![A-Za-z0-9])[A-Z][a-z]{4,}(?![A-Za-z0-9])"),
)

_ZH_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "负载均衡", "弹性扩容", "知识图谱", "注意力机制", "动态批处理", "声纹识别",
    "架构", "算法", "模型", "引擎", "协议", "沙箱", "网关", "集群", "缓存",
    "调度", "推理", "量化", "微调", "蒸馏", "纠偏", "检索", "切片", "向量",
    "索引", "同传", "声纹", "降噪", "合规", "审计", "加密", "脱敏", "熔断",
    "限流", "压测", "回滚", "容器", "监控", "告警", "追踪", "影像", "病灶",
    "白名单", "零信任", "高并发", "多模态", "私有化", "微服务", "分布式",
)
_ZH_DOMAIN_RE = re.compile(
    r"[\u4e00-\u9fff]{1,4}(?:" + "|".join(re.escape(s) for s in _ZH_DOMAIN_SUFFIXES) + r")"
)
_ZH_LEADING_TRIM_RE = re.compile(
    r"^(?:以及|并且|通过|采用|使用|支持|基于|实现|完成|优化|进行|需要|可以|我们|大家|今天|本次|这个|那个|一个|多个|所有|主要|目前|当前|关于|针对|确保|避免|提升|降低|增加|引入|接入|启动|部署|运行|配置|建立|保持|重点|结合|融合|面向|提供|新增|具备|存在|出现|的|了|和|与|在|对|把|将|是|为|及|或|并|用|按|到|从)+"
)
_VERSION_OR_UNIT_RE = re.compile(
    r"^(?:v?\d+(?:\.\d+)*|\d+(?:ms|s|kb|mb|gb|tb|px|hz|khz)?)$", re.IGNORECASE
)


def _infer_term_category(term: str, context: str) -> str:
    combined = f"{term} {context}".lower()
    if any(k in combined for k in ("dicom", "hipaa", "医学", "影像", "病灶", "临床", "诊断", "ct", "mri", "vit")):
        return "医学影像"
    if any(k in combined for k in ("oauth", "mtls", "rbac", "jwt", "gdpr", "sso", "waf", "零信任", "合规", "审计", "加密", "脱敏", "安全", "白名单", "沙箱", "注入")):
        return "安全合规"
    if any(k in combined for k in ("k8s", "kubernetes", "docker", "istio", "envoy", "prometheus", "opentelemetry", "网关", "熔断", "限流", "容器", "集群", "微服务", "云原生", "高并发", "负载均衡", "ci/cd")):
        return "云原生架构"
    if any(k in combined for k in ("whisper", "webrtc", "asr", "vad", "声纹", "语音", "字幕", "同传", "降噪", "音频")):
        return "语音技术"
    if any(k in combined for k in ("rag", "llm", "vlm", "lora", "transformer", "attention", "vllm", "cuda", "pytorch", "onnx", "推理", "量化", "微调", "蒸馏", "检索", "向量", "大模型", "多模态", "算法", "图谱")):
        return "AI算法"
    if any(k in combined for k in ("qps", "tps", "p99", "ttft", "sla", "压测", "延迟", "吞吐", "性能")):
        return "性能指标"
    if any(k in combined for k in ("金融", "投研", "roi", "poc", "合规", "客户")):
        return "金融合规"
    if any(k in combined for k in ("okr", "kpi", "面试", "评审", "管理", "里程碑")):
        return "研发管理"
    return "技术架构"


def _generate_term_metadata(term: str, context: str) -> tuple[str, str, str]:
    """Return (suggested_target_term, category, suggested_aliases) for a candidate term."""
    low = term.lower()
    if low in _KNOWN_TECH_TERMS:
        return _KNOWN_TECH_TERMS[low]

    category = _infer_term_category(term, context)
    is_ascii = all(ord(c) < 128 for c in term)

    if is_ascii:
        target = f"{term}（{category}专业术语）"
        alias_list: list[str] = []
        if term.isupper() and 2 <= len(term) <= 6:
            alias_list.append(" ".join(term))
            alias_list.append(low)
        else:
            camel_split = " ".join(_CAMEL_SPLIT_RE.findall(term)).lower()
            if camel_split and camel_split != low:
                alias_list.append(camel_split)
            if low != term:
                alias_list.append(low)
            if "-" in term or "/" in term:
                alias_list.append(re.sub(r"[-/]", " ", term).lower())
        aliases = ",".join(dict.fromkeys(a for a in alias_list if a and a != term))
    else:
        target = term
        aliases = ""
        if len(term) >= 4:
            aliases = term[:2] + " " + term[2:]
    return target, category, aliases


def _extract_sample_context(text: str, term: str, max_len: int = 110) -> str:
    m = _build_term_pattern(term).search(text)
    if not m:
        return re.sub(r"\s+", " ", text[:max_len]).strip()
    pos = m.start()
    # Expand to sentence boundaries when nearby
    left_bound = max(0, pos - 60)
    right_bound = min(len(text), m.end() + 60)
    for sep in ("。", "！", "？", "\n", ".", "!", "?"):
        idx = text.rfind(sep, left_bound, pos)
        if idx != -1:
            left_bound = idx + 1
            break
    for sep in ("。", "！", "？", "\n", ".", "!", "?"):
        idx = text.find(sep, m.end(), right_bound)
        if idx != -1:
            right_bound = idx + 1
            break
    excerpt = re.sub(r"\s+", " ", text[left_bound:right_bound]).strip()
    if len(excerpt) > max_len:
        excerpt = excerpt[:max_len].rstrip() + "..."
    return excerpt


def suggest_glossary_terms(
    db: Session,
    meeting_id: Optional[int] = None,
    text: Optional[str] = None,
    organization_id: Optional[int] = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Mine candidate technical acronyms, CamelCase names, and Chinese domain phrases not yet in GlossaryTerm."""
    collected_parts: list[str] = []
    effective_org_id = organization_id

    if meeting_id is not None:
        meeting = (
            db.query(Meeting)
            .options(joinedload(Meeting.minutes))
            .filter(Meeting.id == meeting_id)
            .first()
        )
        if meeting is not None:
            if effective_org_id is None:
                effective_org_id = meeting.organization_id
            segments = (
                db.query(TranscriptSegment)
                .filter(TranscriptSegment.meeting_id == meeting_id)
                .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.id.asc())
                .all()
            )
            for seg in segments:
                seg_txt = (seg.cleaned_text or seg.text or "").strip()
                if seg_txt:
                    collected_parts.append(seg_txt)
            if not collected_parts and meeting.minutes:
                if meeting.minutes.summary:
                    collected_parts.append(meeting.minutes.summary)
                if meeting.minutes.markdown_content:
                    collected_parts.append(meeting.minutes.markdown_content)
            if not collected_parts and meeting.title:
                collected_parts.append(meeting.title)

    if text and text.strip():
        collected_parts.append(text.strip())

    analyzed_text = _normalize_text("\n".join(collected_parts)).strip()
    if not analyzed_text:
        return {
            "meeting_id": meeting_id,
            "analyzed_chars": 0,
            "suggestions": [],
        }

    # Build exclusion set from existing GlossaryTerm entries & Participant names
    existing_lower: set[str] = set()
    existing_terms = db.query(GlossaryTerm).all()
    for gt in existing_terms:
        if gt.source_term:
            existing_lower.add(_normalize_text(gt.source_term).strip().lower())
        if gt.target_term:
            existing_lower.add(_normalize_text(gt.target_term).strip().lower())
        for al in _split_aliases(gt.aliases):
            existing_lower.add(_normalize_text(al).strip().lower())

    participant_names: set[str] = set()
    for p in db.query(Participant).all():
        if p.name:
            participant_names.add(_normalize_text(p.name).strip().lower())
        for al in _split_aliases(p.aliases):
            participant_names.add(_normalize_text(al).strip().lower())

    # Track candidate frequencies & best casing
    counts: Counter[str] = Counter()
    display_form: dict[str, str] = {}
    is_english_map: dict[str, bool] = {}

    def _record(candidate: str, is_en: bool) -> None:
        cand = candidate.strip()
        if not cand or len(cand) < 2:
            return
        low = cand.lower()
        if low in existing_lower or low in participant_names:
            return
        if is_en:
            if low in _SUGGEST_EN_EXCLUDED or _VERSION_OR_UNIT_RE.match(cand):
                return
            # Reject single generic lowercase/title words unless in known tech dictionary or multi-word
            if " " not in cand and not any(ch.isupper() for ch in cand[1:]) and not cand.isupper():
                if not any(sym in cand for sym in ("-", "/")) and not any(ch.isdigit() for ch in cand):
                    if low not in _KNOWN_TECH_TERMS:
                        return
        else:
            if len(cand) < 3 or len(cand) > 10:
                return
        counts[low] += 1
        is_english_map[low] = is_en
        # Keep the cleanest display casing (prefer mixed/upper case over all-lowercase)
        prev = display_form.get(low)
        if prev is None or (sum(1 for c in cand if c.isupper()) > sum(1 for c in prev if c.isupper())):
            display_form[low] = cand

    # 1. Scan English acronyms, CamelCase, hyphenated compounds, and known tech phrases
    occupied_spans: list[tuple[int, int]] = []
    for pat in _EN_TERM_PATTERNS:
        for m in pat.finditer(analyzed_text):
            s, e = m.start(), m.end()
            # Avoid double-counting subparts of already captured multi-word / compound phrases
            if any(s >= os and e <= oe for os, oe in occupied_spans):
                continue
            token_str = m.group(0).strip()
            low = token_str.lower()
            # Multi-word phrase: only keep if it's a known tech phrase or ends with tech noun
            if " " in token_str:
                if low not in _KNOWN_TECH_TERMS and not any(
                    low.endswith(sfx)
                    for sfx in (
                        "learning", "batching", "graph", "database", "mesh", "trust",
                        "breaker", "limiting", "tuning", "attention", "cache", "imaging",
                        "architecture", "protocol", "engine", "pipeline", "search", "agent",
                    )
                ):
                    continue
            occupied_spans.append((s, e))
            _record(token_str, is_en=True)

    # Also catch explicitly known lowercase tech terms (e.g., "grpc", "vllm", "oauth2", "kubernetes")
    for known_key in _KNOWN_TECH_TERMS:
        if known_key in existing_lower or known_key in counts:
            continue
        if known_key in analyzed_text.lower():
            matches = list(_build_term_pattern(known_key).finditer(analyzed_text))
            if matches:
                canonical = matches[0].group(0)
                for _ in matches:
                    _record(canonical, is_en=True)

    # 2. Scan Chinese domain compound phrases
    for m in _ZH_DOMAIN_RE.finditer(analyzed_text):
        raw_zh = m.group(0)
        cleaned_zh = _ZH_LEADING_TRIM_RE.sub("", raw_zh).strip()
        if len(cleaned_zh) >= 3 and cleaned_zh.lower() not in existing_lower:
            _record(cleaned_zh, is_en=False)

    # Rank candidates: prioritize known tech terms, English acronyms/CamelCase, and higher frequency
    ranked: list[tuple[float, str]] = []
    for low, freq in counts.items():
        term = display_form[low]
        is_en = is_english_map[low]
        score = float(freq) * 2.5
        if low in _KNOWN_TECH_TERMS:
            score += 6.0
        if is_en:
            score += 2.5
            if term.isupper() or any(ch.isupper() for ch in term[1:]):
                score += 1.5
        else:
            # Prefer crisp 3-6 char Chinese domain terms
            if 3 <= len(term) <= 6:
                score += 1.2
        ranked.append((score, low))

    ranked.sort(key=lambda kv: (-kv[0], -counts[kv[1]], display_form[kv[1]]))

    suggestions: list[dict[str, Any]] = []
    for _, low in ranked[: max(1, min(limit, 50))]:
        term = display_form[low]
        sample_ctx = _extract_sample_context(analyzed_text, term)
        target, category, aliases = _generate_term_metadata(term, sample_ctx)
        suggestions.append(
            {
                "source_term": term,
                "suggested_target_term": target,
                "category": category,
                "frequency": counts[low],
                "sample_context": sample_ctx,
                "suggested_aliases": aliases,
            }
        )

    return {
        "meeting_id": meeting_id,
        "analyzed_chars": len(analyzed_text),
        "suggestions": suggestions,
    }

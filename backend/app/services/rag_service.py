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
    KnowledgeEmbeddingCache,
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
    "classroom": "课程讲座 培训 研讨 笔记 实训 classroom",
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
    "postgresql",
    "rabbitmq",
    "redis",
    "mvcc",
    "wal",
    "wms",
    "sku",
    "erp",
    "asn",
    "ddp",
    "vat",
    "uat",
    "rca",
    "edi",
    "webhook",
    "oauth2",
    "grafana",
    "prometheus",
    "iso 27001",
    "gdpr",
    "blue-green",
    "on-premise",
    "audit trail",
    "idempotency",
    "deadlock",
    "sharding",
    "reconciliation",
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
            # Pure CJK/Cyrillic/etc. terms need no ASCII word-boundary regex:
            # the substring check above already proves a case-insensitive match.
            if _is_ascii_alnum(term[0]) or _is_ascii_alnum(term[-1]):
                if not _build_term_pattern(term).search(norm):
                    continue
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
                acc_start = max(0, blk["char_start"] - len(prev_tail))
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
                acc_start = max(0, blk["char_start"] - len(prev_tail))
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


GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"


def resolve_embedding_provider(runtime_settings: dict[str, str]) -> str:
    """Resolve active embedding provider ('gemini' or 'openai') with backward compatibility."""
    explicit = (runtime_settings.get("embedding_provider") or "auto").strip().lower()
    if explicit in {"gemini", "google", "google_gemini"}:
        return "gemini"
    if explicit in {"openai", "openai_compatible", "custom"}:
        return "openai"
    base_url = (runtime_settings.get("embedding_base_url") or "").strip().lower()
    model = (runtime_settings.get("embedding_model") or "").strip().lower()
    if base_url and "generativelanguage.googleapis.com" not in base_url:
        return "openai"
    if (
        "generativelanguage.googleapis.com" in base_url
        or model.startswith(("gemini-embedding", "models/gemini-embedding", "text-embedding-004", "embedding-001"))
        or not base_url
    ):
        return "gemini"
    return "openai"


def _normalize_gemini_model_name(model: str) -> str:
    cleaned = (model or GEMINI_DEFAULT_EMBEDDING_MODEL).strip()
    if not cleaned:
        cleaned = GEMINI_DEFAULT_EMBEDDING_MODEL
    return cleaned if cleaned.startswith("models/") else f"models/{cleaned}"


def _resolve_embedding_model(runtime_settings: dict[str, str], provider: str) -> str:
    raw = (runtime_settings.get("embedding_model") or "").strip()
    if raw:
        return raw
    return GEMINI_DEFAULT_EMBEDDING_MODEL if provider == "gemini" else "text-embedding-3-small"


def _call_rerank_api(
    query: str,
    documents: list[str],
    runtime_settings: dict[str, str],
) -> Optional[list[float]]:
    """Call optional external Rerank API (SiliconFlow / Jina / Cohere compatible)."""
    api_key = (runtime_settings.get("rerank_api_key") or "").strip()
    base_url = (runtime_settings.get("rerank_base_url") or "").strip().rstrip("/")
    if not api_key or not base_url or not documents:
        return None
    model = (runtime_settings.get("rerank_model") or "").strip() or "BAAI/bge-reranker-v2-m3"
    url = base_url if base_url.endswith("/rerank") else f"{base_url}/rerank"
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "query": query[:1500], "documents": [d[:1500] for d in documents], "top_n": len(documents)},
            )
            resp.raise_for_status()
            data = resp.json()
        results = data.get("results") or data.get("data") or []
        if not isinstance(results, list) or not results:
            return None
        scores = [0.0] * len(documents)
        for row in results:
            if not isinstance(row, dict):
                continue
            idx = row.get("index")
            sc = row.get("relevance_score", row.get("score"))
            if isinstance(idx, int) and 0 <= idx < len(documents) and sc is not None:
                scores[idx] = float(sc)
        return scores
    except Exception as exc:
        logger.warning("Optional Rerank API unavailable, keeping RRF hybrid ranking: %s", exc)
        return None


def _load_persisted_vectors_for_model(db: Session, model: str) -> dict[str, list[float]]:
    """Load all persisted vectors for a given model from MySQL/SQLite."""
    out: dict[str, list[float]] = {}
    try:
        rows = (
            db.query(KnowledgeEmbeddingCache.content_hash, KnowledgeEmbeddingCache.vector_json)
            .filter(KnowledgeEmbeddingCache.model == model)
            .all()
        )
        for chash, vjson in rows:
            try:
                vec = json.loads(vjson)
                if isinstance(vec, list) and vec:
                    out[str(chash)] = [float(v) for v in vec]
            except Exception:
                continue
    except Exception as exc:
        logger.debug("Loading persisted vectors skipped: %s", exc)
    return out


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
                select(
                    func.coalesce(
                        func.sum(
                            func.length(GlossaryTerm.source_term)
                            + func.length(GlossaryTerm.target_term)
                            + func.length(GlossaryTerm.aliases)
                        ),
                        0,
                    )
                ).scalar_subquery(),
                select(func.count(Participant.id)).scalar_subquery(),
                select(func.max(Participant.id)).scalar_subquery(),
                select(
                    func.coalesce(
                        func.sum(
                            func.length(Participant.name)
                            + func.length(Participant.aliases)
                            + func.length(Participant.expertise)
                        ),
                        0,
                    )
                ).scalar_subquery(),
                select(func.count(MeetingTemplate.id)).scalar_subquery(),
                select(func.max(MeetingTemplate.id)).scalar_subquery(),
                select(
                    func.coalesce(
                        func.sum(
                            func.length(MeetingTemplate.name)
                            + func.length(MeetingTemplate.prompt_instructions)
                            + func.length(MeetingTemplate.sections_schema)
                        ),
                        0,
                    )
                ).scalar_subquery(),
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
            rerank_enabled = bool(
                (runtime.get("rerank_api_key") or "").strip()
                and (runtime.get("rerank_base_url") or "").strip()
            )
            provider = resolve_embedding_provider(runtime) if embedding_enabled else "local"
            emb_model = _resolve_embedding_model(runtime, provider) if embedding_enabled else ""
            total_docs = sum(self.entity_counts.values())
            total_chunks = len(self.chunks)
            vectorized_chunks = 0
            if db is not None and total_chunks > 0:
                try:
                    target_model = emb_model or _resolve_embedding_model(runtime, resolve_embedding_provider(runtime))
                    chunk_hashes = {ch.content_hash for ch in self.chunks}
                    persisted_hashes = {
                        str(r[0])
                        for r in db.query(KnowledgeEmbeddingCache.content_hash)
                        .filter(KnowledgeEmbeddingCache.model == target_model)
                        .all()
                    }
                    vectorized_chunks = len(chunk_hashes & persisted_hashes)
                except Exception:
                    vectorized_chunks = 0
            scoring_mode = (
                "hybrid_bm25_tfidf_embedding_rerank"
                if (embedding_enabled and rerank_enabled)
                else ("hybrid_bm25_tfidf_embedding" if embedding_enabled else "hybrid_bm25_tfidf")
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
                "embedding_provider": provider,
                "embedding_model": emb_model or _resolve_embedding_model(runtime, resolve_embedding_provider(runtime)),
                "rerank_enabled": rerank_enabled,
                "vectorized_chunks": vectorized_chunks,
                "vector_coverage_pct": round((vectorized_chunks / total_chunks) * 100.0, 1) if total_chunks else 0.0,
                "indexed_at": self.indexed_at,
            }

    def _fetch_embeddings(
        self,
        texts: list[str],
        hashes: list[str],
        runtime_settings: dict[str, str],
        db: Session | None = None,
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> Optional[list[list[float]]]:
        """Fetch dense embeddings via Google Gemini (:batchEmbedContents) or OpenAI (/embeddings) with DB persistence."""
        api_key = (runtime_settings.get("embedding_api_key") or "").strip()
        if not api_key:
            return None
        provider = resolve_embedding_provider(runtime_settings)
        model = _resolve_embedding_model(runtime_settings, provider)
        base_url = (
            (runtime_settings.get("embedding_base_url") or "").strip()
            or (
                GEMINI_DEFAULT_BASE_URL
                if provider == "gemini"
                else ((runtime_settings.get("llm_base_url") or "").strip() or "https://api.openai.com/v1")
            )
        ).rstrip("/")

        resolved: dict[str, list[float]] = {}
        missing_hashes: list[str] = []
        with self._lock:
            for h in hashes:
                cache_key = (model, h)
                if cache_key in self._embedding_cache:
                    self._embedding_cache.move_to_end(cache_key)
                    resolved[h] = self._embedding_cache[cache_key]
                elif h not in resolved and h not in missing_hashes:
                    missing_hashes.append(h)

        # Check persistent MySQL/SQLite vector cache before hitting external HTTP API
        if missing_hashes and db is not None:
            try:
                db_keys = [f"{model}:{h}" for h in missing_hashes]
                rows = (
                    db.query(KnowledgeEmbeddingCache)
                    .filter(KnowledgeEmbeddingCache.cache_key.in_(db_keys))
                    .all()
                )
                with self._lock:
                    for row in rows:
                        vec = json.loads(row.vector_json)
                        if isinstance(vec, list) and vec:
                            fvec = [float(v) for v in vec]
                            resolved[row.content_hash] = fvec
                            self._embedding_cache[(model, row.content_hash)] = fvec
                            self._embedding_cache.move_to_end((model, row.content_hash))
            except Exception as exc:
                logger.debug("Persistent embedding cache lookup skipped: %s", exc)

        still_missing: list[tuple[str, str]] = []
        seen_miss: set[str] = set()
        for txt, h in zip(texts, hashes, strict=True):
            if h not in resolved and h not in seen_miss:
                seen_miss.add(h)
                still_missing.append((h, txt[:2000]))

        if still_missing:
            try:
                fetched_pairs: list[tuple[str, list[float]]] = []
                batch_limit = 64
                with httpx.Client(timeout=20.0) as client:
                    for b_start in range(0, len(still_missing), batch_limit):
                        chunk_batch = still_missing[b_start : b_start + batch_limit]
                        if provider == "gemini":
                            gemini_model = _normalize_gemini_model_name(model)
                            if base_url.endswith(":batchEmbedContents"):
                                emb_url = base_url
                            else:
                                emb_url = f"{base_url}/{gemini_model}:batchEmbedContents"
                            requests_payload = [
                                {
                                    "model": gemini_model,
                                    "content": {"parts": [{"text": txt}]},
                                    "taskType": task_type,
                                }
                                for _, txt in chunk_batch
                            ]
                            resp = client.post(
                                emb_url,
                                params={"key": api_key},
                                headers={"Content-Type": "application/json"},
                                json={"requests": requests_payload},
                            )
                            resp.raise_for_status()
                            data = resp.json()
                            embeddings = data.get("embeddings") or []
                            if len(embeddings) != len(chunk_batch):
                                return None
                            for local_i, emb_obj in enumerate(embeddings):
                                vals = emb_obj.get("values") if isinstance(emb_obj, dict) else None
                                if not isinstance(vals, list) or not vals:
                                    return None
                                fetched_pairs.append((chunk_batch[local_i][0], [float(v) for v in vals]))
                        else:
                            emb_url = base_url if base_url.endswith("/embeddings") else f"{base_url}/embeddings"
                            resp = client.post(
                                emb_url,
                                headers={
                                    "Authorization": f"Bearer {api_key}",
                                    "Content-Type": "application/json",
                                },
                                json={"model": model, "input": [t for _, t in chunk_batch]},
                            )
                            resp.raise_for_status()
                            data = resp.json()
                            items = sorted(data.get("data", []), key=lambda x: x.get("index", 0))
                            if len(items) != len(chunk_batch):
                                return None
                            for local_i, item in enumerate(items):
                                fetched_pairs.append((chunk_batch[local_i][0], [float(v) for v in item["embedding"]]))

                with self._lock:
                    for h, vec in fetched_pairs:
                        resolved[h] = vec
                        self._embedding_cache[(model, h)] = vec
                        self._embedding_cache.move_to_end((model, h))
                    while len(self._embedding_cache) > self._max_embedding_cache_size:
                        self._embedding_cache.popitem(last=False)

                if db is not None and fetched_pairs:
                    try:
                        now = utc_now()
                        for h, vec in fetched_pairs:
                            db.merge(
                                KnowledgeEmbeddingCache(
                                    cache_key=f"{model}:{h}",
                                    model=model,
                                    content_hash=h,
                                    vector_json=json.dumps(vec),
                                    updated_at=now,
                                )
                            )
                        db.commit()
                    except Exception as persist_exc:
                        try:
                            db.rollback()
                        except Exception:
                            pass
                        logger.debug("Persistent embedding cache write skipped: %s", persist_exc)
            except Exception as exc:
                logger.warning("Embedding API (%s) unavailable, using local BM25+TF-IDF hybrid: %s", provider, exc)
                return None

        result: list[list[float]] = []
        for h in hashes:
            vec = resolved.get(h)
            if vec is None:
                return None
            result.append(vec)
        return result

    def vectorize_corpus(self, db: Session, max_chunks: int = 512) -> int:
        """Batch-vectorize all uncached corpus chunks into MySQL/SQLite using the configured embedding model."""
        runtime = get_runtime_settings(db)
        if not (runtime.get("embedding_api_key") or "").strip():
            return 0
        self.ensure_fresh(db)
        with self._lock:
            snapshot = [(ch.search_text, ch.content_hash) for ch in self.chunks[:max_chunks]]
        if not snapshot:
            return 0
        texts = [t for t, _ in snapshot]
        hashes = [h for _, h in snapshot]
        vecs = self._fetch_embeddings(texts, hashes, runtime, db=db, task_type="RETRIEVAL_DOCUMENT")
        return len(vecs) if vecs else 0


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
    exclude_meeting_id: Optional[int] = None,
    max_chunks_per_entity: int = 1,
) -> dict[str, Any]:
    """Run hybrid BM25 + TF-IDF (+ optional persistent dense Embedding recall/rerank)."""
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
    runtime = get_runtime_settings(db)
    embedding_enabled = bool((runtime.get("embedding_api_key") or "").strip())
    max_per_entity = max(1, int(max_chunks_per_entity))

    def _chunk_in_scope(ch: _IndexedChunk) -> bool:
        if not _category_matches(ch, allowed_categories):
            return False
        if allowed_org_ids is not None and ch.organization_id is not None:
            if ch.organization_id not in allowed_org_ids:
                return False
        if exclude_meeting_id is not None and ch.metadata.get("meeting_id") == exclude_meeting_id:
            if ch.source_type == "historical_minutes":
                return False
        return True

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

        candidate_indices: set[int] = set()
        for tok in query_tf:
            for idx in _INDEX.postings.get(tok, ()):
                candidate_indices.add(idx)

        if len(candidate_indices) < top_k * 2:
            for idx, ch in enumerate(_INDEX.chunks):
                if norm_query_lower in _normalize_text(ch.search_text).lower():
                    candidate_indices.add(idx)

        filtered_indices: list[int] = [
            idx for idx in candidate_indices if _chunk_in_scope(_INDEX.chunks[idx])
        ]

        k1 = 1.5
        b = 0.75
        avg_dl = _INDEX.avg_doc_len
        q_token_set = set(query_tokens)

        scored_raw: list[dict[str, Any]] = []
        max_bm25 = 0.0

        for idx in filtered_indices:
            ch = _INDEX.chunks[idx]
            doc_len = max(1, len(ch.tokens))

            bm25 = 0.0
            for tok, q_freq in query_tf.items():
                tf = ch.tf.get(tok, 0)
                if tf == 0:
                    continue
                idf = _INDEX.bm25_idf.get(tok, 0.0)
                if tok.startswith("__term__:"):
                    tok_weight = 1.6
                elif len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
                    tok_weight = 0.35
                else:
                    tok_weight = 1.0
                num = tf * (k1 + 1.0)
                den = tf + k1 * (1.0 - b + b * (doc_len / avg_dl))
                bm25 += tok_weight * idf * (num / den) * (1.0 + 0.1 * (q_freq - 1))

            tfidf_cos = 0.0
            if q_tfidf_vec:
                for tok, qw in q_tfidf_vec.items():
                    dw = ch.tfidf_vec.get(tok)
                    if dw is not None:
                        tfidf_cos += qw * dw
                tfidf_cos = max(0.0, min(1.0, tfidf_cos))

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

            for alias in ch.alias_phrases:
                al = _normalize_text(alias).strip().lower()
                if len(al) >= 2 and (al == norm_query_lower or al in norm_query_lower):
                    bonus += 0.22
                    break

            if q_token_set and ch.title_tokens:
                overlap_ratio = len(q_token_set & ch.title_tokens) / max(1, len(q_token_set))
                bonus += 0.12 * overlap_ratio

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

        bm25_scale = max(max_bm25, 1e-6)
        for item in scored_raw:
            rel_bm25 = item["bm25"] / bm25_scale
            sat_bm25 = item["bm25"] / (item["bm25"] + 3.5)
            norm_bm25 = 0.65 * rel_bm25 + 0.35 * sat_bm25
            item["norm_bm25"] = norm_bm25
            base_hybrid = 0.55 * norm_bm25 + 0.45 * item["tfidf"]
            item["lexical_score"] = (base_hybrid + item["bonus"]) * item["org_boost"]

        scored_raw.sort(key=lambda x: x["lexical_score"], reverse=True)

        deduped: list[dict[str, Any]] = []
        entity_items: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
        for item in scored_raw:
            ch = item["chunk"]
            entity_key = (ch.source_type, ch.origin, ch.source_id)
            bucket = entity_items[entity_key]
            if len(bucket) < max_per_entity:
                item["matched_chunks_count"] = 1
                bucket.append(item)
                deduped.append(item)
            else:
                bucket[0]["matched_chunks_count"] += 1

        all_scoped_chunks: list[tuple[int, _IndexedChunk]] = []
        if embedding_enabled:
            for idx, ch in enumerate(_INDEX.chunks):
                if _chunk_in_scope(ch):
                    all_scoped_chunks.append((idx, ch))

    # Lock released: full-corpus Gemini/OpenAI Dense Vector Recall + RRF Fusion + optional Rerank
    scoring_mode = "hybrid_bm25_tfidf"
    if embedding_enabled and (deduped or all_scoped_chunks):
        provider = resolve_embedding_provider(runtime)
        emb_model = _resolve_embedding_model(runtime, provider)
        persisted_map = _load_persisted_vectors_for_model(db, emb_model)
        query_hash = hashlib.sha1(f"q:{cleaned_query}".encode("utf-8")).hexdigest()[:16]

        # Embed query (and any uncached chunks in full scope up to 128 per request)
        uncached_chunks = [
            ch for _, ch in all_scoped_chunks if ch.content_hash not in persisted_map
        ][:128]
        q_vecs = _INDEX._fetch_embeddings(
            [cleaned_query],
            [query_hash],
            runtime,
            db=db,
            task_type="RETRIEVAL_QUERY",
        )
        if q_vecs and len(q_vecs) == 1:
            q_emb = q_vecs[0]
            if uncached_chunks:
                new_vecs = _INDEX._fetch_embeddings(
                    [ch.search_text for ch in uncached_chunks],
                    [ch.content_hash for ch in uncached_chunks],
                    runtime,
                    db=db,
                    task_type="RETRIEVAL_DOCUMENT",
                )
                if new_vecs and len(new_vecs) == len(uncached_chunks):
                    for ch, vec in zip(uncached_chunks, new_vecs, strict=True):
                        persisted_map[ch.content_hash] = vec

            # Compute full-corpus dense cosine scores across ALL persisted scoped chunks
            dense_ranked: list[tuple[int, _IndexedChunk, float]] = []
            for orig_idx, ch in all_scoped_chunks:
                vec = persisted_map.get(ch.content_hash)
                if vec is None:
                    continue
                cos = _cosine_dense(q_emb, vec)
                dense_ranked.append((orig_idx, ch, cos))

            if dense_ranked:
                scoring_mode = "hybrid_bm25_tfidf_embedding"
                dense_ranked.sort(key=lambda x: x[2], reverse=True)
                dense_rank_map: dict[int, tuple[int, float]] = {
                    orig_idx: (rank, cos) for rank, (orig_idx, _ch, cos) in enumerate(dense_ranked, start=1)
                }
                lexical_by_idx: dict[int, dict[str, Any]] = {it["idx"]: it for it in deduped}

                # RRF + weighted hybrid fusion for lexical hits
                rrf_k = 60.0
                for lex_rank, it in enumerate(deduped, start=1):
                    d_info = dense_rank_map.get(it["idx"])
                    emb_cos = d_info[1] if d_info is not None else None
                    it["embedding_score"] = emb_cos
                    rrf_bonus = (1.0 / (rrf_k + lex_rank)) + (
                        (1.0 / (rrf_k + d_info[0])) if d_info is not None else 0.0
                    )
                    if emb_cos is not None:
                        fused = (
                            0.38 * it["norm_bm25"]
                            + 0.22 * it["tfidf"]
                            + 0.40 * emb_cos
                            + it["bonus"]
                            + 6.0 * rrf_bonus
                        ) * it["org_boost"]
                    else:
                        fused = it["lexical_score"]
                    it["final_score"] = fused

                # Add pure-semantic dense hits that had zero lexical overlap across the ENTIRE corpus
                dense_entity_counts: Counter[tuple[str, str, int]] = Counter(
                    (it["chunk"].source_type, it["chunk"].origin, it["chunk"].source_id) for it in deduped
                )
                for dense_rank, (orig_idx, ch, emb_cos) in enumerate(dense_ranked[: max(top_k * 3, 24)], start=1):
                    if orig_idx in lexical_by_idx or emb_cos < 0.35:
                        continue
                    entity_key = (ch.source_type, ch.origin, ch.source_id)
                    if dense_entity_counts[entity_key] >= max_per_entity:
                        continue
                    dense_entity_counts[entity_key] += 1
                    org_boost = (
                        1.08
                        if (organization_id is not None and ch.organization_id == organization_id)
                        else 1.0
                    )
                    rrf_bonus = 1.0 / (rrf_k + dense_rank)
                    deduped.append(
                        {
                            "idx": orig_idx,
                            "chunk": ch,
                            "bm25": 0.0,
                            "tfidf": 0.0,
                            "norm_bm25": 0.0,
                            "bonus": 0.0,
                            "org_boost": org_boost,
                            "lexical_score": 0.0,
                            "embedding_score": emb_cos,
                            "final_score": (emb_cos * 0.72 + 6.0 * rrf_bonus) * org_boost,
                            "matched_chunks_count": 1,
                        }
                    )
            else:
                for it in deduped:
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

    if not deduped:
        return {
            "query": cleaned_query,
            "total": 0,
            "hits": [],
            "category_counts": {},
            "scoring_mode": scoring_mode,
        }

    deduped.sort(key=lambda x: x["final_score"], reverse=True)

    # Optional external Rerank API pass on top candidates
    if (runtime.get("rerank_api_key") or "").strip() and (runtime.get("rerank_base_url") or "").strip():
        rerank_candidates = deduped[: max(top_k * 2, 12)]
        rerank_scores = _call_rerank_api(
            cleaned_query,
            [it["chunk"].search_text for it in rerank_candidates],
            runtime,
        )
        if rerank_scores and len(rerank_scores) == len(rerank_candidates):
            scoring_mode = f"{scoring_mode}_rerank"
            for it, rsc in zip(rerank_candidates, rerank_scores, strict=True):
                it["rerank_score"] = rsc
                it["final_score"] = 0.65 * rsc + 0.35 * it["final_score"]
            deduped.sort(key=lambda x: x["final_score"], reverse=True)

    top_items = deduped[:top_k]
    hits: list[dict[str, Any]] = []
    category_counts: dict[str, int] = Counter()

    for it in top_items:
        ch = it["chunk"]
        matched_terms = _extract_matched_terms(cleaned_query, ch, query_tokens)
        snippet = _extract_snippet(ch.text, matched_terms, max_len=240)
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
    exclude_self_minutes: bool = False,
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

    # 1. Run unified hybrid search scoped to meeting's organization (+ ancestors/global),
    # optionally excluding the current meeting's own minutes during minutes regeneration.
    search_res = search_knowledge_with_meta(
        db=db,
        query=effective_query,
        categories=None,
        organization_id=organization_id,
        top_k=max(top_k, 10),
        exclude_meeting_id=meeting_id if exclude_self_minutes else None,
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


def rebuild_index(db: Session, *, vectorize: bool = True) -> dict[str, Any]:
    """Force full rebuild of the hybrid RAG index and pre-vectorize corpus chunks when Embedding is configured."""
    invalidate_rag_cache()
    _INDEX.rebuild(db)
    if vectorize:
        _INDEX.vectorize_corpus(db)
    return _INDEX.get_stats_dict(db)


def get_document_chunks_preview(db: Session, doc_id: int) -> dict[str, Any]:
    """Return chunk breakdown and vectorization status for a specific KnowledgeDocument."""
    _INDEX.ensure_fresh(db)
    runtime = get_runtime_settings(db)
    provider = resolve_embedding_provider(runtime)
    model = _resolve_embedding_model(runtime, provider)
    persisted_dims: dict[str, int] = {}
    try:
        for chash, vjson in (
            db.query(KnowledgeEmbeddingCache.content_hash, KnowledgeEmbeddingCache.vector_json)
            .filter(KnowledgeEmbeddingCache.model == model)
            .all()
        ):
            try:
                vec = json.loads(vjson) if vjson else []
                persisted_dims[str(chash)] = len(vec) if isinstance(vec, list) else 0
            except Exception:
                persisted_dims[str(chash)] = 0
    except Exception:
        persisted_dims = {}

    with _INDEX._lock:
        doc_chunks = [
            ch
            for ch in _INDEX.chunks
            if ch.origin == "knowledge_document" and ch.source_id == doc_id
        ]
    doc_chunks.sort(key=lambda c: int(c.metadata.get("chunk_index", 0)))
    items = []
    for pos, ch in enumerate(doc_chunks):
        cidx = int(ch.metadata.get("chunk_index", pos))
        dim = persisted_dims.get(ch.content_hash, 0)
        has_vec = ch.content_hash in persisted_dims
        items.append(
            {
                "chunk_id": ch.chunk_key,
                "index": cidx,
                "chunk_index": cidx,
                "chunk_count": int(ch.metadata.get("total_chunks", len(doc_chunks) or 1)),
                "section_heading": str(ch.metadata.get("section_heading") or ""),
                "text": ch.text,
                "length": len(ch.text),
                "char_length": len(ch.text),
                "content_hash": ch.content_hash,
                "has_embedding": has_vec,
                "vectorized": has_vec,
                "embedding_dim": dim,
            }
        )
    return {
        "document_id": doc_id,
        "embedding_provider": provider,
        "embedding_model": model,
        "total_chunks": len(items),
        "vectorized_chunks": sum(1 for it in items if it["has_embedding"]),
        "chunks": items,
    }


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




# Re-export glossary mining helpers for backward compatibility.
from app.services.glossary_miner import (
    _KNOWN_TECH_TERMS,
    _infer_term_category,
    suggest_glossary_terms,
)

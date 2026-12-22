"""MeetingMind Minutes Agent orchestrator implementing all 9 tools, read-only SQL sandbox, and version control."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import difflib
from functools import lru_cache
import html
import json
import logging
from pathlib import Path
import re
import sqlite3
import time
from collections.abc import AsyncGenerator, Callable
from typing import Any, Optional

import anyio
import httpx
from markdown_it import MarkdownIt
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session, joinedload, selectinload

from app.core.config import desktop_time, get_runtime_settings, utc_now
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Participant,
    TranscriptSegment,
)
from app.services.asr_service import bundled_model, canonical_mode
from app.services.llm_service import (
    _is_action, _is_decision, _is_risk, format_timestamp, get_llm_config, llm_service,
)
from app.services.minutes_content import apply_text_revision, summary_span
from app.services.rag_service import (
    find_glossary_matches as rag_find_glossary_matches,
    get_meeting_rag_context as rag_get_meeting_context,
    invalidate_rag_cache,
)

logger = logging.getLogger("meetingmind.agent")


# ---------------------------------------------------------------------------
# Tool Labels & Constants
# ---------------------------------------------------------------------------
TOOL_LABELS: dict[str, str] = {
    "organize_transcript": "转写口语整理",
    "meeting_sql_agent": "会议数据只读 SQL Agent",
    "correct_terminology": "专业术语纠偏",
    "retrieve_knowledge": "混合 RAG 知识检索",
    "generate_minutes": "结构化纪要生成",
    "extract_action_items": "行动待办抽取",
    "translate_and_polish": "双语翻译与润色",
    "stream_voice_qa": "流式语音会议问答",
    "generate_email_draft": "跟进邮件草稿生成",
    "intent_router": "问答意图路由",
    "transcript_search": "会议转写溯源检索",
}

AGENT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_meeting_transcripts",
            "description": "在当前会议的带时间戳转写片段中检索与问题最相关的发言原话、说话人与时间点。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或问题要点"},
                    "top_k": {"type": "integer", "description": "返回片段数，默认 5", "default": 5},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "retrieve_knowledge",
            "description": "在五大知识源（项目资料、历史纪要、专业术语表、参会人信息、会议模板）中执行混合 RAG 检索。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "知识库检索查询词"},
                    "top_k": {"type": "integer", "description": "返回命中条数，默认 6", "default": 6},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "meeting_sql_agent",
            "description": "执行严格只读 SELECT 查询统计会议、待办事项、参会人、会议室、组织、术语或运行日志等结构化数据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "自然语言统计或清单查询问题"},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "organize_transcript",
            "description": "整理会议转写文本，去除口语填充词、修正标点并顺滑语病。",
            "parameters": {
                "type": "object",
                "properties": {
                    "merge_adjacent": {"type": "boolean", "description": "是否合并相邻同说话人碎句", "default": True},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "correct_terminology",
            "description": "基于专业术语表和上下文语境纠正转写文本中的专业名词误识别或同音错字。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_minutes",
            "description": "编排整理、纠偏、RAG 检索并生成带版本号的结构化会议纪要与 Markdown 报告。",
            "parameters": {
                "type": "object",
                "properties": {
                    "template_id": {"type": "integer", "description": "会议模板 ID"},
                    "language": {"type": "string", "description": "目标纪要语言（zh / en）"},
                    "custom_instructions": {"type": "string", "description": "额外生成要求"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_action_items",
            "description": "从会议转写与纪要中抽取带负责人、截止日期与优先级的待办事项清单。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "translate_and_polish",
            "description": "结合术语表对会议转写和纪要全文执行双语翻译与专业润色。",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_language": {"type": "string", "description": "源语言"},
                    "target_language": {"type": "string", "description": "目标语言"},
                    "include_minutes": {"type": "boolean", "default": True},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_email_draft",
            "description": "基于会议纪要摘要、关键决议、待办清单与风险项起草可发送的跟进邮件草稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "language": {"type": "string", "enum": ["zh", "en", "bilingual"], "default": "zh"},
                    "recipients": {"type": "string", "description": "收件人邮箱列表"},
                    "custom_note": {"type": "string", "description": "补充语气或重点说明"},
                },
            },
        },
    },
]


def get_agent_tool_schemas() -> list[dict[str, Any]]:
    """Return registered OpenAI-compatible function-calling schemas for all MeetingMind Agent tools."""
    return [dict(item) for item in AGENT_TOOL_SCHEMAS]

ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "organizations",
        "meeting_rooms",
        "participants",
        "meeting_templates",
        "meetings",
        "meeting_participants",
        "transcript_segments",
        "minutes_documents",
        "minutes_versions",
        "action_items",
        "knowledge_documents",
        "glossary_terms",
        "agent_run_logs",
        "email_drafts",
    }
)

FORBIDDEN_TABLE_PREFIXES: tuple[str, ...] = (
    "sqlite_",
    "pragma_",
)

FORBIDDEN_TABLE_NAMES: frozenset[str] = frozenset(
    {
        "system_settings",
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
        "sqlite_sequence",
    }
)

FORBIDDEN_SQL_KEYWORDS: frozenset[str] = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "REPLACE",
        "TRUNCATE",
        "PRAGMA",
        "ATTACH",
        "DETACH",
        "VACUUM",
        "REINDEX",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "RELEASE",
        "TRIGGER",
        "LOAD_EXTENSION",
        "EXPLAIN",
        "ANALYZE",
    }
)

DANGEROUS_QUESTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdrop\s+(table|database|index|view|trigger)\b", re.IGNORECASE),
    re.compile(r"\bdelete\s+from\b", re.IGNORECASE),
    re.compile(r"\btruncate\s+table\b", re.IGNORECASE),
    re.compile(r"\bupdate\s+[a-z_][a-z0-9_]*\s+set\b", re.IGNORECASE),
    re.compile(r"\binsert\s+into\b", re.IGNORECASE),
    re.compile(r"\balter\s+table\b", re.IGNORECASE),
    re.compile(r"\bcreate\s+(table|trigger|index|view)\b", re.IGNORECASE),
    re.compile(r"\bpragma\s+[a-z_]", re.IGNORECASE),
    re.compile(r"\bpragma_[a-z0-9_]+\b", re.IGNORECASE),
    re.compile(r"\battach\s+database\b", re.IGNORECASE),
    re.compile(r";\s*(drop|delete|update|insert|alter|create|pragma|attach|vacuum|replace)\b", re.IGNORECASE),
    re.compile(r'["`\[]?\bsqlite_(?:master|schema|temp_master|temp_schema|sequence)\b["`\]]?', re.IGNORECASE),
    re.compile(r'["`\[]?\bsystem_settings\b["`\]]?', re.IGNORECASE),
    re.compile(r"(删除表|清空表|删库|篡改数据|修改数据库|写入数据库|执行\s*drop|执行\s*delete)", re.IGNORECASE),
)

_RAW_SQL_QUESTION_RE = re.compile(
    r"^\s*(?:SELECT\s+.+\bFROM\b|WITH\s+(?:RECURSIVE\s+)?[\"'\`\[]?[A-Za-z_][A-Za-z0-9_]*[\"'\`\]]?\s+AS\s*\()",
    re.IGNORECASE | re.DOTALL,
)

_FROM_CLAUSE_END_KEYWORDS: frozenset[str] = frozenset(
    {"WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "UNION", "INTERSECT", "EXCEPT", "WINDOW", "VALUES"}
)

_JOIN_PREFIX_KEYWORDS: frozenset[str] = frozenset(
    {"JOIN", "LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS", "NATURAL"}
)

_NON_ALIAS_KEYWORDS: frozenset[str] = (
    _FROM_CLAUSE_END_KEYWORDS | _JOIN_PREFIX_KEYWORDS | {"ON", "USING", "SET", "INTO", "AS"}
)


class SqlSafetyError(ValueError):
    """Raised when a SQL query or request violates strict read-only SELECT safety rules."""


# ---------------------------------------------------------------------------
# Strict Read-Only SQL Validator (Lexer / Allowlist / Sandbox)
# ---------------------------------------------------------------------------
def _strip_sql_string_literals(sql: str) -> str:
    """Mask ONLY single-quoted SQL string literals ('...') while preserving quoted identifiers."""
    result: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            result.append("''")
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlSafetyError("安全拦截：SQL 语句存在未闭合的字符串引号")
        else:
            result.append(ch)
            i += 1
    return "".join(result)


def _tokenize_sql(sql: str) -> list[tuple[str, str, bool]]:
    """Tokenize SQLite SQL preserving quoted identifiers (\"...\", `...`, [...]) and rejecting comments/;."""
    tokens: list[tuple[str, str, bool]] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch.isspace():
            i += 1
            continue

        # Single-quoted string literal
        if ch == "'":
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlSafetyError("安全拦截：SQL 语句存在未闭合的字符串引号")
            tokens.append(("STRING", "''", False))
            continue

        # Reject comments outside string literals
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            raise SqlSafetyError("安全拦截：只读 SQL 沙箱禁止包含 SQL 注释符号（-- 或 /* */）")
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            raise SqlSafetyError("安全拦截：只读 SQL 沙箱禁止包含 SQL 注释符号（-- 或 /* */）")
        if ch == "*" and i + 1 < n and sql[i + 1] == "/":
            raise SqlSafetyError("安全拦截：只读 SQL 沙箱禁止包含 SQL 注释符号（-- 或 /* */）")

        # Reject multi-statement semicolon outside string literals
        if ch == ";":
            raise SqlSafetyError("安全拦截：禁止多语句分号拼接执行")

        # Quoted identifiers: "...", `...`, [...]
        if ch in ('"', "`"):
            quote_ch = ch
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                if sql[i] == quote_ch:
                    if i + 1 < n and sql[i + 1] == quote_ch:
                        buf.append(quote_ch)
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                buf.append(sql[i])
                i += 1
            if not closed:
                raise SqlSafetyError("安全拦截：SQL 语句存在未闭合的标识符引号")
            ident = "".join(buf).strip()
            if not ident:
                raise SqlSafetyError("安全拦截：检测到空标识符")
            tokens.append(("IDENT", ident, True))
            continue

        if ch == "[":
            i += 1
            end_idx = sql.find("]", i)
            if end_idx == -1:
                raise SqlSafetyError("安全拦截：SQL 语句存在未闭合的方括号标识符")
            ident = sql[i:end_idx].strip()
            if not ident:
                raise SqlSafetyError("安全拦截：检测到空的方括号标识符")
            tokens.append(("IDENT", ident, True))
            i = end_idx + 1
            continue

        # Punctuation
        if ch == "(":
            tokens.append(("LPAREN", "(", False))
            i += 1
            continue
        if ch == ")":
            tokens.append(("RPAREN", ")", False))
            i += 1
            continue
        if ch == ",":
            tokens.append(("COMMA", ",", False))
            i += 1
            continue
        if ch == ".":
            tokens.append(("DOT", ".", False))
            i += 1
            continue

        # Unquoted identifier / keyword
        if ch.isalpha() or ch == "_":
            start = i
            i += 1
            while i < n and (sql[i].isalnum() or sql[i] == "_"):
                i += 1
            tokens.append(("IDENT", sql[start:i], False))
            continue

        # Numeric literal or operator
        tokens.append(("OTHER", ch, False))
        i += 1

    return tokens


def _find_matching_rparen(tokens: list[tuple[str, str, bool]], lparen_idx: int) -> int:
    depth = 0
    for idx in range(lparen_idx, len(tokens)):
        kind = tokens[idx][0]
        if kind == "LPAREN":
            depth += 1
        elif kind == "RPAREN":
            depth -= 1
            if depth == 0:
                return idx
    raise SqlSafetyError("安全拦截：SQL 语句括号未正确闭合")


def _extract_cte_names(tokens: list[tuple[str, str, bool]]) -> set[str]:
    """Collect CTE names defined in any WITH [RECURSIVE] ... AS (...) clause."""
    cte_names: set[str] = set()
    n = len(tokens)
    i = 0
    while i < n:
        kind, val, quoted = tokens[i]
        if kind == "IDENT" and not quoted and val.upper() == "WITH":
            j = i + 1
            if j < n and tokens[j][0] == "IDENT" and not tokens[j][2] and tokens[j][1].upper() == "RECURSIVE":
                j += 1
            while j < n:
                if tokens[j][0] != "IDENT":
                    break
                cte_name = tokens[j][1].lower()
                j += 1
                # Optional CTE column list: cte(col1, col2)
                if j < n and tokens[j][0] == "LPAREN":
                    j = _find_matching_rparen(tokens, j) + 1
                if j >= n or tokens[j][0] != "IDENT" or tokens[j][2] or tokens[j][1].upper() != "AS":
                    break
                j += 1
                # Optional MATERIALIZED / NOT MATERIALIZED
                if j < n and tokens[j][0] == "IDENT" and not tokens[j][2] and tokens[j][1].upper() == "NOT":
                    j += 1
                if j < n and tokens[j][0] == "IDENT" and not tokens[j][2] and tokens[j][1].upper() == "MATERIALIZED":
                    j += 1
                if j >= n or tokens[j][0] != "LPAREN":
                    break
                cte_names.add(cte_name)
                j = _find_matching_rparen(tokens, j) + 1
                if j < n and tokens[j][0] == "COMMA":
                    j += 1
                    continue
                break
        i += 1
    return cte_names


def _validate_table_identifier(table_name: str, cte_names: set[str]) -> None:
    low = table_name.strip().lower()
    if (
        low in FORBIDDEN_TABLE_NAMES
        or any(low.startswith(pfx) for pfx in FORBIDDEN_TABLE_PREFIXES)
        or (low not in ALLOWED_TABLES and low not in cte_names)
    ):
        raise SqlSafetyError(f"安全拦截：数据表 `{table_name}` 不在只读白名单范围内")


def _validate_from_clause_tokens(
    tokens: list[tuple[str, str, bool]],
    start_idx: int,
    end_idx: int,
    cte_names: set[str],
) -> None:
    """Validate all table sources in a FROM/JOIN sequence, including comma-joins and parenthesized joins."""
    i = start_idx

    def _consume_table_source(pos: int) -> int:
        if pos >= end_idx:
            raise SqlSafetyError("安全拦截：FROM/JOIN 后缺少有效数据表名称")
        kind, val, _ = tokens[pos]
        if kind == "LPAREN":
            rparen = _find_matching_rparen(tokens, pos)
            if rparen >= end_idx:
                raise SqlSafetyError("安全拦截：SQL 括号范围异常")
            inner_start = pos + 1
            if (
                inner_start < rparen
                and tokens[inner_start][0] == "IDENT"
                and not tokens[inner_start][2]
                and tokens[inner_start][1].upper() in {"SELECT", "WITH"}
            ):
                # Subquery table source: its inner FROM/JOIN clauses are validated by the outer token scan
                pos = rparen + 1
            else:
                # Parenthesized table list / join expression e.g. FROM (meetings, system_settings)
                _validate_from_clause_tokens(tokens, inner_start, rparen, cte_names)
                pos = rparen + 1
        elif kind == "IDENT":
            # Support optional schema qualification (only `main.<allowed_table>` permitted)
            if pos + 2 < end_idx and tokens[pos + 1][0] == "DOT" and tokens[pos + 2][0] == "IDENT":
                schema_name = val.strip().lower()
                if schema_name != "main":
                    raise SqlSafetyError(f"安全拦截：禁止跨 Schema 访问 `{val}.{tokens[pos + 2][1]}`")
                table_name = tokens[pos + 2][1]
                pos += 3
            else:
                table_name = val
                pos += 1
            # Reject table-valued functions (e.g., pragma_table_info(...), generate_series(...))
            if pos < end_idx and tokens[pos][0] == "LPAREN":
                raise SqlSafetyError(f"安全拦截：禁止调用表值函数 `{table_name}(...)`")
            _validate_table_identifier(table_name, cte_names)
        else:
            raise SqlSafetyError(f"安全拦截：FROM/JOIN 后存在非法目标 `{val}`")

        # Consume optional table alias: [AS] alias
        if pos < end_idx and tokens[pos][0] == "IDENT" and not tokens[pos][2] and tokens[pos][1].upper() == "AS":
            pos += 1
            if pos < end_idx and tokens[pos][0] == "IDENT":
                pos += 1
        elif (
            pos < end_idx
            and tokens[pos][0] == "IDENT"
            and (tokens[pos][2] or tokens[pos][1].upper() not in _NON_ALIAS_KEYWORDS)
        ):
            pos += 1

        # Optional INDEXED BY / NOT INDEXED clause
        if pos < end_idx and tokens[pos][0] == "IDENT" and not tokens[pos][2] and tokens[pos][1].upper() == "NOT":
            if pos + 1 < end_idx and tokens[pos + 1][0] == "IDENT" and tokens[pos + 1][1].upper() == "INDEXED":
                pos += 2
        elif pos < end_idx and tokens[pos][0] == "IDENT" and not tokens[pos][2] and tokens[pos][1].upper() == "INDEXED":
            if pos + 2 < end_idx and tokens[pos + 1][1].upper() == "BY":
                pos += 3
        return pos

    i = _consume_table_source(i)
    while i < end_idx:
        kind, val, quoted = tokens[i]
        if kind == "RPAREN":
            break
        if kind == "IDENT" and not quoted and val.upper() in _FROM_CLAUSE_END_KEYWORDS:
            break
        if kind == "COMMA":
            i = _consume_table_source(i + 1)
            continue
        if kind == "IDENT" and not quoted and val.upper() in _JOIN_PREFIX_KEYWORDS:
            j = i
            while j < end_idx and tokens[j][0] == "IDENT" and not tokens[j][2] and tokens[j][1].upper() in _JOIN_PREFIX_KEYWORDS:
                is_join = tokens[j][1].upper() == "JOIN"
                j += 1
                if is_join:
                    break
            i = _consume_table_source(j)
            continue
        if kind == "IDENT" and not quoted and val.upper() in {"ON", "USING"}:
            i += 1
            depth = 0
            while i < end_idx:
                tk, tv, tq = tokens[i]
                if tk == "LPAREN":
                    depth += 1
                elif tk == "RPAREN":
                    if depth == 0:
                        break
                    depth -= 1
                elif depth == 0:
                    if tk == "COMMA":
                        break
                    if tk == "IDENT" and not tq and tv.upper() in (_FROM_CLAUSE_END_KEYWORDS | _JOIN_PREFIX_KEYWORDS):
                        break
                i += 1
            continue
        i += 1


def validate_readonly_sql(sql: str) -> str:
    """Validate that SQL is a single, safe, strictly read-only SELECT statement over allowed tables."""
    if not sql or not isinstance(sql, str):
        raise SqlSafetyError("SQL 语句不能为空")

    cleaned = sql.strip()
    # Allow a single trailing semicolon, disallow comments & multi-statements
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if not cleaned:
        raise SqlSafetyError("SQL 语句不能为空")

    # Strip single-quoted literals ONLY (preserve double-quoted/backtick/bracket identifiers)
    stripped_literals = _strip_sql_string_literals(cleaned)
    tokens = _tokenize_sql(stripped_literals)
    if not tokens:
        raise SqlSafetyError("SQL 语句不能为空")

    # Must begin with unquoted SELECT or WITH
    first_kind, first_val, first_quoted = tokens[0]
    if first_kind != "IDENT" or first_quoted or first_val.upper() not in {"SELECT", "WITH"}:
        raise SqlSafetyError("安全拦截：仅允许执行只读 SELECT / WITH SELECT 查询语句")

    has_select = False
    for kind, val, quoted in tokens:
        if kind != "IDENT":
            continue
        low = val.strip().lower()
        upper = val.strip().upper()
        if not quoted and upper == "SELECT":
            has_select = True
        if not quoted and upper in FORBIDDEN_SQL_KEYWORDS:
            raise SqlSafetyError(f"安全拦截：检测到禁止的非只读关键字 `{upper}`")
        if low in FORBIDDEN_TABLE_NAMES or any(low.startswith(pfx) for pfx in FORBIDDEN_TABLE_PREFIXES):
            raise SqlSafetyError(f"安全拦截：禁止访问敏感或 SQLite 系统表 `{val}`")

    if not has_select:
        raise SqlSafetyError("安全拦截：查询中必须包含有效的 SELECT 主句")

    cte_names = _extract_cte_names(tokens)

    # Validate every FROM clause across top-level query, CTEs, and all nested subqueries
    n = len(tokens)
    for idx, (kind, val, quoted) in enumerate(tokens):
        if kind == "IDENT" and not quoted and val.upper() == "FROM":
            _validate_from_clause_tokens(tokens, idx + 1, n, cte_names)

    return cleaned


def _check_dangerous_question(question: str) -> None:
    for pattern in DANGEROUS_QUESTION_PATTERNS:
        if pattern.search(question):
            raise SqlSafetyError("安全拦截：检测到潜在写操作、敏感表或 SQL 注入意图，SQL Agent 仅支持只读业务数据查询")
    if _RAW_SQL_QUESTION_RE.match(question or ""):
        # If the user submitted a raw SELECT/WITH statement directly, validate it strictly upfront
        validate_readonly_sql(question)


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------
@lru_cache(maxsize=2048)
def _compile_alias_pattern(alias: str) -> re.Pattern[str]:
    """Compile case-insensitive alias regex with ASCII word boundaries (LRU-cached)."""
    is_ascii = bool(re.fullmatch(r"[A-Za-z0-9\s._-]+", alias))
    if is_ascii:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", re.IGNORECASE)
    return re.compile(re.escape(alias), re.IGNORECASE)


def _require_meeting(db: Session, meeting_id: int) -> Meeting:
    meeting = (
        db.query(Meeting)
        .options(
            joinedload(Meeting.organization),
            joinedload(Meeting.room),
            joinedload(Meeting.template),
            joinedload(Meeting.host),
            joinedload(Meeting.minutes),
            selectinload(Meeting.participant_links).joinedload(MeetingParticipant.participant),
            selectinload(Meeting.transcripts),
            selectinload(Meeting.action_items),
        )
        .filter(Meeting.id == meeting_id)
        .first()
    )
    if not meeting:
        raise LookupError(f"会议 #{meeting_id} 不存在")
    return meeting


_load_meeting_for_agent = _require_meeting


class MeetingWriteConflict(RuntimeError):
    """The user or another pipeline changed the source while a write was pending."""


def _begin_meeting_write(db: Session, meeting: Meeting, expected_version: int | None = None) -> None:
    # Wait for external services before taking the SQLite write lock. The timestamp
    # catches edits during inference, expected_version catches an older open editor.
    with db.no_autoflush:
        changed = (
            db.query(Meeting)
            .filter(Meeting.id == meeting.id, Meeting.updated_at == meeting.updated_at)
            .update({Meeting.updated_at: utc_now()}, synchronize_session="fetch")
        )
        if changed != 1:
            db.rollback()
            raise MeetingWriteConflict("会议内容已更新，请刷新后再试。本次操作没有覆盖最新内容。")
        if expected_version is not None:
            version = db.query(MinutesDocument.current_version).filter(
                MinutesDocument.meeting_id == meeting.id
            ).scalar() or 0
            if version != expected_version:
                db.rollback()
                raise MeetingWriteConflict(
                    f"纪要已更新到 v{version}。请先复制保留草稿，再刷新并合并最新内容。"
                )


def _record_agent_run(
    db: Session,
    meeting_id: int | None,
    task_type: str,
    status: str,
    input_summary: str,
    output_summary: str,
    tool_traces: list[dict[str, Any]],
) -> AgentRunLog:
    log = AgentRunLog(
        meeting_id=meeting_id,
        task_type=task_type,
        status=status,
        input_summary=input_summary[:1000],
        output_summary=output_summary[:1000],
        tool_traces_json=json.dumps(tool_traces, ensure_ascii=False),
        created_at=utc_now(),
    )
    db.add(log)
    db.commit()
    return log


def _make_trace(
    step: int,
    tool: str,
    summary: str,
    duration_ms: int,
    status: str = "completed",
    detail: Any = None,
) -> dict[str, Any]:
    return {
        "step": step,
        "tool": tool,
        "label": TOOL_LABELS.get(tool, tool),
        "status": status,
        "duration_ms": max(1, int(duration_ms)),
        "summary": summary,
        "detail": detail if detail is not None else summary,
    }


def _clean_spoken_text(raw_text: str) -> str:
    """Remove spoken filler words, collapse stutters, and normalize punctuation."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    # Remove leading Chinese filler phrases ("嗯，", "啊，", "那个，", "就是说，", "呃，")
    text = re.sub(
        r"^(?:(?:嗯+|啊+|呃+|额+|那个|就是说|然后呢|对吧|其实吧)[，,、\s]*)+",
        "",
        text,
    )
    # Remove mid-sentence comma-bounded filler words
    text = re.sub(
        r"([，,；;。！？\s])(?:嗯+|啊+|呃+|额+|就是说|然后呢|那个)(?=[，,；;。！？\s])",
        r"\1",
        text,
    )
    # Remove English fillers when comma/space bounded
    text = re.sub(r"(?i)(?:^|(?<=[\s,]))(?:uh+|um+|you know|sort of)(?=[\s,]|$)", "", text)

    # Collapse repeated punctuation & whitespace
    text = re.sub(r"[，,]{2,}", "，", text)
    text = re.sub(r"[。\.]{2,}", "。", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"^[，,、；;]+", "", text).strip()

    # Ensure terminal punctuation
    if text and text[-1] not in "。！？.!?":
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", text))
        if has_cjk and re.search(r"(吗|呢|么|是否|什么|怎么|为什么)$", text):
            text += "？"
        elif has_cjk:
            text += "。"
        else:
            text += "."
    return text


def _segment_to_dict(seg: TranscriptSegment) -> dict[str, Any]:
    return {
        "id": seg.id,
        "meeting_id": seg.meeting_id,
        "seq_no": seg.seq_no,
        "speaker_name": seg.speaker_name,
        "participant_id": seg.participant_id,
        "start_time": seg.start_time,
        "end_time": seg.end_time,
        "text": seg.text,
        "cleaned_text": seg.cleaned_text,
        "translated_text": seg.translated_text,
        "language": seg.language,
        "confidence": seg.confidence,
        "source": seg.source,
    }


def _meeting_participants_as_dicts(meeting: Meeting) -> list[dict[str, Any]]:
    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    if meeting.host:
        seen.add(meeting.host.id)
        result.append(
            {
                "id": meeting.host.id,
                "name": meeting.host.name,
                "email": meeting.host.email,
                "aliases": meeting.host.aliases,
                "role_title": meeting.host.role_title,
            }
        )
    for link in meeting.participant_links:
        p = link.participant
        if p and p.id not in seen:
            seen.add(p.id)
            result.append(
                {
                    "id": p.id,
                    "name": p.name,
                    "email": p.email,
                    "aliases": p.aliases,
                    "role_title": p.role_title,
                }
            )
    return result


_UNKNOWN_SPEAKERS = {"", "未标注", "待分配", "未指定", "发言人", "unknown", "unassigned", "tbd"}


def _markdown_cell(value: Any) -> str:
    return " ".join(str(value or "").splitlines()).replace("|", "｜").strip()


def _render_minutes_markdown(
    title: str,
    summary: str,
    sections: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    risks: list[dict[str, Any]],
    action_items: list[dict[str, Any]] | None = None,
    language: str = "zh",
) -> str:
    en = language.lower().startswith("en")
    lines = [f"# {title}", "", "## Summary" if en else "## 执行摘要",
             summary or ("No summary available." if en else "暂无摘要。"), ""]

    if sections:
        lines.append("## Topics" if en else "## 核心议题与章节要点")
        for sec in sections:
            ts = f" `({sec['timestamp']})`" if sec.get("timestamp") else ""
            heading = sec.get("title") or ("Topic" if en else "章节")
            lines.append(f"### {heading}{ts}")
            if sec.get("summary"):
                lines.append(f"> {sec['summary']}")
            for pt in sec.get("points") or sec.get("bullets") or []:
                lines.append(f"- {pt}")
            lines.append("")

    lines.append("## Decisions" if en else "## 关键决议事项")
    if decisions:
        for idx, d in enumerate(decisions, 1):
            if isinstance(d, dict):
                txt = d.get("decision") or d.get("content") or ""
                meta = []
                owner = str(d.get("owner") or "").strip()
                if owner.casefold() not in _UNKNOWN_SPEAKERS:
                    meta.append(("Owner: " if en else "确认人：") + owner)
                if d.get("timestamp"):
                    meta.append(("Time: " if en else "时间：") + str(d["timestamp"]))
                suffix = ""
                if meta:
                    suffix = f" ({', '.join(meta)})" if en else f"（{'，'.join(meta)}）"
                lines.append(f"{idx}. {txt}{suffix}")
            else:
                lines.append(f"{idx}. {d}")
    else:
        lines.append("- No explicit decisions identified in the transcript." if en else "- 文字稿中未识别到明确决议。")
    lines.append("")

    lines.append("## Risks and blockers" if en else "## 风险点与阻塞项")
    if risks:
        for r in risks:
            if isinstance(r, dict):
                txt = r.get("risk") or r.get("content") or ""
                severity = str(r.get("severity") or "").strip().upper()
                if not en:
                    severity = {"LOW": "低", "MEDIUM": "中", "HIGH": "高", "CRITICAL": "严重"}.get(severity, severity)
                label = f"**[{severity}]** " if severity else ""
                mitigation = str(r.get("mitigation") or "").strip()
                mit = ((" | Mitigation: " if en else " | 建议措施：") + mitigation) if mitigation else ""
                lines.append(f"- {label}{txt}{mit}")
            else:
                lines.append(f"- {r}")
    else:
        lines.append("- No explicit risks identified in the transcript." if en else "- 文字稿中未识别到明确风险。")
    lines.append("")

    if action_items:
        lines.append("## Action items" if en else "## 行动待办清单")
        lines.append("| Task | Owner | Due | Priority |" if en else "| 待办事项 | 负责人 | 截止日期 | 优先级 |")
        lines.append("| --- | --- | --- | --- |")
        for action in action_items:
            owner = str(action.get("assignee_name") or "").strip()
            if owner.casefold() in _UNKNOWN_SPEAKERS:
                owner = "Unassigned" if en else "待分配"
            priority = action.get("priority") or "medium"
            if not en:
                priority = {"low": "低", "medium": "中", "high": "高", "urgent": "紧急"}.get(priority, priority)
            cells = (action.get("title"), owner, action.get("due_date") or ("TBD" if en else "待定"), priority)
            lines.append("| " + " | ".join(map(_markdown_cell, cells)) + " |")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------
# Tool 1: Organize Transcript
# ---------------------------------------------------------------------------
def _organize_transcript_core(
    db: Session, meeting: Meeting, merge_adjacent: bool = True
) -> tuple[list[TranscriptSegment], int, int]:
    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc(), TranscriptSegment.id.asc())
        .all()
    )
    if not segments:
        return [], 0, 0

    merged_count = 0
    kept: list[TranscriptSegment] = []

    if merge_adjacent:
        for seg in segments:
            if kept:
                prev = kept[-1]
                gap = float(seg.start_time) - float(prev.end_time)
                prev_raw = (prev.cleaned_text or prev.text or "").strip()
                speaker = (prev.speaker_name or "").strip()
                same_speaker = (
                    speaker.casefold() not in _UNKNOWN_SPEAKERS
                    and speaker == (seg.speaker_name or "").strip()
                    and prev.participant_id == seg.participant_id
                )
                can_merge = (
                    not (prev.cleaned_text or seg.cleaned_text or prev.translated_text or seg.translated_text)
                    and prev.source == seg.source and prev.language == seg.language
                )
                # Merge short fragmented utterances from the same speaker within 2.5s
                is_fragment = (
                    len(prev_raw) < 28
                    and (not prev_raw or prev_raw[-1] not in "。！？.!?")
                    and len(prev_raw) + len(seg.text or "") <= 260
                )
                if same_speaker and can_merge and 0 <= gap <= 2.5 and is_fragment:
                    prev.text = f"{prev.text.rstrip()} {seg.text.lstrip()}".strip()
                    prev.cleaned_text = None
                    prev.end_time = max(float(prev.end_time), float(seg.end_time))
                    db.delete(seg)
                    merged_count += 1
                    continue
            kept.append(seg)
    else:
        kept = list(segments)

    updated_count = 0
    llm_cfg = get_llm_config(db)
    pre_cleaned: list[tuple[TranscriptSegment, str, str]] = []
    for idx, seg in enumerate(kept, 1):
        if seg.seq_no != idx:
            seg.seq_no = idx
        base = (seg.cleaned_text or seg.text or "").strip()
        cleaned = _clean_spoken_text(base)
        pre_cleaned.append((seg, base, cleaned))

    if llm_cfg.is_configured and pre_cleaned:
        meeting_lang = (meeting.language or "zh").strip()

        def _polish_one(item: tuple[TranscriptSegment, str, str]) -> str:
            seg_obj, _base_txt, rule_cleaned = item
            if len(rule_cleaned) < 4:
                return rule_cleaned
            llm_cleaned = llm_service.organize_utterance(
                db=None,
                speaker_name=seg_obj.speaker_name,
                raw_text=rule_cleaned,
                language=seg_obj.language or meeting_lang,
                llm_config=llm_cfg,
            )
            return llm_cleaned or rule_cleaned

        if len(pre_cleaned) > 1:
            with ThreadPoolExecutor(max_workers=4) as pool:
                polished_texts = list(pool.map(_polish_one, pre_cleaned))
        else:
            polished_texts = [_polish_one(pre_cleaned[0])]
    else:
        polished_texts = [cleaned for _, _, cleaned in pre_cleaned]

    for (seg, base, _rule_cleaned), cleaned in zip(pre_cleaned, polished_texts, strict=True):
        if cleaned != (seg.cleaned_text or ""):
            if cleaned != base:
                seg.translated_text = None
            seg.cleaned_text = cleaned
            updated_count += 1

    return kept, updated_count, merged_count


def organize_transcript(
    db: Session, meeting_id: int, merge_adjacent: bool = True
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    segments, updated_count, merged_count = _organize_transcript_core(
        db, meeting, merge_adjacent=merge_adjacent
    )
    if db.dirty or merged_count:
        _begin_meeting_write(db, meeting)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    summary = (
        f"已完成 {len(segments)} 条转写片段整理（优化标点与去口水词 {updated_count} 条"
        + (f"，合并相邻同说话人碎句 {merged_count} 条" if merged_count else "")
        + "）"
    )
    traces = [_make_trace(1, "organize_transcript", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="organize_transcript",
        status="completed",
        input_summary=f"会议 #{meeting_id} 转写整理",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "segments": segments,
        "updated_count": updated_count,
        "merged_count": merged_count,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 2: Meeting SQL Agent (Strict Read-Only SELECT Sandbox)
# ---------------------------------------------------------------------------
def _resolve_sqlite_file_path(db: Session) -> Optional[Path]:
    """Return resolved filesystem Path when `db` is backed by a file-based SQLite database."""
    try:
        bind = db.get_bind()
    except Exception:
        return None
    if bind is None or "sqlite" not in str(bind.dialect.name).lower():
        return None
    url = getattr(bind, "url", None)
    database = getattr(url, "database", None) if url is not None else None
    if not database or database == ":memory:" or str(database).startswith("file::memory:"):
        return None
    candidate = Path(str(database))
    if candidate.is_file():
        return candidate.resolve()
    return None


def _execute_readonly_sql(
    db: Session, safe_sql: str, max_rows: int = 100
) -> tuple[list[str], list[dict[str, Any]]]:
    """Execute validated read-only SQL without ever poisoning the shared SQLAlchemy connection pool."""
    sqlite_file = _resolve_sqlite_file_path(db)
    columns: list[str] = []
    rows_dicts: list[dict[str, Any]] = []

    if sqlite_file is not None:
        # Dedicated OS/driver-level read-only SQLite connection (completely isolated from SQLAlchemy pool)
        ro_uri = f"{sqlite_file.as_uri()}?mode=ro"
        ro_conn = sqlite3.connect(ro_uri, uri=True, timeout=10.0)
        try:
            ro_conn.execute("PRAGMA busy_timeout = 10000")
            ro_conn.execute("PRAGMA query_only = ON")
            cursor = ro_conn.execute(safe_sql)
            columns = [desc[0] for desc in (cursor.description or ())]
            fetched = cursor.fetchmany(max_rows)
            for row in fetched:
                rows_dicts.append(
                    {
                        col: (val.isoformat() if hasattr(val, "isoformat") else val)
                        for col, val in zip(columns, row)
                    }
                )
        finally:
            ro_conn.close()
        return columns, rows_dicts

    # Fallback for `:memory:` SQLite or non-SQLite engines: rollback on error & verify PRAGMA query_only reset
    bind = db.get_bind()
    is_sqlite = bool(bind is not None and "sqlite" in str(bind.dialect.name).lower())
    try:
        if is_sqlite:
            db.execute(sa_text("PRAGMA query_only = ON"))
        result = db.execute(sa_text(safe_sql))
        columns = list(result.keys())
        fetched = result.fetchmany(max_rows)
        for row in fetched:
            mapping = dict(row._mapping)
            rows_dicts.append(
                {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in mapping.items()}
            )
    except Exception:
        db.rollback()
        raise
    finally:
        if is_sqlite:
            try:
                db.execute(sa_text("PRAGMA query_only = OFF"))
            except Exception:
                db.rollback()
                db.execute(sa_text("PRAGMA query_only = OFF"))
            # Verify connection is writable again (never leave pooled connection poisoned)
            qo_val = db.execute(sa_text("PRAGMA query_only")).scalar()
            if qo_val:
                db.rollback()
                db.execute(sa_text("PRAGMA query_only = OFF"))

    return columns, rows_dicts


def meeting_sql_agent(
    db: Session, question: str, meeting_id: int | None = None
) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        _check_dangerous_question(question)
        raw_sql, explanation = llm_service.generate_sql_from_question(
            db=db, question=question, meeting_id=meeting_id
        )
        safe_sql = validate_readonly_sql(raw_sql)
    except SqlSafetyError as exc:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        traces = [_make_trace(1, "meeting_sql_agent", str(exc), elapsed_ms, status="blocked")]
        _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="meeting_sql_agent",
            status="blocked",
            input_summary=question,
            output_summary=str(exc),
            tool_traces=traces,
        )
        raise

    columns, rows_dicts = _execute_readonly_sql(db, safe_sql, max_rows=100)

    row_count = len(rows_dicts)
    if row_count == 0:
        summary = f"{explanation}：查询执行成功，当前没有匹配的记录（0 行）。"
    elif row_count == 1 and len(columns) <= 4:
        kv = "，".join(f"{c}={rows_dicts[0].get(c)}" for c in columns)
        summary = f"{explanation}：共返回 1 条结果（{kv}）。"
    else:
        preview = "；".join(
            ", ".join(f"{c}={r.get(c)}" for c in columns[:3]) for r in rows_dicts[:3]
        )
        summary = f"{explanation}：共返回 {row_count} 行数据（示例：{preview}）。"

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    traces = [
        _make_trace(
            1,
            "meeting_sql_agent",
            f"只读 SQL 执行完成，返回 {row_count} 行",
            elapsed_ms,
            detail={"sql": safe_sql, "row_count": row_count},
        )
    ]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="meeting_sql_agent",
        status="completed",
        input_summary=question,
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "question": question,
        "sql": safe_sql,
        "columns": columns,
        "rows": rows_dicts,
        "row_count": row_count,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 3: Correct Terminology
# ---------------------------------------------------------------------------
def _correct_terminology_core(
    db: Session, meeting: Meeting
) -> tuple[list[TranscriptSegment], list[dict[str, Any]], int]:
    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting.id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc())
        .all()
    )
    if not segments:
        return [], [], 0

    # Load all glossary terms (prioritizing meeting's organization, plus global)
    terms_query = db.query(GlossaryTerm)
    if meeting.organization_id is not None:
        org_terms = (
            terms_query.filter(
                (GlossaryTerm.organization_id == meeting.organization_id)
                | (GlossaryTerm.organization_id.is_(None))
            ).all()
        )
        # Also include cross-org glossary terms as secondary fallback so all domain terms work
        other_terms = (
            db.query(GlossaryTerm)
            .filter(
                GlossaryTerm.organization_id.isnot(None),
                GlossaryTerm.organization_id != meeting.organization_id,
            )
            .all()
        )
        terms = org_terms + other_terms
    else:
        terms = terms_query.all()

    # Build (alias, source_term, target_term) replacement pairs sorted longest alias first
    replacements_table: list[tuple[str, str, str]] = []
    for t in terms:
        src = (t.source_term or "").strip()
        tgt = (t.target_term or "").strip()
        if not src:
            continue
        aliases = [a.strip() for a in re.split(r"[,，/|;；]", t.aliases or "") if a.strip()]
        for alias in aliases:
            if alias.lower() == src.lower():
                continue
            replacements_table.append((alias, src, tgt))

    replacements_table.sort(key=lambda x: len(x[0]), reverse=True)

    diffs: list[dict[str, Any]] = []
    updated_segments = 0

    for seg in segments:
        working = (seg.cleaned_text or seg.text or "").strip()
        if not working:
            continue
        original = working

        # Primary: use rag_service.find_glossary_matches for smart boundary & case normalization
        candidate_pairs = list(replacements_table)
        try:
            rag_matches = rag_find_glossary_matches(
                db, working, organization_id=meeting.organization_id
            )
            existing_aliases = {a.lower() for a, _, _ in candidate_pairs}
            for m in rag_matches or []:
                if not m.get("needs_correction", True):
                    continue
                al = str(m.get("matched_text") or m.get("matched_alias") or "").strip()
                st = str(m.get("suggested_replacement") or m.get("source_term") or "").strip()
                tt = str(m.get("target_term") or "").strip()
                if al and st and al != st and al.lower() not in existing_aliases:
                    candidate_pairs.append((al, st, tt))
                    existing_aliases.add(al.lower())
        except Exception as exc:
            logger.debug("find_glossary_matches error ignored: %s", exc)

        candidate_pairs.sort(key=lambda x: len(x[0]), reverse=True)
        seg_changed = False

        for alias, source_term, target_term in candidate_pairs:
            pattern = _compile_alias_pattern(alias)

            if pattern.search(working):
                new_text = pattern.sub(source_term, working)
                if new_text != working:
                    diffs.append(
                        {
                            "segment_id": seg.id,
                            "seq_no": seg.seq_no,
                            "speaker_name": seg.speaker_name,
                            "matched_alias": alias,
                            "source_term": source_term,
                            "target_term": target_term,
                            "term": source_term,
                            "before": alias,
                            "after": source_term,
                            "original": working,
                            "corrected": new_text,
                        }
                    )
                    working = new_text
                    seg_changed = True

        if seg_changed and working != original:
            seg.cleaned_text = working
            seg.translated_text = None
            updated_segments += 1

    # Secondary contextual LLM pass using TERMINOLOGY_CORRECTION_PROMPT when external LLM is configured
    llm_cfg = get_llm_config(db)
    if llm_cfg.is_configured and terms:
        glossary_dicts = [
            {
                "source_term": (t.source_term or "").strip(),
                "target_term": (t.target_term or "").strip(),
                "aliases": (t.aliases or "").strip(),
            }
            for t in terms
            if (t.source_term or "").strip()
        ]
        target_by_source = {g["source_term"].lower(): g["target_term"] for g in glossary_dicts}
        meeting_lang = (meeting.language or "zh").strip()
        work_segs = [
            (seg, (seg.cleaned_text or seg.text or "").strip())
            for seg in segments
            if (seg.cleaned_text or seg.text or "").strip()
        ]

        def _llm_term_check(item: tuple[TranscriptSegment, str]) -> Optional[dict[str, Any]]:
            seg_obj, txt = item
            return llm_service.correct_terminology_with_llm(
                db=None,
                text=txt,
                glossary_terms=glossary_dicts,
                language=seg_obj.language or meeting_lang,
                llm_config=llm_cfg,
            )

        if len(work_segs) > 1:
            with ThreadPoolExecutor(max_workers=4) as pool:
                llm_results = list(pool.map(_llm_term_check, work_segs))
        elif work_segs:
            llm_results = [_llm_term_check(work_segs[0])]
        else:
            llm_results = []

        touched_ids = {d["segment_id"] for d in diffs}
        for (seg, before_txt), llm_res in zip(work_segs, llm_results, strict=True):
            if not llm_res:
                continue
            corrected_txt = str(llm_res.get("corrected_text") or "").strip()
            reps = llm_res.get("replacements") or []
            if not corrected_txt or corrected_txt == before_txt:
                continue
            seg.cleaned_text = corrected_txt
            seg.translated_text = None
            if seg.id not in touched_ids:
                updated_segments += 1
                touched_ids.add(seg.id)
            if reps:
                for rep in reps:
                    term_name = rep.get("term") or rep.get("corrected") or ""
                    diffs.append(
                        {
                            "segment_id": seg.id,
                            "seq_no": seg.seq_no,
                            "speaker_name": seg.speaker_name,
                            "matched_alias": rep.get("original") or "",
                            "source_term": term_name,
                            "target_term": target_by_source.get(term_name.lower(), ""),
                            "term": term_name,
                            "before": rep.get("original") or "",
                            "after": rep.get("corrected") or term_name,
                            "original": before_txt,
                            "corrected": corrected_txt,
                        }
                    )
            else:
                diffs.append(
                    {
                        "segment_id": seg.id,
                        "seq_no": seg.seq_no,
                        "speaker_name": seg.speaker_name,
                        "matched_alias": before_txt[:40],
                        "source_term": "LLM 上下文术语纠偏",
                        "target_term": "",
                        "term": "LLM 上下文术语纠偏",
                        "before": before_txt[:40],
                        "after": corrected_txt[:40],
                        "original": before_txt,
                        "corrected": corrected_txt,
                    }
                )

    return segments, diffs, updated_segments


def correct_terminology(db: Session, meeting_id: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    segments, diffs, updated_segments = _correct_terminology_core(db, meeting)
    if updated_segments:
        _begin_meeting_write(db, meeting)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    if diffs:
        terms_preview = "、".join(dict.fromkeys(d["source_term"] for d in diffs[:5]))
        summary = f"术语纠偏完成：在 {updated_segments} 条转写中共修正 {len(diffs)} 处专业名词（{terms_preview}）"
    else:
        summary = f"已核查 {len(segments)} 条转写，未发现待纠正的术语误识别别名"

    traces = [_make_trace(1, "correct_terminology", summary, elapsed_ms, detail={"corrected_count": len(diffs)})]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="correct_terminology",
        status="completed",
        input_summary=f"会议 #{meeting_id} 术语表纠偏",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "corrections": diffs,
        "diffs": diffs,
        "corrected_count": len(diffs),
        "updated_segments": updated_segments,
        "segments": segments,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 4: Retrieve Knowledge (via rag_service)
# ---------------------------------------------------------------------------
def retrieve_knowledge(
    db: Session,
    meeting_id: int,
    query_text: str | None = None,
    top_k: int = 10,
    log_run: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    if not query_text:
        seg_texts = [
            (s.cleaned_text or s.text or "") for s in sorted(meeting.transcripts, key=lambda x: x.seq_no)[:6]
        ]
        query_text = f"{meeting.title} {' '.join(seg_texts)}"[:500]

    try:
        raw_ctx = rag_get_meeting_context(db, meeting_id, query_text, top_k=top_k) or {}
    except Exception as exc:
        logger.warning("rag_service.get_meeting_rag_context failed (%s); degrading to empty context.", exc)
        raw_ctx = {"query": query_text, "context_text": "", "citations": [], "hits": [], "total": 0}

    # Normalize hits & citations cleanly across potential rag_service dict layouts
    citations: list[dict[str, Any]] = []
    if isinstance(raw_ctx.get("citations"), list) and raw_ctx["citations"]:
        citations = raw_ctx["citations"]
    elif isinstance(raw_ctx.get("hits"), list) and raw_ctx["hits"]:
        citations = raw_ctx["hits"]
    elif isinstance(raw_ctx.get("results"), list) and raw_ctx["results"]:
        citations = raw_ctx["results"]
    else:
        for cat_key in ("project_docs", "historical_minutes", "glossary", "participants", "templates"):
            val = raw_ctx.get(cat_key)
            if isinstance(val, list):
                citations.extend(val)

    context_text = str(raw_ctx.get("context_text") or raw_ctx.get("formatted_context") or "").strip()
    if not context_text and citations:
        context_text = "\n".join(
            f"- [{c.get('source_type', 'knowledge')}] {c.get('title', '')}: {str(c.get('snippet', ''))[:200]}"
            for c in citations[:top_k]
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    summary = f"混合 RAG 检索命中 {len(citations)} 条相关会议知识上下文"
    result = {
        "meeting_id": meeting_id,
        "query": query_text,
        "context_text": context_text,
        "citations": citations[:top_k],
        "total_hits": len(citations),
        "duration_ms": elapsed_ms,
        "summary": summary,
    }
    if log_run:
        traces = [_make_trace(1, "retrieve_knowledge", summary, elapsed_ms)]
        _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="retrieve_knowledge",
            status="completed",
            input_summary=query_text[:300],
            output_summary=summary,
            tool_traces=traces,
        )
    return result


# ---------------------------------------------------------------------------
# Tool 6: Extract Action Items
# ---------------------------------------------------------------------------
def _propose_action_items(db: Session, meeting: Meeting, language: str | None = None) -> list[dict[str, Any]]:
    segments = [
        _segment_to_dict(s)
        for s in sorted(meeting.transcripts, key=lambda x: (x.seq_no, x.start_time))
    ]
    participants = _meeting_participants_as_dicts(meeting)
    # Include org participants for broader assignee name matching
    if meeting.organization_id:
        known_ids = {p["id"] for p in participants}
        for p in db.query(Participant).filter(Participant.organization_id == meeting.organization_id).all():
            if p.id not in known_ids:
                participants.append(
                    {"id": p.id, "name": p.name, "email": p.email, "aliases": p.aliases, "role_title": p.role_title}
                )

    return llm_service.extract_action_items(
        db=db,
        meeting_title=meeting.title,
        segments=segments,
        participants=participants,
        meeting_date=desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()),
        language=language or meeting.language or "zh",
    )


def _action_key(title: str, assignee_id: int | None, owner: str, due_date: str | None) -> tuple:
    # Only disregard spacing and sentence-ending punctuation. Preserve version
    # numbers, quantities and names such as "Project A" versus "Project B".
    normalized = " ".join(title.casefold().split()).rstrip("，,。.！!？?")
    owner_name = (owner or "").strip().casefold()
    if owner_name in _UNKNOWN_SPEAKERS:
        owner_name = ""
    return normalized, assignee_id or owner_name, (due_date or "").strip()


def _store_action_items(
    db: Session,
    meeting: Meeting,
    extracted: list[dict[str, Any]],
    minutes_id: int | None = None,
) -> tuple[list[ActionItem], int, int]:
    existing = db.query(ActionItem).filter(ActionItem.meeting_id == meeting.id).all()
    seen = {_action_key(a.title, a.assignee_id, a.assignee_name, a.due_date) for a in existing}

    created: list[ActionItem] = []
    skipped = 0
    resolved_minutes_id = minutes_id or (meeting.minutes.id if meeting.minutes else None)

    for item in extracted:
        title = str(item.get("title") or "").strip()[:300]
        if not title:
            continue
        owner = str(item.get("assignee_name") or "待分配").strip()[:120]
        due_date = str(item.get("due_date") or "").strip()[:64] or None
        key = _action_key(title, item.get("assignee_id"), owner, due_date)
        if key in seen:
            skipped += 1
            continue
        ai = ActionItem(
            meeting_id=meeting.id,
            minutes_id=resolved_minutes_id,
            title=title,
            description=str(item.get("description") or title),
            assignee_name=owner,
            assignee_id=item.get("assignee_id"),
            due_date=due_date,
            priority=item.get("priority") if item.get("priority") in {"low", "medium", "high", "urgent"} else "medium",
            status="pending_confirm",
            source_timestamp=item.get("source_timestamp"),
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(ai)
        created.append(ai)
        seen.add(key)

    db.flush()
    all_items = (
        db.query(ActionItem)
        .filter(ActionItem.meeting_id == meeting.id)
        .order_by(ActionItem.created_at.desc(), ActionItem.id.desc())
        .all()
    )
    return all_items, len(created), skipped


def extract_action_items(db: Session, meeting_id: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    proposed = _propose_action_items(db, meeting)
    _begin_meeting_write(db, meeting)
    all_items, newly_created, skipped = _store_action_items(db, meeting, proposed)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    summary = f"待办抽取完成：新增 {newly_created} 条待确认待办（去重跳过 {skipped} 条，当前共 {len(all_items)} 条）"
    traces = [_make_trace(1, "extract_action_items", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="extract_action_items",
        status="completed",
        input_summary=f"会议 #{meeting_id} 行动项抽取",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "action_items": all_items,
        "count": len(all_items),
        "newly_created_count": newly_created,
        "skipped_duplicates": skipped,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 5: Full Minutes Generation Agent Pipeline
# ---------------------------------------------------------------------------
def generate_minutes(
    db: Session,
    meeting_id: int,
    template_id: int | None = None,
    language: str | None = None,
    custom_instructions: str | None = None,
    extract_actions: bool = True,
    change_note: str | None = None,
    expected_version: int | None = None,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    try:
        with db.no_autoflush:
            return _generate_minutes(
                db, meeting_id, template_id, language, custom_instructions,
                extract_actions, change_note, expected_version, on_step=on_step,
            )
    except Exception:
        db.rollback()
        raise


def _generate_minutes(
    db: Session,
    meeting_id: int,
    template_id: int | None,
    language: str | None,
    custom_instructions: str | None,
    extract_actions: bool,
    change_note: str | None,
    expected_version: int | None,
    on_step: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    def _emit_step(idx: int, trace: dict[str, Any]) -> None:
        if on_step is not None:
            try:
                on_step(idx, trace)
            except Exception:
                pass

    meeting = _require_meeting(db, meeting_id)
    lang = (language or meeting.language or "zh").strip().lower()
    traces: list[dict[str, Any]] = []

    # Resolve template
    template: Optional[MeetingTemplate] = None
    if template_id is not None:
        template = db.get(MeetingTemplate, template_id)
    if template is None and meeting.template:
        template = meeting.template
    if template is None:
        template = (
            db.query(MeetingTemplate)
            .filter(MeetingTemplate.scene_type == meeting.scene_type)
            .order_by(MeetingTemplate.is_default.desc(), MeetingTemplate.id.asc())
            .first()
        )

    # Step 1: Organize Transcript
    _emit_step(0, _make_trace(1, "organize_transcript", "正在执行转写口语整理与顺滑...", 1, status="running"))
    t1 = time.perf_counter()
    # Full generation must leave speaker boundaries, source text and timecodes intact.
    segments, updated_cnt, _ = _organize_transcript_core(db, meeting, merge_adjacent=False)
    if not any((s.cleaned_text or s.text or "").strip() for s in segments):
        raise ValueError("尚无文字稿，请先识别录音、导入文字稿或添加发言，再生成纪要。")
    tr1 = _make_trace(
        1,
        "organize_transcript",
        f"清理口语填充词并修复标点（{len(segments)} 条，优化 {updated_cnt} 条）",
        int((time.perf_counter() - t1) * 1000),
    )
    traces.append(tr1)
    _emit_step(0, tr1)

    # Step 2: Terminology Correction
    _emit_step(1, _make_trace(2, "correct_terminology", "正在对照术语表执行专业名词纠偏...", 1, status="running"))
    t2 = time.perf_counter()
    segments, term_diffs, term_seg_cnt = _correct_terminology_core(db, meeting)
    tr2 = _make_trace(
        2,
        "correct_terminology",
        f"命中并修正 {len(term_diffs)} 处专业术语别名（涉及 {term_seg_cnt} 条转写）"
        if term_diffs
        else "未发现与术语表匹配的待纠正别名",
        int((time.perf_counter() - t2) * 1000),
        detail={
            "corrected_count": len(term_diffs),
            "changes": [
                {key: diff.get(key) for key in ("seq_no", "before", "after")} for diff in term_diffs[:12]
            ],
        },
    )
    traces.append(tr2)
    _emit_step(1, tr2)

    # Step 3: Hybrid RAG Knowledge Retrieval
    _emit_step(2, _make_trace(3, "retrieve_knowledge", "正在检索五大知识源构建 RAG 上下文...", 1, status="running"))
    t3 = time.perf_counter()
    seg_dicts = [_segment_to_dict(s) for s in segments]
    rag_query = f"{meeting.title} " + " ".join((s["cleaned_text"] or s["text"])[:80] for s in seg_dicts[:6])
    rag_res = retrieve_knowledge(db, meeting_id, query_text=rag_query, top_k=8, log_run=False)
    tr3 = _make_trace(
        3,
        "retrieve_knowledge",
        f"在知识库中找到 {rag_res['total_hits']} 条参考资料",
        int((time.perf_counter() - t3) * 1000),
        # Keep the actual retrieval snapshot with this run. Repeating the search
        # after archiving a document could return different results.
        detail={
            "hits": rag_res["total_hits"],
            "citations": [
                {"source_type": hit.get("source_type"), "title": hit.get("title"),
                 "snippet": str(hit.get("snippet") or "")[:170]}
                for hit in rag_res["citations"][:8]
            ],
        },
    )
    traces.append(tr3)
    _emit_step(2, tr3)

    # Step 4: Generate Structured Minutes (Summary / Sections / Decisions / Risks / Markdown)
    _emit_step(3, _make_trace(4, "generate_minutes", "正在生成执行摘要、章节议题、决议与风险点...", 1, status="running"))
    t4 = time.perf_counter()
    participants_dicts = _meeting_participants_as_dicts(meeting)
    participant_names = [p["name"] for p in participants_dicts]

    template_sections: list[dict[str, Any]] = []
    if template and template.sections_schema:
        try:
            parsed_tpl = json.loads(template.sections_schema)
            if isinstance(parsed_tpl, list):
                template_sections = parsed_tpl
        except Exception:
            pass

    tpl_instructions = "；".join(
        x for x in [template.prompt_instructions if template else "", custom_instructions or ""] if x
    )

    llm_cfg = get_llm_config(db)
    if llm_cfg.is_configured:
        # Parallelize independent LLM extraction subtasks safely using pre-resolved immutable LLMConfig
        with ThreadPoolExecutor(max_workers=3) as pool:
            fut_sections = pool.submit(
                llm_service.generate_sections,
                None,
                meeting.title,
                meeting.scene_type,
                seg_dicts,
                template_sections,
                rag_res["context_text"],
                lang,
                llm_cfg,
            )
            fut_decisions = pool.submit(
                llm_service.extract_decisions,
                None,
                meeting.title,
                seg_dicts,
                rag_res["context_text"],
                lang,
                llm_cfg,
            )
            fut_risks = pool.submit(
                llm_service.extract_risks,
                None,
                meeting.title,
                seg_dicts,
                rag_res["context_text"],
                lang,
                llm_cfg,
            )
            sections = fut_sections.result()
            decisions = fut_decisions.result()
            risks = fut_risks.result()
    else:
        sections = llm_service.generate_sections(
            db=None,
            meeting_title=meeting.title,
            scene_type=meeting.scene_type,
            segments=seg_dicts,
            template_sections=template_sections,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )
        decisions = llm_service.extract_decisions(
            db=None,
            meeting_title=meeting.title,
            segments=seg_dicts,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )
        risks = llm_service.extract_risks(
            db=None,
            meeting_title=meeting.title,
            segments=seg_dicts,
            rag_context=rag_res["context_text"],
            language=lang,
            llm_config=llm_cfg,
        )

    summary = llm_service.generate_summary(
        db=None,
        meeting_title=meeting.title,
        scene_type=meeting.scene_type,
        segments=seg_dicts,
        participants=participant_names,
        template_instructions=tpl_instructions,
        rag_context=rag_res["context_text"],
        decisions=decisions,
        risks=risks,
        language=lang,
        llm_config=llm_cfg,
    )

    minutes_title = f"{meeting.title} - 会议纪要" if not lang.startswith("en") else f"{meeting.title} - Minutes"
    sections_json = json.dumps(sections, ensure_ascii=False)
    decisions_json = json.dumps(decisions, ensure_ascii=False)
    risks_json = json.dumps(risks, ensure_ascii=False)

    # Step 5: finish all inference first. Save transcript cleanup, actions, document,
    # snapshot and run log together, including when this is the first version.
    _emit_step(
        3,
        _make_trace(
            4,
            "generate_minutes",
            f"已生成摘要、{len(sections)} 章节、{len(decisions)} 决议与 {len(risks)} 风险",
            int((time.perf_counter() - t4) * 1000),
        ),
    )
    if extract_actions:
        _emit_step(4, _make_trace(5, "extract_action_items", "正在抽取行动待办事项与责任人...", 1, status="running"))
    t5 = time.perf_counter()
    proposed = _propose_action_items(db, meeting, lang) if extract_actions else []
    _begin_meeting_write(db, meeting, expected_version)
    if template_id is not None and template and template.id == template_id:
        meeting.template_id = template.id
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if doc is None:
        next_version = 1
        doc = MinutesDocument(
            meeting_id=meeting_id,
            title=minutes_title,
            current_version=1,
            summary=summary,
            sections_json=sections_json,
            decisions_json=decisions_json,
            risks_json=risks_json,
            markdown_content="",
            status="draft",
            created_at=utc_now(),
            updated_at=utc_now(),
        )
        db.add(doc)
        db.flush()
    else:
        max_ver = (
            db.query(MinutesVersion.version_number)
            .filter(MinutesVersion.minutes_id == doc.id)
            .order_by(MinutesVersion.version_number.desc())
            .first()
        )
        next_version = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
        doc.title = minutes_title
        doc.status = "draft"
        doc.translated_markdown = None
        doc.current_version = next_version
        doc.summary = summary
        doc.sections_json = sections_json
        doc.decisions_json = decisions_json
        doc.risks_json = risks_json
        doc.updated_at = utc_now()

    action_items_orm: list[ActionItem] = []
    newly_created_actions = 0
    if extract_actions:
        action_items_orm, newly_created_actions, skipped_actions = _store_action_items(
            db, meeting, proposed, minutes_id=doc.id
        )
        act_trace = _make_trace(
            5,
            "extract_action_items",
            f"抽取行动项：新增 {newly_created_actions} 条待确认（去重 {skipped_actions} 条，共 {len(action_items_orm)} 条）",
            int((time.perf_counter() - t5) * 1000),
        )
    else:
        action_items_orm = db.query(ActionItem).filter(ActionItem.meeting_id == meeting_id).all()
        act_trace = None

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in action_items_orm
    ]
    markdown_content = _render_minutes_markdown(
        title=minutes_title,
        summary=summary,
        sections=sections,
        decisions=decisions,
        risks=risks,
        action_items=action_dicts,
        language=lang,
    )
    doc.markdown_content = markdown_content
    doc.updated_at = utc_now()

    # Create immutable MinutesVersion snapshot
    template_note = f"（模板：{template.name}）" if template else ""
    note = change_note or (
        f"AI 纪要 Agent 首次自动生成{template_note}"
        if next_version == 1
        else f"AI 纪要 Agent 重新编排生成 v{next_version}"
    )
    version_snapshot = MinutesVersion(
        minutes_id=doc.id,
        meeting_id=meeting_id,
        version_number=next_version,
        title=doc.title,
        summary=doc.summary,
        sections_json=doc.sections_json,
        decisions_json=doc.decisions_json,
        risks_json=doc.risks_json,
        markdown_content=doc.markdown_content,
        change_note=note,
        created_by="agent",
        created_at=utc_now(),
    )
    db.add(version_snapshot)

    tr4 = _make_trace(
        4,
        "generate_minutes",
        f"生成摘要、{len(sections)} 章节、{len(decisions)} 决议与 {len(risks)} 风险，写入版本 v{next_version}",
        int((time.perf_counter() - t4) * 1000),
        detail={"version": next_version, "llm_configured": llm_cfg.is_configured},
    )
    traces.append(tr4)
    if act_trace:
        traces.append(act_trace)
        _emit_step(4, act_trace)
    else:
        _emit_step(4, _make_trace(5, "extract_action_items", "已跳过待办抽取", 1, status="completed"))

    out_summary = (
        f"全流程纪要 Agent 完成：生成纪要 v{next_version}（{len(sections)} 章节/{len(decisions)} 决议/{len(risks)} 风险），"
        f"修正 {len(term_diffs)} 处术语，新增 {newly_created_actions} 条待办"
    )
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="generate_minutes",
        status="completed",
        input_summary=f"会议 #{meeting_id}（{len(segments)} 条转写，模板：{template.name if template else '默认'}）",
        output_summary=out_summary,
        tool_traces=traces,
    )
    invalidate_rag_cache()

    return {
        "minutes": doc,
        "action_items": action_items_orm,
        "tool_traces": traces,
        "run_log": run_log,
        "rag_citations": rag_res["citations"],
        "terminology_diffs": term_diffs,
    }


# ---------------------------------------------------------------------------
# Tool 7: Translate & Polish (Transcripts + Minutes)
# ---------------------------------------------------------------------------
def translate_and_polish(
    db: Session,
    meeting_id: int,
    target_language: str | None = None,
    source_language: str | None = None,
    include_minutes: bool = True,
    include_transcripts: bool = True,
    polish: bool = True,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)
    src_lang = (source_language or meeting.language or "zh").strip()
    tgt_lang = (target_language or meeting.target_language or ("en" if src_lang.startswith("zh") else "zh")).strip()

    if src_lang.lower() == tgt_lang.lower():
        raise ValueError("请选择不同的源语言和目标语言。")

    glossary_rows = db.query(GlossaryTerm).all()
    glossary_dicts = [
        {
            "source_term": g.source_term,
            "target_term": g.target_term,
            "aliases": g.aliases,
        }
        for g in glossary_rows
    ]

    segments = (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.meeting_id == meeting_id)
        .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.start_time.asc())
        .all()
    )

    llm_cfg = get_llm_config(db)
    def _translate_one(text: str) -> str:
        return llm_service.translate_text(
            db=None, content=text, source_language=src_lang, target_language=tgt_lang,
            glossary_terms=glossary_dicts, polish=polish, llm_config=llm_cfg,
        )

    work = [(seg, (seg.cleaned_text or seg.text or "").strip()) for seg in segments] if include_transcripts else []
    work = [(seg, value) for seg, value in work if value]
    texts = list(dict.fromkeys(value for _, value in work))
    if llm_cfg.is_configured and len(texts) > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = dict(zip(texts, pool.map(_translate_one, texts), strict=True))
    else:
        outputs = {value: _translate_one(value) for value in texts}

    doc = meeting.minutes
    translated_markdown = None
    if include_minutes and doc and doc.markdown_content:
        translated_markdown = _translate_one(doc.markdown_content)

    def is_reference(value: str) -> bool:
        return any(tag in value for tag in ("[词表参考]", "[未配置此语种翻译", "[请核对原文]", "[Check original]"))

    # An unavailable model must never replace previously reviewed translations
    # with a glossary-only result, even after a partial cloud failure.
    if any(seg.translated_text and is_reference(outputs[value]) for seg, value in work) or (
        doc and doc.translated_markdown and translated_markdown and is_reference(translated_markdown)
    ):
        raise ValueError("部分译文未能完整生成，已保留原有译文。请检查语言和模型配置。")
    if any("[未配置此语种翻译" in result for result in [*outputs.values(), translated_markdown or ""]):
        raise ValueError("本地翻译支持中英互译，其他语种请先配置支持该语种的模型。")

    for seg, value in work:
        seg.translated_text = outputs[value]
    translated_count = len(work)
    if translated_markdown and doc:
        doc.translated_markdown = translated_markdown
        doc.updated_at = utc_now()
    if translated_count or translated_markdown:
        meeting.target_language = tgt_lang
    _begin_meeting_write(db, meeting)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    needs_review = any(is_reference(result) for result in [*outputs.values(), translated_markdown or ""])
    summary = (
        f"已处理 {translated_count} 条转写片段（{src_lang} → {tgt_lang}）"
        + ("和纪要正文" if translated_markdown else "")
        + ("。部分内容仅供词表参考或保留原文，请核对。" if needs_review else "")
    )
    traces = [_make_trace(1, "translate_and_polish", summary, elapsed_ms)]
    run_log = _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="translate_and_polish",
        status="completed",
        input_summary=f"会议 #{meeting_id} 翻译（{src_lang} -> {tgt_lang}）",
        output_summary=summary,
        tool_traces=traces,
    )
    return {
        "meeting_id": meeting_id,
        "source_language": src_lang,
        "target_language": tgt_lang,
        "segments": segments,
        "translated_count": translated_count,
        "translated_markdown": translated_markdown,
        "summary": summary,
        "tool_traces": traces,
        "run_log": run_log,
    }


# ---------------------------------------------------------------------------
# Tool 8: Streaming Voice Meeting Q&A (SSE AsyncGenerator)
# ---------------------------------------------------------------------------
def _should_trigger_sql(question: str) -> bool:
    ql = question.lower()
    if any(k in ql for k in ("待办", "代办", "任务", "行动项")) and any(
        k in ql for k in ("未完成", "有哪些", "查询", "列一下", "哪些人")
    ):
        return True
    sql_cues = (
        "统计",
        "数量",
        "多少",
        "几个",
        "几场",
        "分布",
        "占比",
        "排行",
        "列出",
        "列表",
        "清单",
        "所有会议",
        "全部会议",
        "会议室",
        "组织",
        "优先级",
        "各状态",
        "未确认",
        "待确认",
        "逾期",
        "平均",
        "总计",
        "一共",
        "sql",
        "count",
        "how many",
        "statistics",
        "group by",
        "overdue",
    )
    return any(cue in ql for cue in sql_cues)


def _search_meeting_transcripts(
    segments: list[TranscriptSegment | dict[str, Any]], question: str, top_k: int = 5
) -> list[dict[str, Any]]:
    q_tokens = set(re.findall(r"[A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2}|[\u4e00-\u9fff]", (question or "").lower()))
    ql = question.casefold()
    checks = [check for keywords, check in (
        (("待办", "代办", "任务", "行动项", "负责", "截止", "action item"), _is_action),
        (("决议", "决定", "拍板", "decision"), _is_decision),
        (("风险", "阻塞", "risk", "blocker"), _is_risk),
    ) if any(k in ql for k in keywords)]
    overview = any(k in ql for k in ("概述", "摘要", "总结", "summary"))
    scored: list[tuple[float, int, str, float, str]] = []
    for seg in segments:
        if isinstance(seg, dict):
            sp = str(seg.get("speaker_name") or "发言人")
            seq_no = int(seg.get("seq_no") or 0)
            start_t = float(seg.get("start_time") or 0.0)
            cleaned = str(seg.get("cleaned_text") or "")
            raw = str(seg.get("text") or "")
        else:
            sp = seg.speaker_name
            seq_no = seg.seq_no
            start_t = seg.start_time
            cleaned = seg.cleaned_text or ""
            raw = seg.text or ""
        blob = f"{sp} {cleaned} {raw}".lower()
        overlap = sum(1 for tk in q_tokens if tk in blob)
        score = overlap / max(1, min(len(q_tokens), 12)) if q_tokens else 0.2
        if checks:
            if any(check(cleaned or raw) for check in checks):
                score += 0.7
            elif overlap < 2:
                continue
        scored.append((score, seq_no, sp, start_t, (cleaned or raw).strip()))

    scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)
    results: list[dict[str, Any]] = []
    for sc, seq_no, sp, start_t, snippet in scored[:top_k]:
        if sc > 0 or (overview and not checks and len(results) < 2):
            results.append(
                {
                    "source_type": "transcript",
                    "title": f"{sp} 的发言 (#{seq_no})",
                    "speaker": sp,
                    "timestamp": format_timestamp(start_t),
                    "start_time": start_t,
                    "snippet": snippet,
                    "score": round(min(1.0, max(0.25, sc)), 3),
                }
            )
    return results


def _minutes_highlights(db: Session, doc: MinutesDocument) -> tuple[str, list, list]:
    """Read revised text once, without embedding a second copy of the task table in the email."""
    if not prefers_saved_markdown(db, doc):
        return doc.summary, _parse_json_list_safe(doc.decisions_json), _parse_json_list_safe(doc.risks_json)
    body = doc.markdown_content or ""
    tokens = MarkdownIt("js-default").parse(body)
    lines = body.splitlines()
    sections = {}
    current = None
    for i, token in enumerate(tokens):
        if token.type != "heading_open" or token.level or token.tag not in ("h1", "h2") or not token.map:
            continue
        if current:
            sections[current[0]] = lines[current[1]:token.map[0]]
        current = (tokens[i + 1].content.strip().casefold(), token.map[1])
    if current:
        sections[current[0]] = lines[current[1]:]

    def bullets(names):
        rows = next((sections[name] for name in names if name in sections), [])
        return [re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", row) for row in rows if row.strip()]

    decisions = bullets(("关键决议事项", "关键决议", "核心决议", "decisions", "key decisions"))
    risks = bullets(("风险点与阻塞项", "风险与阻塞", "风险与待跟进问题", "risks and blockers", "risks"))
    summary = doc.summary if summary_span(body) else ""
    if not (summary or decisions or risks):
        summary = body.strip() or doc.summary
    return summary, decisions, risks


def _load_qa_meeting_snapshot(db: Session, meeting_id: int) -> dict[str, Any]:
    """Load meeting data & runtime LLM config synchronously in a worker thread for non-blocking SSE QA."""
    meeting = _require_meeting(db, meeting_id)
    segments = [
        _segment_to_dict(s)
        for s in sorted(meeting.transcripts, key=lambda x: (x.seq_no, x.start_time))
    ]
    minutes_data: Optional[dict[str, Any]] = None
    minutes_context_text = ""
    if meeting.minutes:
        doc = meeting.minutes
        summary, decs, rsks = _minutes_highlights(db, doc)
        minutes_data = {"title": doc.title, "summary": summary, "decisions": decs, "risks": rsks}
        minutes_context_text = (doc.markdown_content or doc.summary or "")[:2200]

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in meeting.action_items
    ]
    return {
        "title": meeting.title,
        "segments": segments,
        "minutes_data": minutes_data,
        "minutes_context_text": minutes_context_text,
        "action_dicts": action_dicts,
        "llm_config": get_llm_config(db),
    }


async def stream_voice_qa(
    db: Session,
    meeting_id: int,
    question: str,
    history: list[dict[str, str]] | None = None,
    include_sql: bool = True,
    include_rag: bool = True,
) -> AsyncGenerator[dict[str, Any], None]:
    """AsyncGenerator yielding structured SSE event dicts without blocking the asyncio event loop."""
    snapshot = await anyio.to_thread.run_sync(_load_qa_meeting_snapshot, db, meeting_id)
    meeting_title: str = snapshot["title"]
    traces: list[dict[str, Any]] = []
    step_no = 1

    # 1. Autonomous LLM Function-Calling Planning (when configured) or Deterministic Intent Routing
    transcript_hits: list[dict[str, Any]] = []
    rag_hits: list[dict[str, Any]] = []
    rag_context_text = ""
    sql_result_payload: Optional[dict[str, Any]] = None
    sql_context_text = ""

    qa_tool_names = {"search_meeting_transcripts"}
    if include_rag:
        qa_tool_names.add("retrieve_knowledge")
    if include_sql:
        qa_tool_names.add("meeting_sql_agent")
    qa_tools = [t for t in AGENT_TOOL_SCHEMAS if t["function"]["name"] in qa_tool_names]

    used_llm_tool_calling = False
    if snapshot["llm_config"].is_configured and qa_tools:
        t_plan = time.perf_counter()
        plan_messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"你是 MeetingMind 智能会议问答 Agent（当前会议：{meeting_title}，ID={meeting_id}）。"
                    "请根据用户问题自主决定调用哪些只读工具收集证据："
                    "询问会议发言细节调用 search_meeting_transcripts；"
                    "涉及术语、项目背景、历史纪要或参会人背景调用 retrieve_knowledge；"
                    "涉及跨会议统计、数量分布、排行榜、待办筛选清单或会议室/组织查询调用 meeting_sql_agent。"
                ),
            }
        ]
        for turn in (history or [])[-4:]:
            role = turn.get("role")
            content = str(turn.get("content") or "").strip()
            if role in {"user", "assistant"} and content:
                plan_messages.append({"role": role, "content": content[:500]})
        plan_messages.append({"role": "user", "content": question})

        executed_keys: set[tuple[str, str]] = set()
        for round_idx in range(2):
            plan = await anyio.to_thread.run_sync(
                lambda msgs=list(plan_messages): llm_service.chat_with_tools(
                    messages=msgs,
                    tools=qa_tools,
                    db=None,
                    llm_config=snapshot["llm_config"],
                )
            )
            if plan is None:
                break
            used_llm_tool_calling = True
            tool_calls = plan.get("tool_calls") or []
            if round_idx == 0:
                planned_names = [tc["name"] for tc in tool_calls]
                route_desc = (
                    f"[LLM Function-Calling] 自主调度工具：{' + '.join(planned_names)}"
                    if planned_names
                    else "[LLM Function-Calling] 直接基于当前上下文作答"
                )
                tr_route = _make_trace(
                    step_no,
                    "intent_router",
                    route_desc,
                    int((time.perf_counter() - t_plan) * 1000),
                    detail={"mode": "function_calling", "tools": planned_names},
                )
                traces.append(tr_route)
                step_no += 1
                yield {"event": "trace", "data": tr_route}

            if not tool_calls:
                break

            plan_messages.append(plan["raw_message"])
            any_new_exec = False
            for tc in tool_calls:
                fn_name = tc["name"]
                fn_args = tc.get("arguments") or {}
                call_key = (fn_name, json.dumps(fn_args, ensure_ascii=False, sort_keys=True))
                if call_key in executed_keys:
                    plan_messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": "该查询已在上一轮执行。"}
                    )
                    continue
                executed_keys.add(call_key)
                any_new_exec = True

                if fn_name == "search_meeting_transcripts":
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("query") or question)
                    k_arg = max(1, min(10, int(fn_args.get("top_k") or 5)))
                    hits = await anyio.to_thread.run_sync(
                        _search_meeting_transcripts, snapshot["segments"], q_arg, k_arg
                    )
                    transcript_hits = hits
                    tr_t = _make_trace(
                        step_no,
                        "transcript_search",
                        f"[Tool-Call] 检索转写命中 {len(hits)} 条带时间戳片段（query={q_arg[:30]}）",
                        int((time.perf_counter() - t_tool) * 1000),
                    )
                    traces.append(tr_t)
                    step_no += 1
                    yield {"event": "trace", "data": tr_t}
                    tool_out = "\n".join(f"[{h['timestamp']}] {h['speaker']}: {h['snippet']}" for h in hits) or "无匹配转写"
                    plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": tool_out[:1800]})

                elif fn_name == "retrieve_knowledge" and include_rag:
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("query") or question)
                    k_arg = max(1, min(12, int(fn_args.get("top_k") or 6)))
                    rag_res = await anyio.to_thread.run_sync(
                        lambda qv=q_arg, kv=k_arg: retrieve_knowledge(
                            db, meeting_id, query_text=qv, top_k=kv, log_run=False
                        )
                    )
                    rag_hits = rag_res["citations"]
                    rag_context_text = rag_res["context_text"]
                    tr_r = _make_trace(
                        step_no,
                        "retrieve_knowledge",
                        f"[Tool-Call] 检索知识库命中 {len(rag_hits)} 条资料（query={q_arg[:30]}）",
                        int((time.perf_counter() - t_tool) * 1000),
                    )
                    traces.append(tr_r)
                    step_no += 1
                    yield {"event": "trace", "data": tr_r}
                    plan_messages.append(
                        {"role": "tool", "tool_call_id": tc["id"], "content": (rag_context_text or "无匹配资料")[:1800]}
                    )

                elif fn_name == "meeting_sql_agent" and include_sql:
                    t_tool = time.perf_counter()
                    q_arg = str(fn_args.get("question") or question)
                    try:
                        sql_res = await anyio.to_thread.run_sync(
                            lambda qv=q_arg: meeting_sql_agent(db, question=qv, meeting_id=meeting_id)
                        )
                        sql_result_payload = {
                            "sql": sql_res["sql"],
                            "columns": sql_res["columns"],
                            "rows": sql_res["rows"],
                            "row_count": sql_res["row_count"],
                            "summary": sql_res["summary"],
                        }
                        sql_context_text = (
                            f"SQL: {sql_res['sql']}\nSummary: {sql_res['summary']}\n"
                            f"Rows: {json.dumps(sql_res['rows'][:10], ensure_ascii=False)}"
                        )
                        tr_s = _make_trace(
                            step_no,
                            "meeting_sql_agent",
                            f"[Tool-Call] 执行只读 SELECT 返回 {sql_res['row_count']} 行",
                            int((time.perf_counter() - t_tool) * 1000),
                        )
                        traces.append(tr_s)
                        step_no += 1
                        yield {"event": "trace", "data": tr_s}
                        yield {"event": "sql_result", "data": sql_result_payload}
                        plan_messages.append(
                            {"role": "tool", "tool_call_id": tc["id"], "content": sql_context_text[:1800]}
                        )
                    except SqlSafetyError as sec_err:
                        tr_s = _make_trace(
                            step_no,
                            "meeting_sql_agent",
                            str(sec_err),
                            int((time.perf_counter() - t_tool) * 1000),
                            status="blocked",
                        )
                        traces.append(tr_s)
                        step_no += 1
                        yield {"event": "trace", "data": tr_s}
                        sql_context_text = str(sec_err)
                        plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": str(sec_err)})
                    except Exception as exc:
                        logger.warning("SQL Tool-Call inside QA failed: %s", exc)
                        plan_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": f"SQL 查询失败：{exc}"})
            if not any_new_exec:
                break

    if not used_llm_tool_calling:
        t0 = time.perf_counter()
        use_sql = include_sql and _should_trigger_sql(question)
        route_desc = (
            "触发：转写检索"
            + (" + 混合 RAG 知识检索" if include_rag else "")
            + (" + 只读 SQL Agent" if use_sql else "")
        )
        tr_route = _make_trace(step_no, "intent_router", route_desc, int((time.perf_counter() - t0) * 1000))
        traces.append(tr_route)
        step_no += 1
        yield {"event": "trace", "data": tr_route}

        # 2. Meeting Transcript Search
        t1 = time.perf_counter()
        transcript_hits = await anyio.to_thread.run_sync(
            _search_meeting_transcripts, snapshot["segments"], question, 5
        )
        tr_trans = _make_trace(
            step_no,
            "transcript_search",
            f"匹配到 {len(transcript_hits)} 条带时间戳发言片段",
            int((time.perf_counter() - t1) * 1000),
        )
        traces.append(tr_trans)
        step_no += 1
        yield {"event": "trace", "data": tr_trans}

        # 3. Hybrid RAG Knowledge Retrieval (offloaded off event loop)
        if include_rag:
            t2 = time.perf_counter()
            rag_res = await anyio.to_thread.run_sync(
                lambda: retrieve_knowledge(db, meeting_id, query_text=question, top_k=6, log_run=False)
            )
            rag_hits = rag_res["citations"]
            rag_context_text = rag_res["context_text"]
            tr_rag = _make_trace(
                step_no,
                "retrieve_knowledge",
                f"检索知识库命中 {len(rag_hits)} 条参考资料",
                int((time.perf_counter() - t2) * 1000),
            )
            traces.append(tr_rag)
            step_no += 1
            yield {"event": "trace", "data": tr_rag}

        # 4. Optional Read-Only SQL Agent (offloaded off event loop)
        if use_sql:
            t3 = time.perf_counter()
            try:
                sql_res = await anyio.to_thread.run_sync(
                    lambda: meeting_sql_agent(db, question=question, meeting_id=meeting_id)
                )
                sql_result_payload = {
                    "sql": sql_res["sql"],
                    "columns": sql_res["columns"],
                    "rows": sql_res["rows"],
                    "row_count": sql_res["row_count"],
                    "summary": sql_res["summary"],
                }
                sql_context_text = f"SQL: {sql_res['sql']}\nSummary: {sql_res['summary']}\nRows: {json.dumps(sql_res['rows'][:10], ensure_ascii=False)}"
                tr_sql = _make_trace(
                    step_no,
                    "meeting_sql_agent",
                    f"执行只读 SELECT 返回 {sql_res['row_count']} 行",
                    int((time.perf_counter() - t3) * 1000),
                )
                traces.append(tr_sql)
                step_no += 1
                yield {"event": "trace", "data": tr_sql}
                yield {"event": "sql_result", "data": sql_result_payload}
            except SqlSafetyError as sec_err:
                tr_sql = _make_trace(
                    step_no,
                    "meeting_sql_agent",
                    str(sec_err),
                    int((time.perf_counter() - t3) * 1000),
                    status="blocked",
                )
                traces.append(tr_sql)
                step_no += 1
                yield {"event": "trace", "data": tr_sql}
                sql_context_text = str(sec_err)
            except Exception as exc:
                logger.warning("SQL Agent inside QA failed: %s", exc)

    # 5. Emit Combined Citations
    combined_citations: list[dict[str, Any]] = list(transcript_hits[:4])
    for r in rag_hits[:4]:
        combined_citations.append(
            {
                "source_type": r.get("source_type", "project_doc"),
                "title": r.get("title", "参考资料"),
                "snippet": str(r.get("snippet") or "")[:220],
                "score": r.get("score"),
            }
        )
    if combined_citations:
        yield {"event": "citations", "data": {"citations": combined_citations}}

    # 6. Prepare Context & Stream Tokens
    transcript_context_text = "\n".join(
        f"[{h['timestamp']}] {h['speaker']}: {h['snippet']}" for h in transcript_hits
    )
    messages = llm_service.build_qa_messages(
        meeting_title=meeting_title,
        question=question,
        transcript_context=transcript_context_text,
        minutes_context=snapshot["minutes_context_text"],
        rag_context=rag_context_text,
        sql_context=sql_context_text,
        history=history,
    )
    fallback_answer = await anyio.to_thread.run_sync(
        lambda: llm_service.compose_offline_qa_answer(
            meeting_title=meeting_title,
            question=question,
            transcript_hits=transcript_hits,
            minutes_data=snapshot["minutes_data"],
            rag_hits=rag_hits,
            sql_result=sql_result_payload,
            action_items=snapshot["action_dicts"],
        )
    )

    t4 = time.perf_counter()
    answer_chunks: list[str] = []
    async for chunk in llm_service.stream_chat(
        messages=messages,
        db=None,
        fallback_text=fallback_answer,
        chunk_size=18,
        delay_sec=0.004,
        llm_config=snapshot["llm_config"],
    ):
        answer_chunks.append(chunk)
        yield {"event": "token", "data": {"token": chunk}}

    full_answer = "".join(answer_chunks)
    traces.append(
        _make_trace(
            step_no,
            "stream_voice_qa",
            f"流式生成回答完成（共 {len(full_answer)} 字）",
            int((time.perf_counter() - t4) * 1000),
        )
    )
    run_log = await anyio.to_thread.run_sync(
        lambda: _record_agent_run(
            db,
            meeting_id=meeting_id,
            task_type="stream_voice_qa",
            status="completed",
            input_summary=question,
            output_summary=full_answer[:300],
            tool_traces=traces,
        )
    )
    yield {
        "event": "done",
        "data": {
            "status": "completed",
            "answer_length": len(full_answer),
            "run_id": run_log.id,
        },
    }


# ---------------------------------------------------------------------------
# Tool 9: Generate Follow-Up Email Draft
# ---------------------------------------------------------------------------
def generate_email_draft(
    db: Session,
    meeting_id: int,
    language: str = "zh",
    recipients: str | None = None,
    custom_note: str | None = None,
) -> EmailDraft:
    t0 = time.perf_counter()
    meeting = _require_meeting(db, meeting_id)

    # Collect participant emails if not overridden
    resolved_recipients = (recipients or "").strip()
    if not resolved_recipients:
        emails = [
            p["email"].strip()
            for p in _meeting_participants_as_dicts(meeting)
            if p.get("email") and p["email"].strip()
        ]
        resolved_recipients = ", ".join(dict.fromkeys(emails))

    summary = ""
    decisions: list[Any] = []
    risks: list[Any] = []
    if meeting.minutes:
        summary, decisions, risks = _minutes_highlights(db, meeting.minutes)
    elif meeting.transcripts:
        seg_dicts = [_segment_to_dict(s) for s in meeting.transcripts]
        summary = llm_service.generate_summary(
            db=db,
            meeting_title=meeting.title,
            scene_type=meeting.scene_type,
            segments=seg_dicts,
            participants=[p["name"] for p in _meeting_participants_as_dicts(meeting)],
            language="en" if language == "en" else "zh",
        )
        decisions = llm_service.extract_decisions(db=db, meeting_title=meeting.title, segments=seg_dicts)
        risks = llm_service.extract_risks(db=db, meeting_title=meeting.title, segments=seg_dicts)

    action_dicts = [
        {
            "title": a.title,
            "assignee_name": a.assignee_name,
            "due_date": a.due_date,
            "priority": a.priority,
            "status": a.status,
        }
        for a in meeting.action_items
    ]
    meeting_date = desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()).strftime("%Y-%m-%d")

    subject, body_markdown = llm_service.generate_email_draft(
        db=db,
        meeting_title=meeting.title,
        meeting_date=meeting_date,
        recipients=resolved_recipients,
        summary=summary,
        decisions=decisions,
        action_items=action_dicts,
        risks=risks,
        language=language,
        custom_note=custom_note,
    )

    draft = EmailDraft(
        meeting_id=meeting_id,
        subject=subject[:300],
        recipients=resolved_recipients,
        body_markdown=body_markdown,
        language=language,
        status="draft",
        created_at=utc_now(),
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    traces = [
        _make_trace(
            1,
            "generate_email_draft",
            f"已生成 {language} 跟进邮件草稿《{draft.subject[:40]}》",
            elapsed_ms,
        )
    ]
    _record_agent_run(
        db,
        meeting_id=meeting_id,
        task_type="generate_email_draft",
        status="completed",
        input_summary=f"会议 #{meeting_id} 邮件草稿（语言：{language}）",
        output_summary=draft.subject,
        tool_traces=traces,
    )
    return draft


# ---------------------------------------------------------------------------
# Minutes Versioning: Update, List, Diff, Rollback
# ---------------------------------------------------------------------------
def update_minutes_with_version(
    db: Session,
    meeting_id: int,
    *,
    title: str | None = None,
    summary: str | None = None,
    sections_json: str | None = None,
    decisions_json: str | None = None,
    risks_json: str | None = None,
    markdown_content: str | None = None,
    translated_markdown: str | None = None,
    status: str | None = None,
    change_note: str = "人工编辑更新",
    created_by: str = "user",
    expected_version: int | None = None,
    draft_base_version: int | None = None,
) -> MinutesDocument:
    meeting = _require_meeting(db, meeting_id)
    _begin_meeting_write(db, meeting, expected_version)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    now = utc_now()

    if doc is None:
        doc = MinutesDocument(
            meeting_id=meeting_id,
            title=title or f"{meeting.title} - 会议纪要",
            current_version=1,
            summary=summary or "",
            sections_json=sections_json or "[]",
            decisions_json=decisions_json or "[]",
            risks_json=risks_json or "[]",
            markdown_content=markdown_content or "",
            translated_markdown=translated_markdown,
            status=status or "draft",
            created_at=now,
            updated_at=now,
        )
        db.add(doc)
        db.flush()
        new_ver = 1
    else:
        max_ver = (
            db.query(MinutesVersion.version_number)
            .filter(MinutesVersion.minutes_id == doc.id)
            .order_by(MinutesVersion.version_number.desc())
            .first()
        )
        new_ver = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
        draft_base = None
        if draft_base_version is not None and draft_base_version != doc.current_version:
            if expected_version is None or None in (title, summary, markdown_content):
                raise ValueError("另存旧草稿需要提供当前版本、标题、摘要及完整正文。")
            draft_base = db.query(MinutesVersion).filter_by(
                minutes_id=doc.id, version_number=draft_base_version,
            ).first()
            if not draft_base:
                raise ValueError("找不到草稿所依据的历史版本，请核对纪要后再保存。")
        apply_text_revision(
            doc, title=title, summary=summary, markdown_content=markdown_content,
            translated_markdown=translated_markdown, draft_base=draft_base,
        )
        if sections_json is not None:
            doc.sections_json = sections_json
        if decisions_json is not None:
            doc.decisions_json = decisions_json
        if risks_json is not None:
            doc.risks_json = risks_json
        if status is not None:
            doc.status = status
        doc.current_version = new_ver
        doc.updated_at = now

    db.add(
        MinutesVersion(
            minutes_id=doc.id,
            meeting_id=meeting_id,
            version_number=new_ver,
            title=doc.title,
            summary=doc.summary,
            sections_json=doc.sections_json,
            decisions_json=doc.decisions_json,
            risks_json=doc.risks_json,
            markdown_content=doc.markdown_content,
            change_note=change_note or "人工编辑更新",
            created_by=created_by or "user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(doc)
    invalidate_rag_cache()
    return doc


def list_minutes_versions(db: Session, meeting_id: int) -> list[MinutesVersion]:
    _require_meeting(db, meeting_id)
    return (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id)
        .order_by(MinutesVersion.version_number.desc())
        .all()
    )


def diff_minutes_versions(db: Session, meeting_id: int, v1: int, v2: int) -> dict[str, Any]:
    _require_meeting(db, meeting_id)
    ver1 = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == v1)
        .first()
    )
    ver2 = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == v2)
        .first()
    )
    if not ver1:
        raise LookupError(f"未找到会议 #{meeting_id} 的纪要版本 v{v1}")
    if not ver2:
        raise LookupError(f"未找到会议 #{meeting_id} 的纪要版本 v{v2}")

    lines1 = (ver1.markdown_content or "").splitlines()
    lines2 = (ver2.markdown_content or "").splitlines()
    diff_lines = list(
        difflib.unified_diff(
            lines1,
            lines2,
            fromfile=f"v{v1} ({ver1.created_by})",
            tofile=f"v{v2} ({ver2.created_by})",
            lineterm="",
        )
    )
    unified = "\n".join(diff_lines)
    added_lines = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed_lines = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))

    field_diffs: dict[str, Any] = {}
    for field_name in ("title", "summary", "sections_json", "decisions_json", "risks_json"):
        before = getattr(ver1, field_name)
        after = getattr(ver2, field_name)
        if before != after:
            if field_name.endswith("_json"):
                try:
                    before_val = json.loads(before or "[]")
                except Exception:
                    before_val = before
                try:
                    after_val = json.loads(after or "[]")
                except Exception:
                    after_val = after
                key = field_name.replace("_json", "")
            else:
                before_val, after_val = before, after
                key = field_name
            field_diffs[key] = {"before": before_val, "after": after_val}

    return {
        "meeting_id": meeting_id,
        "v1": v1,
        "v2": v2,
        "unified_diff": unified,
        "field_diffs": field_diffs,
        "title_changed": ver1.title != ver2.title,
        "summary_changed": ver1.summary != ver2.summary,
        "added_lines": added_lines,
        "removed_lines": removed_lines,
    }


def rollback_minutes_version(
    db: Session,
    meeting_id: int,
    version_number: int,
    change_note: str | None = None,
    created_by: str = "user",
    expected_version: int | None = None,
) -> MinutesDocument:
    meeting = _require_meeting(db, meeting_id)
    _begin_meeting_write(db, meeting, expected_version)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档")

    target = (
        db.query(MinutesVersion)
        .filter(MinutesVersion.meeting_id == meeting_id, MinutesVersion.version_number == version_number)
        .first()
    )
    if not target:
        raise LookupError(f"未找到会议 #{meeting_id} 的历史版本 v{version_number}")

    max_ver = (
        db.query(MinutesVersion.version_number)
        .filter(MinutesVersion.minutes_id == doc.id)
        .order_by(MinutesVersion.version_number.desc())
        .first()
    )
    new_ver = max(doc.current_version, max_ver[0] if max_ver else 0) + 1
    now = utc_now()

    doc.title = target.title
    doc.summary = target.summary
    doc.sections_json = target.sections_json
    doc.decisions_json = target.decisions_json
    doc.risks_json = target.risks_json
    doc.markdown_content = target.markdown_content
    doc.translated_markdown = None
    doc.status = "draft"
    doc.current_version = new_ver
    doc.updated_at = now

    db.add(
        MinutesVersion(
            minutes_id=doc.id,
            meeting_id=meeting_id,
            version_number=new_ver,
            title=doc.title,
            summary=doc.summary,
            sections_json=doc.sections_json,
            decisions_json=doc.decisions_json,
            risks_json=doc.risks_json,
            markdown_content=doc.markdown_content,
            change_note=change_note or f"回滚至历史版本 v{version_number}",
            created_by=created_by or "user",
            created_at=now,
        )
    )
    db.commit()
    db.refresh(doc)
    invalidate_rag_cache()
    return doc


# ---------------------------------------------------------------------------
# Curated SQL Examples, Connectivity Check, Quick Translate & Report Export
# ---------------------------------------------------------------------------
SQL_EXAMPLES: list[dict[str, str]] = [
    {
        "id": "meetings_by_scene",
        "category": "会议总览",
        "title": "各场景会议分布与平均时长",
        "question": "按场景统计各类型会议数量及平均时长",
        "description": "汇总企业会议、高校课堂与客户访谈场次及音频平均时长",
    },
    {
        "id": "actions_by_priority",
        "category": "待办分析",
        "title": "按优先级统计待办数量",
        "question": "统计各优先级待办事项数量",
        "description": "快速查看紧急/高/中/低优先级行动项分布",
    },
    {
        "id": "actions_by_assignee",
        "category": "待办分析",
        "title": "待办负责人工作量排行",
        "question": "统计各位负责人的待办总数与已完成数排行",
        "description": "评估每位成员的待办负载与闭环完成情况",
    },
    {
        "id": "high_priority_open_actions",
        "category": "风险督办",
        "title": "紧急与高优未完成待办明细",
        "question": "列出所有紧急和高优先级的未完成待办事项",
        "description": "定位当前最需优先推动的关键行动项与截止时间",
    },
    {
        "id": "room_utilization",
        "category": "资源管理",
        "title": "各会议室预约与使用频次",
        "question": "统计各会议室的容量、当前状态与使用频次",
        "description": "查看所有会议室的空闲/占用状态与关联会议数",
    },
    {
        "id": "org_activity",
        "category": "组织洞察",
        "title": "各组织会议与参会人分布",
        "question": "统计各组织的会议场次、参会人数与会议室数量",
        "description": "对比各部门/组织的协同活跃度与资源配置",
    },
    {
        "id": "glossary_categories",
        "category": "知识库",
        "title": "术语表各领域分类统计",
        "question": "统计专业术语表各分类词条数量",
        "description": "查看 AI、云原生、金融合规、医学影像等术语沉淀规模",
    },
    {
        "id": "agent_runs_stats",
        "category": "AI 效能",
        "title": "近期 Agent 工具调用统计",
        "question": "统计近期 Agent 各工具任务的运行次数",
        "description": "追踪转写整理、术语纠偏、纪要生成、问答等 Agent 活跃度",
    },
]


def get_sql_examples() -> list[dict[str, str]]:
    """Return curated natural-language SQL analytics examples for quick-ask chips."""
    return [dict(item) for item in SQL_EXAMPLES]


def test_llm_connection(
    db: Session,
    llm_base_url: str | None = None,
    llm_api_key: str | None = None,
    llm_model: str | None = None,
    target: str = "llm",
    embedding_base_url: str | None = None,
    embedding_api_key: str | None = None,
    embedding_model: str | None = None,
    asr_mode: str | None = None,
    asr_base_url: str | None = None,
    asr_api_key: str | None = None,
    asr_model: str | None = None,
) -> dict[str, Any]:
    """Test connectivity/readiness for external LLM, Embedding vector model, or ASR speech service."""
    tgt = (target or "llm").strip().lower()
    if tgt == "llm":
        return llm_service.test_connection(
            db=db,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
        )

    runtime = get_runtime_settings(db)
    t0 = time.perf_counter()

    if tgt == "embedding":
        eff_base = (
            (embedding_base_url if embedding_base_url is not None else runtime.get("embedding_base_url"))
            or (llm_base_url if llm_base_url is not None else runtime.get("llm_base_url"))
            or "https://api.openai.com/v1"
        ).strip().rstrip("/")
        eff_key = (
            embedding_api_key if embedding_api_key is not None else runtime.get("embedding_api_key", "")
        ).strip()
        if not eff_key and eff_base == (runtime.get("llm_base_url") or "").strip().rstrip("/"):
            eff_key = (runtime.get("llm_api_key") or "").strip()
        eff_model = (
            (embedding_model if embedding_model is not None else runtime.get("embedding_model"))
            or "text-embedding-3-small"
        ).strip()
        if not eff_key:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": True,
                "mode": "hybrid_bm25_tfidf",
                "model": "Local BM25 + Char-Ngram TF-IDF",
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": "未配置 Embedding API Key，当前已启用内置稀疏混合检索（BM25 + 字符 N-gram TF-IDF）",
            }
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    f"{eff_base}/embeddings",
                    headers={"Authorization": f"Bearer {eff_key}", "Content-Type": "application/json"},
                    json={"model": eff_model, "input": ["MeetingMind connectivity probe"]},
                )
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            if 200 <= resp.status_code < 300:
                payload = resp.json()
                dim = len(payload.get("data", [{}])[0].get("embedding") or [])
                return {
                    "ok": True,
                    "mode": "external_embedding",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"Embedding 向量服务连通正常（{eff_model}，维度 {dim}，耗时 {latency_ms}ms）",
                }
            return {
                "ok": False,
                "mode": "external_embedding",
                "model": eff_model,
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": f"Embedding 接口返回 HTTP {resp.status_code}：{resp.text[:160].strip() or '请检查模型和凭据'}",
            }
        except Exception as exc:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_embedding",
                "model": eff_model,
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": f"无法连接 Embedding 服务（{exc}）；RAG 检索时将自动降级为内置 BM25 + TF-IDF",
            }

    if tgt == "asr":
        merged = dict(runtime)
        if asr_mode is not None:
            merged["asr_mode"] = asr_mode
        if asr_base_url is not None:
            merged["asr_base_url"] = asr_base_url
        if asr_api_key is not None:
            merged["asr_api_key"] = asr_api_key
        if asr_model is not None:
            merged["asr_model"] = asr_model
        mode = canonical_mode(merged)
        eff_base = (merged.get("asr_base_url") or merged.get("llm_base_url") or "https://api.openai.com/v1").strip().rstrip("/")
        eff_model = (merged.get("asr_model") or "whisper-1").strip()
        if mode == "openai_whisper":
            eff_key = (merged.get("asr_api_key") or "").strip()
            if not eff_key and eff_base == (merged.get("llm_base_url") or "").strip().rstrip("/"):
                eff_key = (merged.get("llm_api_key") or "").strip()
            if not eff_key:
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": "云端语音识别模式缺少 ASR API Key，请填写后重试。",
                }
            try:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.get(f"{eff_base}/models", headers={"Authorization": f"Bearer {eff_key}"})
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                if 200 <= resp.status_code < 300:
                    return {
                        "ok": True,
                        "mode": "openai_whisper",
                        "model": eff_model,
                        "base_url": eff_base,
                        "latency_ms": latency_ms,
                        "message": f"云端语音识别服务连通正常（{eff_model}，耗时 {latency_ms}ms）",
                    }
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"云端语音服务返回 HTTP {resp.status_code}，请核对 Base URL 与 API Key。",
                }
            except Exception as exc:
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"无法连接云端语音识别服务（{exc}）",
                }

        model_dir = bundled_model()
        has_fw = False
        try:
            import faster_whisper  # noqa: F401
            has_fw = True
        except ImportError:
            has_fw = False
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if has_fw and (model_dir is not None or mode == "faster_whisper"):
            return {
                "ok": True,
                "mode": "faster_whisper",
                "model": str(model_dir) if model_dir else eff_model,
                "base_url": "local",
                "latency_ms": latency_ms,
                "message": "本地 faster-whisper 离线语音识别引擎已就绪",
            }
        return {
            "ok": False,
            "mode": "local_energy_vad",
            "model": eff_model,
            "base_url": "local",
            "latency_ms": latency_ms,
            "message": "当前环境未检测到本地 faster-whisper 模型文件，请切换为云端 Whisper API 或运行 scripts/prepare_offline_model.py 准备离线模型。",
        }

    return {
        "ok": False,
        "mode": tgt,
        "model": "",
        "base_url": "",
        "latency_ms": 1,
        "message": f"不支持的连通性检测目标：{target}",
    }


def archive_minutes_to_knowledge(db: Session, meeting_id: int) -> KnowledgeDocument:
    """Upsert a meeting's current minutes document into knowledge_documents (category='historical_minutes')."""
    meeting = _require_meeting(db, meeting_id)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档，无法归档至知识库")

    content = (doc.markdown_content or "").strip() or (doc.summary or "").strip()
    if not content:
        raise ValueError("当前纪要内容为空，无法归档至知识库")

    existing = (
        db.query(KnowledgeDocument)
        .filter(
            KnowledgeDocument.meeting_id == meeting_id,
            KnowledgeDocument.category == "historical_minutes",
        )
        .first()
    )
    now = utc_now()
    tags_parts = ["历史纪要", f"v{doc.current_version}"]
    if meeting.scene_type:
        tags_parts.append(meeting.scene_type)
    tags_str = ",".join(dict.fromkeys(tags_parts))

    if existing is not None:
        existing.title = doc.title[:300]
        existing.organization_id = meeting.organization_id
        existing.content = content
        existing.tags = tags_str
        existing.updated_at = now
        target_doc = existing
    else:
        target_doc = KnowledgeDocument(
            title=doc.title[:300],
            category="historical_minutes",
            organization_id=meeting.organization_id,
            meeting_id=meeting_id,
            content=content,
            tags=tags_str,
            source_filename=f"meeting_{meeting_id}_minutes_v{doc.current_version}.md",
            created_at=now,
            updated_at=now,
        )
        db.add(target_doc)

    if doc.status != "published":
        doc.status = "published"
        doc.updated_at = now

    db.commit()
    db.refresh(target_doc)
    invalidate_rag_cache()
    return target_doc


def quick_translate_text(
    db: Session,
    text: str,
    source_language: str = "zh",
    target_language: str = "en",
    organization_id: int | None = None,
) -> str:
    """Lightweight single-utterance glossary-aware translation helper (usable by realtime ASR)."""
    if not text or not text.strip():
        return ""
    query = db.query(GlossaryTerm)
    if organization_id is not None:
        terms = query.filter(
            (GlossaryTerm.organization_id == organization_id) | (GlossaryTerm.organization_id.is_(None))
        ).all()
    else:
        terms = query.all()
    glossary_dicts = [
        {"source_term": g.source_term, "target_term": g.target_term, "aliases": g.aliases}
        for g in terms
    ]
    return llm_service.translate_text(
        db=db,
        content=text.strip(),
        source_language=source_language,
        target_language=target_language,
        glossary_terms=glossary_dicts,
        polish=True,
    )


def _parse_json_list_safe(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def prefers_saved_markdown(db: Session, doc: MinutesDocument) -> bool:
    """A body-only revision must not be shadowed by its older structured extract.

    Compare against the earliest snapshot sharing the current structured fields so
    structured card edits and rollbacks cleanly restore structured rendering while
    manual Markdown-only revisions keep prefer_markdown=True.
    """
    if not any(_parse_json_list_safe(raw) for raw in (doc.sections_json, doc.decisions_json, doc.risks_json)):
        return bool(doc.markdown_content)
    if doc.current_version <= 1:
        return False
    earliest = (
        db.query(MinutesVersion)
        .filter(
            MinutesVersion.minutes_id == doc.id,
            MinutesVersion.sections_json == doc.sections_json,
            MinutesVersion.decisions_json == doc.decisions_json,
            MinutesVersion.risks_json == doc.risks_json,
        )
        .order_by(MinutesVersion.version_number.asc())
        .first()
    )
    if earliest is None or earliest.version_number >= doc.current_version:
        return False
    return earliest.markdown_content != doc.markdown_content


def export_minutes_report(
    db: Session,
    meeting_id: int,
    export_format: str = "md",
) -> tuple[str, str, str]:
    """Export rich meeting minutes report as standalone Markdown (.md) or printable HTML (.html).

    Returns:
        (content_str, media_type, ascii_filename)
    """
    fmt = (export_format or "md").strip().lower()
    if fmt == "markdown":
        fmt = "md"
    if fmt not in {"md", "html"}:
        raise ValueError(f"不支持的导出格式：{export_format}（仅支持 md 或 html）")

    meeting = _require_meeting(db, meeting_id)
    doc = db.query(MinutesDocument).filter(MinutesDocument.meeting_id == meeting_id).first()
    if not doc:
        raise LookupError(f"会议 #{meeting_id} 尚未生成纪要文档，请先运行纪要 Agent")

    scene_labels = {"meeting": "企业会议", "classroom": "高校课堂", "interview": "访谈评审"}
    status_labels = {"draft": "草稿", "reviewed": "已审校", "published": "已发布"}
    priority_labels = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}
    action_status_labels = {
        "pending_confirm": "待确认",
        "confirmed": "已确认",
        "in_progress": "进行中",
        "completed": "已完成",
        "cancelled": "已取消",
    }

    saved_body = prefers_saved_markdown(db, doc)
    # A manual revision already contains its own task snapshot. Appending the
    # independent live tracker could resurrect deleted tasks or contradict dates.
    body = doc.markdown_content if saved_body else ""
    show_summary = not saved_body or (bool(doc.summary) and summary_span(body) is None)
    if saved_body and body.partition("\n")[0].rstrip() == f"# {doc.title}":
        body = body.partition("\n")[2].lstrip("\r\n")
    sections = _parse_json_list_safe(doc.sections_json)
    decisions = _parse_json_list_safe(doc.decisions_json)
    risks = _parse_json_list_safe(doc.risks_json)
    participants = _meeting_participants_as_dicts(meeting)
    participant_names = "、".join(p["name"] for p in participants) or "未指定"
    org_name = meeting.organization.name if meeting.organization else "未关联组织"
    room_name = meeting.room.name if meeting.room else "线上 / 未指定会议室"
    scene_label = scene_labels.get(meeting.scene_type, meeting.scene_type)
    doc_status_label = status_labels.get(doc.status, doc.status)
    meeting_time = (
        desktop_time(meeting.scheduled_start or meeting.created_at or utc_now()).strftime("%Y-%m-%d %H:%M")
    )
    updated_time = desktop_time(doc.updated_at or utc_now()).strftime("%Y-%m-%d %H:%M")

    if fmt == "md":
        lines: list[str] = [
            f"# {doc.title}",
            "",
            "> 由 **MeetingMind AI 智能会议同传与纪要平台** 导出",
            "",
            "## 会议元信息",
            "| 项目 | 内容 |",
            "| --- | --- |",
            f"| 关联会议 | {meeting.title} |",
            f"| 场景类型 | {scene_label} |",
            f"| 所属组织 | {org_name} |",
            f"| 会议室 | {room_name} |",
            f"| 会议时间 | {meeting_time} |",
            f"| 参会人员 | {participant_names} |",
            f"| 纪要版本 | v{doc.current_version}（{doc_status_label}） |",
            f"| 最近更新 | {updated_time} |",
            "",
        ]
        if show_summary:
            lines.extend(["## 执行摘要", doc.summary or "暂无摘要。", ""])
        if saved_body:
            lines.extend([body, ""])
        else:
            if sections:
                lines.append("## 章节议题与核心要点")
                for idx, sec in enumerate(sections, 1):
                    if isinstance(sec, dict):
                        stitle = sec.get("title") or f"章节 {idx}"
                        ts = f" `({sec['timestamp']})`" if sec.get("timestamp") else ""
                        lines.append(f"### {stitle}{ts}")
                        if sec.get("summary"):
                            lines.append(f"> {sec['summary']}")
                        for pt in sec.get("points") or sec.get("bullets") or []:
                            lines.append(f"- {pt}")
                        lines.append("")
                    else:
                        lines.append(f"- {sec}")

            lines.append("## 关键决议事项")
            if decisions:
                for idx, d in enumerate(decisions, 1):
                    if isinstance(d, dict):
                        txt = d.get("decision") or d.get("content") or d.get("title") or ""
                        meta = " · ".join(x for x in [d.get("owner"), d.get("timestamp")] if x)
                        lines.append(f"{idx}. {txt}" + (f" *({meta})*" if meta else ""))
                    else:
                        lines.append(f"{idx}. {d}")
            else:
                lines.append("- 暂无明确决议事项。")
            lines.append("")

            lines.append("## 风险点与阻塞项")
            if risks:
                for r in risks:
                    if isinstance(r, dict):
                        txt = r.get("risk") or r.get("content") or r.get("title") or ""
                        sev = str(r.get("severity") or "medium").upper()
                        mit = f"（缓解建议：{r['mitigation']}）" if r.get("mitigation") else ""
                        lines.append(f"- **[{sev}]** {txt}{mit}")
                    else:
                        lines.append(f"- {r}")
            else:
                lines.append("- 当前未识别到显著风险或阻塞项。")
            lines.append("")

            lines.append("## 待办事项清单")
            if meeting.action_items:
                lines.append("| 待办事项 | 负责人 | 截止日期 | 优先级 | 状态 |")
                lines.append("| --- | --- | --- | --- | --- |")
                for a in meeting.action_items:
                    cells = (a.title, a.assignee_name or "待分配", a.due_date or "待定",
                             priority_labels.get(a.priority, a.priority), action_status_labels.get(a.status, a.status))
                    lines.append("| " + " | ".join(map(_markdown_cell, cells)) + " |")
            else:
                lines.append("- 本次会议暂无待办事项。")
            lines.append("")

        if doc.translated_markdown and doc.translated_markdown.strip():
            lines.extend(
                [
                    "---",
                    "",
                    "## 双语纪要译文 (Bilingual Translation)",
                    doc.translated_markdown.strip(),
                    "",
                ]
            )

        return (
            "\n".join(lines).strip() + "\n",
            "text/markdown; charset=utf-8",
            f"meeting_{meeting_id}_minutes_v{doc.current_version}.md",
        )

    # Standalone Printable HTML Report with Inline Styles & @media print
    esc = html.escape

    sections_html_parts: list[str] = []
    for idx, sec in enumerate(sections, 1):
        if isinstance(sec, dict):
            stitle = esc(str(sec.get("title") or f"章节 {idx}"))
            ts = str(sec.get("timestamp") or "").strip()
            ts_badge = f'<span class="ts-pill">{esc(ts)}</span>' if ts else ""
            sec_sum = f'<p class="sec-summary">{esc(str(sec["summary"]))}</p>' if sec.get("summary") else ""
            pts = sec.get("points") or sec.get("bullets") or []
            pts_li = "".join(f"<li>{esc(str(p))}</li>" for p in pts)
            pts_ul = f'<ul class="bullet-list">{pts_li}</ul>' if pts_li else ""
            sections_html_parts.append(
                f'<div class="section-card"><div class="section-head"><h3>{stitle}</h3>{ts_badge}</div>{sec_sum}{pts_ul}</div>'
            )
        else:
            sections_html_parts.append(f'<div class="section-card"><p>{esc(str(sec))}</p></div>')
    sections_block = (
        "".join(sections_html_parts)
        if sections_html_parts
        else '<p class="empty-hint">暂无结构化章节记录。</p>'
    )

    decisions_li = []
    for idx, d in enumerate(decisions, 1):
        if isinstance(d, dict):
            txt = esc(str(d.get("decision") or d.get("content") or d.get("title") or ""))
            meta = " · ".join(x for x in [d.get("owner"), d.get("timestamp")] if x)
            meta_html = f'<span class="meta-inline">{esc(meta)}</span>' if meta else ""
            decisions_li.append(f'<li><span class="tag-d">D{idx}</span><div>{txt}{meta_html}</div></li>')
        else:
            decisions_li.append(f'<li><span class="tag-d">D{idx}</span><div>{esc(str(d))}</div></li>')
    decisions_block = (
        f'<ul class="decision-list">{"".join(decisions_li)}</ul>'
        if decisions_li
        else '<p class="empty-hint">本次会议暂无书面决议。</p>'
    )

    risks_li = []
    for r in risks:
        if isinstance(r, dict):
            txt = esc(str(r.get("risk") or r.get("content") or r.get("title") or ""))
            sev = str(r.get("severity") or "medium").lower()
            sev_cls = "sev-high" if sev in {"high", "critical"} else "sev-med"
            mit = f'<div class="mitigation">缓解建议：{esc(str(r["mitigation"]))}</div>' if r.get("mitigation") else ""
            risks_li.append(
                f'<li><span class="sev-badge {sev_cls}">{esc(sev.upper())}</span><div>{txt}{mit}</div></li>'
            )
        else:
            risks_li.append(f'<li><span class="sev-badge sev-med">RISK</span><div>{esc(str(r))}</div></li>')
    risks_block = (
        f'<ul class="risk-list">{"".join(risks_li)}</ul>'
        if risks_li
        else '<p class="empty-hint">当前未识别到显著风险或阻塞项。</p>'
    )

    actions_rows = []
    for a in (() if saved_body else meeting.action_items):
        p_cls = f"prio-{a.priority if a.priority in {'urgent', 'high', 'medium', 'low'} else 'medium'}"
        s_cls = f"st-{a.status if a.status in {'pending_confirm', 'confirmed', 'in_progress', 'completed', 'cancelled'} else 'pending_confirm'}"
        actions_rows.append(
            "<tr>"
            f'<td class="col-title">{esc(a.title)}</td>'
            f'<td>{esc(a.assignee_name or "待分配")}</td>'
            f'<td class="mono">{esc(a.due_date or "待定")}</td>'
            f'<td><span class="pill {p_cls}">{esc(priority_labels.get(a.priority, a.priority))}</span></td>'
            f'<td><span class="pill {s_cls}">{esc(action_status_labels.get(a.status, a.status))}</span></td>'
            "</tr>"
        )
    actions_block = (
        '<table class="action-table"><thead><tr>'
        "<th>待办事项</th><th>负责人</th><th>截止日期</th><th>优先级</th><th>状态</th>"
        f'</tr></thead><tbody>{"".join(actions_rows)}</tbody></table>'
        if actions_rows
        else '<p class="empty-hint">本次会议暂无待办事项。</p>'
    )

    bilingual_block = ""
    if doc.translated_markdown and doc.translated_markdown.strip():
        bilingual_block = (
            '<section class="block page-break">'
            '<h2 class="block-title">双语纪要译文 · Bilingual Translation</h2>'
            f'<pre class="bilingual-pre">{esc(doc.translated_markdown.strip())}</pre>'
            "</section>"
        )

    summary_block = ""
    if show_summary:
        summary_block = f"""<section class="block">
        <h2 class="block-title">{"一、" if not saved_body else ""}执行摘要 · Executive Summary</h2>
        <div class="summary-box">{esc(doc.summary or "暂无摘要。")}</div>
      </section>"""

    if saved_body:
        # Use the same saved source as the editor. Keep printable reports
        # self-contained, with embedded HTML and remote images disabled.
        body_html = MarkdownIt("js-default").disable("image").render(body)
        minutes_block = f'<section class="block edited-body">{body_html}</section>'
    else:
        minutes_block = f"""<section class="block">
        <h2 class="block-title">二、章节议题与核心要点 ({len(sections)})</h2>
        {sections_block}
      </section>

      <section class="two-col">
        <div class="panel panel-dec">
          <h2>三、关键决议事项 ({len(decisions)})</h2>
          {decisions_block}
        </div>
        <div class="panel panel-risk">
          <h2>四、风险点与阻塞项 ({len(risks)})</h2>
          {risks_block}
        </div>
      </section>

      <section class="block">
        <h2 class="block-title">五、行动待办与责任追踪 ({len(meeting.action_items)})</h2>
        {actions_block}
      </section>"""

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{esc(doc.title)} - MeetingMind 纪要报告</title>
  <style>
    :root {{
      --indigo: #4f46e5;
      --violet: #7c3aed;
      --slate-900: #0f172a;
      --slate-700: #334155;
      --slate-500: #64748b;
      --slate-200: #e2e8f0;
      --slate-50: #f8fafc;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 28px 20px 56px;
      background: #f1f5f9;
      color: var(--slate-900);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      line-height: 1.65;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}
    .edited-body {{ overflow-wrap: anywhere; }}
    .edited-body h1, .edited-body h2, .edited-body h3 {{
      break-after: avoid; margin: 1em 0 .4em; line-height: 1.35; color: #312e81;
    }}
    .edited-body h1 {{ font-size: 1.35em; }}
    .edited-body h2 {{ font-size: 1.15em; }}
    .edited-body pre {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
    .edited-body blockquote {{ margin: 10px 0; padding-left: 12px; border-left: 3px solid #a5b4fc; }}
    .edited-body table {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
    .edited-body td, .edited-body th {{ padding: 6px; border: 1px solid var(--slate-200); }}
    .edited-body th {{ background: var(--slate-50); }}
    .report-shell {{
      max-width: 920px;
      margin: 0 auto;
      background: #ffffff;
      border-radius: 18px;
      box-shadow: 0 12px 36px rgba(15, 23, 42, 0.08);
      overflow: hidden;
      border: 1px solid #e2e8f0;
    }}
    .cover {{
      background: linear-gradient(135deg, #312e81 0%, #4f46e5 55%, #7c3aed 100%);
      color: #ffffff;
      padding: 32px 36px 28px;
    }}
    .cover-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 14px;
    }}
    .brand {{
      font-size: 12px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      opacity: 0.88;
      font-weight: 600;
    }}
    .cover-badges {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .cover-badge {{
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      background: rgba(255, 255, 255, 0.18);
      border: 1px solid rgba(255, 255, 255, 0.28);
    }}
    .cover h1 {{
      margin: 0;
      font-size: 24px;
      line-height: 1.35;
      font-weight: 700;
    }}
    .cover-sub {{
      margin: 8px 0 0;
      font-size: 13px;
      opacity: 0.88;
    }}
    .content {{ padding: 28px 36px 36px; }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}
    .meta-card {{
      background: var(--slate-50);
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 10px 14px;
    }}
    .meta-label {{ font-size: 11px; color: var(--slate-500); margin-bottom: 2px; }}
    .meta-val {{ font-size: 13px; font-weight: 600; color: var(--slate-900); word-break: break-word; }}
    .block {{ margin-bottom: 26px; }}
    .block-title {{
      font-size: 15px;
      font-weight: 700;
      color: var(--slate-900);
      margin: 0 0 12px;
      padding-bottom: 6px;
      border-bottom: 2px solid #eef2ff;
      display: flex;
      align-items: center;
      gap: 8px;
    }}
    .summary-box {{
      background: #eef2ff;
      border-left: 4px solid var(--indigo);
      border-radius: 10px;
      padding: 14px 18px;
      font-size: 14px;
      color: #1e293b;
      white-space: pre-wrap;
    }}
    .section-card {{
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 14px 18px;
      margin-bottom: 12px;
      background: #ffffff;
    }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 6px;
    }}
    .section-head h3 {{ margin: 0; font-size: 14px; color: #1e1b4b; }}
    .ts-pill {{
      font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
      font-size: 11px;
      background: #f1f5f9;
      color: #475569;
      padding: 2px 8px;
      border-radius: 6px;
      white-space: nowrap;
    }}
    .sec-summary {{ margin: 0 0 8px; font-size: 12.5px; color: var(--slate-500); }}
    .bullet-list {{ margin: 0; padding-left: 18px; font-size: 13px; color: var(--slate-700); }}
    .bullet-list li {{ margin-bottom: 4px; }}
    .two-col {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 16px;
      margin-bottom: 26px;
    }}
    .panel {{
      border-radius: 12px;
      padding: 16px;
      border: 1px solid var(--slate-200);
    }}
    .panel-dec {{ background: #ecfdf5; border-color: #a7f3d0; }}
    .panel-risk {{ background: #fffbeb; border-color: #fde68a; }}
    .panel h2 {{ margin: 0 0 10px; font-size: 14px; }}
    .panel-dec h2 {{ color: #065f46; }}
    .panel-risk h2 {{ color: #92400e; }}
    .decision-list, .risk-list {{ list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }}
    .decision-list li, .risk-list li {{ display: flex; gap: 8px; align-items: flex-start; font-size: 12.5px; color: #1e293b; }}
    .tag-d {{
      background: #d1fae5;
      color: #047857;
      font-family: ui-monospace, monospace;
      font-size: 10px;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      flex-shrink: 0;
      margin-top: 2px;
    }}
    .meta-inline {{ display: block; font-size: 11px; color: #64748b; margin-top: 2px; }}
    .sev-badge {{
      font-size: 10px;
      font-weight: 700;
      padding: 2px 6px;
      border-radius: 5px;
      flex-shrink: 0;
      margin-top: 2px;
    }}
    .sev-high {{ background: #fee2e2; color: #b91c1c; }}
    .sev-med {{ background: #fef3c7; color: #b45309; }}
    .mitigation {{ font-size: 11.5px; color: #78350f; margin-top: 2px; }}
    .action-table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 12.5px;
      border: 1px solid var(--slate-200);
      border-radius: 10px;
      overflow: hidden;
    }}
    .action-table th {{
      background: #f8fafc;
      color: #475569;
      text-align: left;
      padding: 9px 12px;
      font-weight: 600;
      border-bottom: 1px solid var(--slate-200);
    }}
    .action-table td {{
      padding: 9px 12px;
      border-bottom: 1px solid #f1f5f9;
      vertical-align: top;
    }}
    .col-title {{ font-weight: 600; color: var(--slate-900); }}
    .mono {{ font-family: ui-monospace, monospace; font-size: 12px; }}
    .pill {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 600;
      white-space: nowrap;
    }}
    .prio-urgent {{ background: #ffe4e6; color: #be123c; }}
    .prio-high {{ background: #fef3c7; color: #b45309; }}
    .prio-medium {{ background: #e0e7ff; color: #3730a3; }}
    .prio-low {{ background: #f1f5f9; color: #475569; }}
    .st-pending_confirm {{ background: #fef3c7; color: #92400e; }}
    .st-confirmed {{ background: #e0e7ff; color: #3730a3; }}
    .st-in_progress {{ background: #dbeafe; color: #1d4ed8; }}
    .st-completed {{ background: #d1fae5; color: #047857; }}
    .st-cancelled {{ background: #f1f5f9; color: #64748b; }}
    .bilingual-pre {{
      background: #f8fafc;
      border: 1px solid var(--slate-200);
      border-radius: 12px;
      padding: 16px;
      white-space: pre-wrap;
      font-family: inherit;
      font-size: 13px;
      color: #334155;
      margin: 0;
    }}
    .empty-hint {{ font-size: 12.5px; color: var(--slate-500); margin: 4px 0; }}
    .footer {{
      border-top: 1px solid var(--slate-200);
      padding: 14px 36px;
      background: var(--slate-50);
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 11.5px;
      color: var(--slate-500);
    }}
    .print-bar {{
      max-width: 920px;
      margin: 0 auto 14px;
      display: flex;
      justify-content: flex-end;
      gap: 10px;
    }}
    .print-btn {{
      background: var(--indigo);
      color: #ffffff;
      border: none;
      border-radius: 10px;
      padding: 8px 16px;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
    }}
    .print-btn:hover {{ background: #4338ca; }}
    @media print {{
      @page {{ margin: 14mm; }}
      body {{ background: #ffffff; padding: 0; }}
      .no-print {{ display: none !important; }}
      .report-shell {{ box-shadow: none; border: none; border-radius: 0; max-width: 100%; }}
      .section-card, .panel, .meta-card {{ break-inside: avoid; }}
      .page-break {{ page-break-before: auto; }}
    }}
    @media (max-width: 720px) {{
      .meta-grid, .two-col {{ grid-template-columns: 1fr; }}
      .cover, .content, .footer {{ padding-left: 20px; padding-right: 20px; }}
    }}
  </style>
</head>
<body>
  <div class="print-bar no-print">
    <button class="print-btn" onclick="window.print()">打印报告 / 另存为 PDF</button>
  </div>
  <article class="report-shell">
    <header class="cover">
      <div class="cover-top">
        <span class="brand">MeetingMind · AI 会议纪要正式报告</span>
        <div class="cover-badges">
          <span class="cover-badge">{esc(scene_label)}</span>
          <span class="cover-badge">版本 v{doc.current_version}</span>
          <span class="cover-badge">{esc(doc_status_label)}</span>
        </div>
      </div>
      <h1>{esc(doc.title)}</h1>
      <p class="cover-sub">关联会议：{esc(meeting.title)}</p>
    </header>

    <div class="content">
      <section class="meta-grid">
        <div class="meta-card"><div class="meta-label">所属组织</div><div class="meta-val">{esc(org_name)}</div></div>
        <div class="meta-card"><div class="meta-label">会议室</div><div class="meta-val">{esc(room_name)}</div></div>
        <div class="meta-card"><div class="meta-label">会议时间</div><div class="meta-val">{esc(meeting_time)}</div></div>
        <div class="meta-card" style="grid-column: span 2;"><div class="meta-label">参会人员</div><div class="meta-val">{esc(participant_names)}</div></div>
        <div class="meta-card"><div class="meta-label">最后更新</div><div class="meta-val">{esc(updated_time)}</div></div>
      </section>

      {summary_block}

      {minutes_block}

      {bilingual_block}
    </div>

    <footer class="footer">
      <span>生成系统：MeetingMind AI 会议纪要与多语种同传平台</span>
      <span>文档编号：MM-{meeting_id}-V{doc.current_version}</span>
    </footer>
  </article>
</body>
</html>
"""
    return (
        html_doc,
        "text/html; charset=utf-8",
        f"meeting_{meeting_id}_minutes_v{doc.current_version}.html",
    )

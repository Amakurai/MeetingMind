"""Strict read-only SQLite validation sandbox, execution helpers, and curated SQL examples."""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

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
        "knowledge_embedding_cache",
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
        "sqlite_sequence",
        "information_schema",
        "performance_schema",
        "mysql",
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
        "INTO",
        "OUTFILE",
        "DUMPFILE",
        "LOAD",
        "CALL",
        "EXECUTE",
        "GRANT",
        "REVOKE",
        "HANDLER",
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
    for idx_tok, (kind, val, quoted) in enumerate(tokens):
        if kind != "IDENT":
            continue
        low = val.strip().lower()
        upper = val.strip().upper()
        if not quoted and upper == "SELECT":
            has_select = True
        if not quoted and upper in FORBIDDEN_SQL_KEYWORDS:
            # Allow SQLite scalar function REPLACE(x, y, z), while blocking REPLACE INTO / OR REPLACE
            next_tok = tokens[idx_tok + 1] if idx_tok + 1 < len(tokens) else None
            if upper == "REPLACE" and next_tok is not None and next_tok[0] == "LPAREN":
                pass
            else:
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
    db: Session, safe_sql: str, max_rows: int = 100, timeout_sec: float = 5.0
) -> tuple[list[str], list[dict[str, Any]]]:
    """Execute validated read-only SQL with a deadline, isolated from the shared pool.

    ``fetchmany(max_rows)`` limits the result size only; a recursive CTE can still
    compute forever. SQLite's progress handler aborts the statement when the
    monotonic deadline passes.
    """
    sqlite_file = _resolve_sqlite_file_path(db)
    columns: list[str] = []
    rows_dicts: list[dict[str, Any]] = []
    deadline = time.monotonic() + max(0.01, float(timeout_sec))
    timed_out = False

    def _progress() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1
        return 0

    if sqlite_file is not None:
        # Dedicated OS/driver-level read-only SQLite connection (completely isolated from SQLAlchemy pool)
        ro_uri = f"{sqlite_file.as_uri()}?mode=ro"
        ro_conn = sqlite3.connect(ro_uri, uri=True, timeout=10.0)
        try:
            ro_conn.execute("PRAGMA busy_timeout = 10000")
            ro_conn.execute("PRAGMA query_only = ON")
            ro_conn.set_progress_handler(_progress, 1000)
            try:
                cursor = ro_conn.execute(safe_sql)
                columns = [desc[0] for desc in (cursor.description or ())]
                fetched = cursor.fetchmany(max_rows)
            except sqlite3.OperationalError as exc:
                if timed_out:
                    raise SqlSafetyError(
                        f"安全拦截：只读查询执行超过 {timeout_sec:g} 秒上限，已中止"
                    ) from exc
                raise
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

    # Fallback for `:memory:` SQLite or MySQL/non-SQLite engines
    bind = db.get_bind()
    dialect_name = str(bind.dialect.name).lower() if bind is not None else ""
    is_sqlite = "sqlite" in dialect_name
    is_mysql = "mysql" in dialect_name
    raw_conn = None
    if is_mysql:
        # Execute on an isolated read-only MySQL transaction and ALWAYS restore pooled session state
        with bind.connect() as ro_conn:
            try:
                ro_conn.rollback()
                ro_conn.execute(sa_text("START TRANSACTION READ ONLY"))
                try:
                    ro_conn.execute(
                        sa_text(f"SET SESSION MAX_EXECUTION_TIME = {max(1000, int(timeout_sec * 1000))}")
                    )
                except Exception:
                    pass
                result = ro_conn.execute(sa_text(safe_sql))
                columns = list(result.keys())
                fetched = result.fetchmany(max_rows)
                for row in fetched:
                    mapping = dict(row._mapping)
                    rows_dicts.append(
                        {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in mapping.items()}
                    )
            except Exception as exc:
                if "max_execution_time" in str(exc).lower() or "3024" in str(exc):
                    raise SqlSafetyError(
                        f"安全拦截：只读查询执行超过 {timeout_sec:g} 秒上限，已中止"
                    ) from exc
                raise
            finally:
                try:
                    ro_conn.rollback()
                except Exception:
                    pass
                try:
                    ro_conn.execute(sa_text("SET SESSION MAX_EXECUTION_TIME = 0"))
                    ro_conn.execute(sa_text("SET SESSION TRANSACTION READ WRITE"))
                    ro_conn.commit()
                except Exception:
                    pass
        return columns, rows_dicts
    try:
        if is_sqlite:
            db.execute(sa_text("PRAGMA query_only = ON"))
            try:
                raw_conn = db.connection().connection.driver_connection
                raw_conn.set_progress_handler(_progress, 1000)
            except Exception:
                raw_conn = None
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
        if timed_out:
            raise SqlSafetyError(
                f"安全拦截：只读查询执行超过 {timeout_sec:g} 秒上限，已中止"
            ) from None
        raise
    finally:
        if is_sqlite:
            if raw_conn is not None:
                try:
                    raw_conn.set_progress_handler(None, 0)
                except Exception:
                    pass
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




SQL_EXAMPLES: list[dict[str, str]] = [
    {
        "id": "meetings_by_scene",
        "category": "会议总览",
        "title": "各场景会议分布与平均时长",
        "question": "按场景统计各类型会议数量及平均时长",
        "description": "汇总项目会议、课程培训与客户访谈场次及音频平均时长",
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
        "description": "查看供应链、数据库、运维、合规等术语沉淀规模",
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

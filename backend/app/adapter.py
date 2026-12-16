"""Database adapter: the ONLY place that knows how to talk to a concrete database.

`SQLiteAdapter` implements the strongest safety layer: the engine itself refuses anything but
reads, regardless of what the validator (or the LLM) did. Swapping databases means writing a new
adapter (see SPEC.md section 5 for the Postgres checklist).
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import sqlglot
from sqlglot import exp

from . import config

# Pure, side-effect-free functions the model may use. Anything else is denied by the engine.
ALLOWED_FUNCTIONS = {
    # aggregates
    "count", "sum", "avg", "min", "max", "total", "group_concat",
    # scalar
    "abs", "coalesce", "ifnull", "nullif", "iif", "round", "length", "lower", "upper", "substr",
    "substring", "trim", "ltrim", "rtrim", "replace", "instr", "printf", "format", "typeof", "like",
    "glob", "random", "sign", "ceil", "ceiling", "floor", "sqrt", "pow", "power", "ln", "log", "log10",
    "exp", "mod", "unicode", "char", "hex", "quote", "likely", "unlikely",
    # date & time
    "date", "time", "datetime", "julianday", "strftime", "unixepoch", "timediff",
    # window
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead",
    "first_value", "last_value", "nth_value",
}
# Named explicitly so the refusal message is clear (they are also absent from the allow-list).
DENIED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "randomblob",
                    "zeroblob", "sqlite_compileoption_used", "sqlite_compileoption_get", "sqlite_source_id",
                    "sqlite_version", "sqlite_log", "sqlite_offset"}

# Postgres: there is no engine hook for functions (unlike SQLite's authorizer), so this allow-list is enforced by
# validate.py. Everything not named here is rejected, including pg_sleep, set_config, pg_read_file, dblink, nextval,
# lo_import and friends. The database role and the statement timeout back this up (see app/pg.py).
PG_ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "bool_and", "bool_or", "string_agg", "array_agg", "stddev", "variance",
    "abs", "coalesce", "nullif", "greatest", "least", "round", "length", "lower", "upper", "substr", "substring",
    "trim", "ltrim", "rtrim", "replace", "concat", "concat_ws", "left", "right", "split_part", "initcap", "position",
    "ceil", "ceiling", "floor", "sqrt", "power", "ln", "log", "exp", "mod", "sign", "trunc",
    "date_trunc", "date_part", "extract", "to_char", "age", "make_date", "date",
    "row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead",
    "first_value", "last_value", "nth_value", "percentile_cont", "percentile_disc",
}


def allowed_functions(dialect: str) -> set[str]:
    return PG_ALLOWED_FUNCTIONS if dialect == "postgres" else ALLOWED_FUNCTIONS


_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_RECURSIVE,
}


class QueryRefused(Exception):
    """The engine refused to run the statement (authorizer deny, budget exceeded, ...)."""

    def __init__(self, message: str, kind: str = "refused"):
        super().__init__(message)
        self.kind = kind


class DatabaseAdapter(Protocol):
    dialect: str

    def connect(self, path: Path, hidden_tables: set[str], hidden_columns: set[tuple[str, str]]) -> Any: ...
    def execute(self, conn: Any, sql: str, max_rows: int) -> "ExecResult": ...
    def plan_flags(self, conn: Any, sql: str, table_rows: dict[str, int]) -> list[str]: ...


@dataclass
class ExecResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    elapsed_ms: int
    executed_sql: str
    notes: list[str] = field(default_factory=list)


def _jsonable(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray)):
        return f"<blob {len(v)} bytes>"
    return v


def make_authorizer(hidden_tables: set[str], hidden_columns: set[tuple[str, str]]):
    ht = {t.lower() for t in hidden_tables}
    hc = {(t.lower(), c.lower()) for t, c in hidden_columns}
    denied_fn = {f.lower() for f in DENIED_FUNCTIONS}

    def authorizer(action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None) -> int:
        if action in _ALLOWED_ACTIONS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            table = (arg1 or "").lower()
            column = (arg2 or "").lower()
            if table.startswith("sqlite_"):      # sqlite_master / sqlite_sequence leak schema
                return sqlite3.SQLITE_DENY
            if table in ht or (table, column) in hc:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            name = (arg2 or "").lower()
            if name in ALLOWED_FUNCTIONS and name not in denied_fn:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        # INSERT/UPDATE/DELETE/CREATE/DROP/ATTACH/PRAGMA/TRANSACTION/... everything else
        return sqlite3.SQLITE_DENY

    return authorizer


class SQLiteAdapter:
    dialect = "sqlite"

    def connect(self, path: Path, hidden_tables: set[str] | None = None,
                hidden_columns: set[tuple[str, str]] | None = None) -> sqlite3.Connection:
        uri = f"file:{Path(path).as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        try:
            conn.enable_load_extension(False)
        except (AttributeError, sqlite3.NotSupportedError):
            pass
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")   # views/triggers in uploaded files can't call unsafe functions
        for limit, value in (
            (getattr(sqlite3, "SQLITE_LIMIT_LENGTH", None), 1_000_000),
            (getattr(sqlite3, "SQLITE_LIMIT_SQL_LENGTH", None), 20_000),
            (getattr(sqlite3, "SQLITE_LIMIT_COMPOUND_SELECT", None), 10),
            (getattr(sqlite3, "SQLITE_LIMIT_EXPR_DEPTH", None), 60),
            (getattr(sqlite3, "SQLITE_LIMIT_ATTACHED", None), 0),
        ):
            if limit is not None:
                try:
                    conn.setlimit(limit, value)
                except (AttributeError, sqlite3.Error):
                    pass
        # Authorizer goes last so the PRAGMAs above are not blocked by it.
        conn.set_authorizer(make_authorizer(hidden_tables or set(), hidden_columns or set()))
        return conn

    # ------------------------------------------------------------------
    @staticmethod
    def inject_limit(sql: str, max_rows: int) -> str:
        """Add LIMIT max_rows when the top-level query has none (AST-based, not string concat)."""
        try:
            tree = sqlglot.parse_one(sql, dialect="sqlite")
            if isinstance(tree, (exp.Select, exp.SetOperation)) and not tree.args.get("limit"):
                return tree.limit(max_rows).sql(dialect="sqlite")
        except sqlglot.errors.SqlglotError:
            pass
        return sql

    def execute(self, conn: sqlite3.Connection, sql: str, max_rows: int | None = None) -> ExecResult:
        max_rows = max_rows or config.MAX_ROWS
        run_sql = self.inject_limit(sql.strip().rstrip(";"), max_rows + 1)   # +1 lets us detect truncation
        notes: list[str] = []
        if run_sql.strip() != sql.strip().rstrip(";").strip():
            notes.append(f"row cap of {max_rows} applied")

        ticks = {"n": 0}
        deadline = time.monotonic() + config.QUERY_TIMEOUT_S

        def progress() -> int:
            ticks["n"] += 1
            if ticks["n"] > config.MAX_TICKS or time.monotonic() > deadline:
                return 1  # non-zero aborts the statement
            return 0

        conn.set_progress_handler(progress, config.PROGRESS_N)
        started = time.monotonic()
        try:
            cur = conn.execute(run_sql)
            cols = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchmany(max_rows + 1)
        except sqlite3.DatabaseError as e:      # OperationalError is a subclass; authorizer denials arrive as plain DatabaseError
            msg = str(e)
            if "interrupted" in msg:
                raise QueryRefused(
                    f"Query exceeded the execution budget ({config.QUERY_TIMEOUT_S:.0f}s / "
                    f"~{config.MAX_TICKS * config.PROGRESS_N // 1_000_000}M steps) and was aborted. "
                    "Simplify the query (add filters, avoid cross joins or unbounded recursion).", "timeout") from e
            if "not authorized" in msg or "authorization denied" in msg or "prohibited" in msg:
                raise QueryRefused(
                    f"The database engine refused this statement: {msg}. Only read-only SELECT queries on visible "
                    "tables/columns with whitelisted functions are allowed.", "not_authorized") from e
            raise QueryRefused(msg, "sql_error") from e
        finally:
            conn.set_progress_handler(None, 0)

        truncated = len(fetched) > max_rows
        rows = [[_jsonable(v) for v in r] for r in fetched[:max_rows]]
        size = 0
        for i, r in enumerate(rows):
            size += sum(len(str(v)) for v in r)
            if size > config.MAX_RESULT_BYTES:
                rows, truncated = rows[:i], True
                notes.append("result truncated at byte cap")
                break
        return ExecResult(cols, rows, truncated, int((time.monotonic() - started) * 1000), run_sql, notes)

    # ------------------------------------------------------------------
    def plan_flags(self, conn: sqlite3.Connection, sql: str, table_rows: dict[str, int]) -> list[str]:
        """Parse EXPLAIN QUERY PLAN for patterns worth warning about. SQLite has no cost model,
        so these are heuristics, not estimates."""
        flags: list[str] = []
        try:
            plan = conn.execute("EXPLAIN QUERY PLAN " + sql.strip().rstrip(";")).fetchall()
        except sqlite3.Error:
            return flags
        scans = []
        for row in plan:
            detail = str(row[-1])
            tokens = detail.split()
            if tokens and tokens[0] == "SCAN" and "USING" not in detail.upper():
                name = tokens[2] if len(tokens) > 2 and tokens[1].upper() == "TABLE" else tokens[1]
                name = name.strip('"`[]').lower()
                if name in ("constant", "subquery") or name.startswith("("):
                    continue
                scans.append(name)
                if table_rows.get(name, 0) >= 10_000:
                    flags.append(f"full table scan on `{name}` (~{table_rows[name]:,} rows)")
        if len(scans) >= 2:
            flags.append("multiple full scans in one query (check the join conditions)")
        return flags

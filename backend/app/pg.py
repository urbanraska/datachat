"""Postgres target-database support: adapter (safe execution) and introspection.

Safety layers for a Postgres target, strongest first. Compare with SQLite, where the engine itself
refuses everything but reads through an authorizer; Postgres has no such function hook, so the guarantees
come from the database ROLE plus per-connection settings, and the validator closes the rest.

1. Role `datachat_ro` (infra/postgres/init). SELECT only. Column-level GRANTs hide private columns, so the
   engine answers "permission denied" even if every other layer failed. It owns nothing and can create nothing.
2. Read-only transaction + `default_transaction_read_only=on` (set per connection AND per role).
3. `statement_timeout` (default 5 s) and `idle_in_transaction_session_timeout`: a runaway query is cancelled by the server.
4. Row and byte caps, applied while fetching through a server-side cursor (a huge result is never pulled into memory).
5. validate.py: one SELECT, function allow-list (pg_sleep, set_config, pg_read_file ... are not on it),
   no SELECT INTO, no FOR UPDATE, no schema-qualified names.

Connection strings come from the environment (config.py), never from the app database.
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any
import datetime as dt
import uuid

import psycopg
import sqlglot
from psycopg import errors as pgerr
from psycopg import sql as pgsql
from sqlglot import exp

from . import config
from .adapter import ExecResult, QueryRefused
from .masking import Masker, get_masker
from .schema import _PII_COLUMN_HINT, Column, ForeignKey, SchemaInfo, Table

TARGETS = {"pg:coffee": lambda: config.PG_COFFEE_DSN}


def resolve_dsn(target: str) -> str:
    """Map a session target name ("pg:coffee") to a connection string from the environment."""
    try:
        return TARGETS[str(target)]()
    except KeyError:
        raise QueryRefused(f"Unknown database target '{target}'.", "refused") from None


def _options() -> str:
    return (f"-c statement_timeout={config.PG_STATEMENT_TIMEOUT_MS} -c default_transaction_read_only=on "
            f"-c idle_in_transaction_session_timeout=15000 -c lock_timeout=2000 -c search_path=public "
            f"-c application_name=datachat")


def _connect(dsn: str) -> psycopg.Connection:
    conn = psycopg.connect(dsn, connect_timeout=config.PG_CONNECT_TIMEOUT_S, options=_options())
    conn.read_only = True            # BEGIN READ ONLY for every transaction on this connection
    return conn


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and abs(v) < 10**15 else float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<blob {len(bytes(v))} bytes>"
    if isinstance(v, uuid.UUID):
        return str(v)
    return v


class PostgresAdapter:
    dialect = "postgres"

    def connect(self, target: Any, hidden_tables: set[str] | None = None,
                hidden_columns: set[tuple[str, str]] | None = None) -> psycopg.Connection:
        # hidden_* are accepted for interface parity; Postgres enforces hiding with column privileges (see module doc).
        return _connect(resolve_dsn(str(target)))

    @staticmethod
    def inject_limit(sql: str, max_rows: int) -> str:
        """Add LIMIT when missing and clamp a larger one (AST-based). max_rows already includes the +1 probe row."""
        try:
            tree = sqlglot.parse_one(sql, dialect="postgres")
            if isinstance(tree, (exp.Select, exp.SetOperation)):
                lim = tree.args.get("limit")
                if lim is None:
                    return tree.limit(max_rows).sql(dialect="postgres")
                try:
                    if int(lim.expression.name) > max_rows:
                        return tree.limit(max_rows).sql(dialect="postgres")
                except (ValueError, AttributeError):
                    return tree.limit(max_rows).sql(dialect="postgres")
        except sqlglot.errors.SqlglotError:
            pass
        return sql

    def execute(self, conn: psycopg.Connection, sql: str, max_rows: int | None = None) -> ExecResult:
        max_rows = max_rows or config.MAX_ROWS
        base = sql.strip().rstrip(";")
        run_sql = self.inject_limit(base, max_rows + 1)
        notes: list[str] = []
        if run_sql.strip() != base.strip():
            notes.append(f"row cap of {max_rows} applied")
        started = time.monotonic()
        try:
            with conn.cursor(name="datachat_cur") as cur:      # server-side cursor: rows are streamed, never bulk-loaded
                cur.itersize = 200
                cur.execute(run_sql)
                fetched = cur.fetchmany(max_rows + 1)
                cols = [d.name for d in (cur.description or [])]
        except pgerr.QueryCanceled as e:
            conn.rollback()
            raise QueryRefused(
                f"Query exceeded the execution budget ({config.PG_STATEMENT_TIMEOUT_MS / 1000:.0f}s) and was cancelled by "
                "the database. Simplify the query (add filters, avoid cross joins).", "timeout") from e
        except (pgerr.InsufficientPrivilege, pgerr.ReadOnlySqlTransaction) as e:
            conn.rollback()
            raise QueryRefused(
                f"The database refused this statement: {str(e).splitlines()[0]}. Only read-only SELECT queries on visible "
                "tables and columns are allowed.", "not_authorized") from e
        except psycopg.Error as e:
            conn.rollback()
            raise QueryRefused(str(e).splitlines()[0] if str(e) else type(e).__name__, "sql_error") from e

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

    def plan_flags(self, conn: psycopg.Connection, sql: str, table_rows: dict[str, int]) -> list[str]:
        """EXPLAIN (no ANALYZE: the query is not run). Postgres has a cost model, so these are estimates from the planner."""
        flags: list[str] = []
        try:
            with conn.cursor() as cur:
                cur.execute("EXPLAIN (FORMAT JSON) " + sql.strip().rstrip(";"))
                plan = cur.fetchone()[0]
        except psycopg.Error:
            conn.rollback()
            return flags
        root = plan[0]["Plan"] if isinstance(plan, list) else plan["Plan"]
        scans: list[str] = []

        def walk(node: dict) -> None:
            if node.get("Node Type") == "Seq Scan":
                name = str(node.get("Relation Name", "")).lower()
                scans.append(name)
                if node.get("Plan Rows", 0) >= 10_000 or table_rows.get(name, 0) >= 10_000:
                    flags.append(f"full table scan on `{name}` (~{int(node.get('Plan Rows', 0)):,} rows estimated)")
            for child in node.get("Plans", []) or []:
                walk(child)

        walk(root)
        if len(scans) >= 2 and root.get("Total Cost", 0) > 50_000:
            flags.append("multiple full scans in one query (check the join conditions)")
        if root.get("Total Cost", 0) > 1_000_000:
            flags.append(f"very high estimated cost ({root['Total Cost']:,.0f}); the query may hit the time limit")
        return flags


# -------------------------------------------------------------------------------------------------------------
# introspection
# -------------------------------------------------------------------------------------------------------------
_TYPE_MAP = {"character varying": "VARCHAR", "character": "CHAR", "timestamp without time zone": "TIMESTAMP",
             "timestamp with time zone": "TIMESTAMPTZ", "double precision": "DOUBLE PRECISION", "bigint": "BIGINT",
             "integer": "INTEGER", "smallint": "SMALLINT", "boolean": "BOOLEAN", "date": "DATE", "text": "TEXT"}


def _norm_type(raw: str) -> str:
    base = raw.split("(")[0].strip().lower()
    mapped = _TYPE_MAP.get(base, base.upper())
    return mapped if "(" not in raw or mapped in ("VARCHAR", "CHAR") else raw.upper()


_TABLES_SQL = """
SELECT c.oid, c.relname, c.relkind, c.reltuples::bigint,
       has_any_column_privilege(current_user, c.oid, 'SELECT') AS readable
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'p') ORDER BY c.relname LIMIT 200
"""
_COLUMNS_SQL = """
SELECT a.attrelid, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
       has_column_privilege(current_user, a.attrelid, a.attnum, 'SELECT') AS readable
FROM pg_attribute a WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attrelid = ANY(%s) ORDER BY a.attrelid, a.attnum
"""
_PK_SQL = """
SELECT i.indrelid, a.attname FROM pg_index i
JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
WHERE i.indisprimary AND i.indrelid = ANY(%s)
"""
_FK_SQL = """
SELECT c.conrelid, a.attname, rt.relname, ra.attname
FROM pg_constraint c
JOIN pg_class rt ON rt.oid = c.confrelid
JOIN LATERAL unnest(c.conkey, c.confkey) AS k(l, r) ON true
JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.l
JOIN pg_attribute ra ON ra.attrelid = c.confrelid AND ra.attnum = k.r
WHERE c.contype = 'f' AND c.conrelid = ANY(%s)
"""


def introspect_pg(target: str = "pg:coffee", sample_values: bool = True, masker: Masker | None = None,
                  pii_columns: set[tuple[str, str]] | None = None) -> SchemaInfo:
    """Read structure through the read-only role. The schema is what THAT ROLE may see: a column it cannot SELECT is
    marked hidden (so SELECT * is refused with a clear message instead of a database error)."""
    masker = masker or get_masker()
    pii = {(t.lower(), c.lower()) for t, c in (pii_columns or set())}
    conn = _connect(resolve_dsn(target))
    tables: dict[str, Table] = {}
    try:
        with conn.cursor() as cur:
            cur.execute(_TABLES_SQL)
            trows = cur.fetchall()
            oids = [r[0] for r in trows]
            by_oid = {r[0]: r for r in trows}
            cur.execute(_COLUMNS_SQL, (oids,))
            col_rows = cur.fetchall()
            cur.execute(_PK_SQL, (oids,))
            pks = {(r[0], r[1]) for r in cur.fetchall()}
            cur.execute(_FK_SQL, (oids,))
            fk_rows = cur.fetchall()

        for oid, name, relkind, reltuples, readable in trows:
            tables[name.lower()] = Table(name=name, kind="view" if relkind == "v" else "table", columns=[], fks=[],
                                         row_count=max(int(reltuples), 0), hidden=not readable)
        for oid, attname, typ, notnull, readable in col_rows:
            t = tables[by_oid[oid][1].lower()]
            t.columns.append(Column(name=attname, type=_norm_type(typ), pk=(oid, attname) in pks, notnull=bool(notnull),
                                    hidden=not readable, pii=(t.name.lower(), attname.lower()) in pii))
        for oid, col, ref_table, ref_col in fk_rows:
            tables[by_oid[oid][1].lower()].fks.append(ForeignKey(col, ref_table, ref_col))

        for t in tables.values():                        # exact counts when the planner has no estimate yet
            if t.row_count == 0 and not t.hidden:
                try:
                    with conn.cursor() as cur:
                        cur.execute(pgsql.SQL("SELECT COUNT(*) FROM {}").format(pgsql.Identifier(t.name)))
                        t.row_count = int(cur.fetchone()[0])
                except psycopg.Error:
                    conn.rollback()

        if sample_values:
            for t in tables.values():
                if t.hidden or not t.row_count:
                    continue
                for c in t.columns:
                    textual = c.type.startswith(("TEXT", "VARCHAR", "CHAR"))
                    if c.hidden or c.pk or c.pii or not textual or _PII_COLUMN_HINT.search(c.name):
                        continue
                    try:
                        with conn.cursor() as cur:
                            cur.execute(pgsql.SQL("SELECT DISTINCT {col} FROM {tbl} WHERE {col} IS NOT NULL LIMIT {n}").format(
                                col=pgsql.Identifier(c.name), tbl=pgsql.Identifier(t.name), n=pgsql.Literal(config.ENUM_MAX_DISTINCT + 1)))
                            vals = [r[0] for r in cur.fetchall()]
                    except psycopg.Error:
                        conn.rollback()
                        continue
                    if len(vals) <= config.ENUM_MAX_DISTINCT:
                        c.samples, c.enum_values = masker.mask_many([str(v) for v in vals]), True
                    else:
                        c.samples = masker.mask_many([str(v) for v in vals[:3]])
        conn.rollback()
    finally:
        conn.close()
    info = SchemaInfo(tables)
    info.locked_tables = {t.name for t in tables.values() if t.hidden}
    info.locked_columns = {(t.name, c.name) for t in tables.values() for c in t.columns if c.hidden}
    return info

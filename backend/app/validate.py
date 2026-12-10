"""AST-level validation. This layer gives precise, correctable errors and catches invented names;
the engine-level authorizer in adapter.py remains the layer that *guarantees* read-only behaviour."""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify

from .adapter import ALLOWED_FUNCTIONS, DENIED_FUNCTIONS
from .schema import SchemaInfo

_FORBIDDEN_NODES = tuple(
    getattr(exp, n) for n in (
        "Insert", "Update", "Delete", "Drop", "Create", "Alter", "AlterTable", "Command", "Pragma", "Attach",
        "Detach", "Merge", "TruncateTable", "Transaction", "Commit", "Rollback", "Set", "Use", "Copy",
        "LoadData", "Analyze",
    ) if hasattr(exp, n)
)


@dataclass
class ValidationResult:
    ok: bool
    sql: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    failure_type: str | None = None   # syntax | multi_statement | not_select | unknown_table | unknown_column | forbidden_function | hidden

    @property
    def error_text(self) -> str:
        return "; ".join(self.errors)


def _fail(kind: str, msg: str, sql: str = "") -> ValidationResult:
    return ValidationResult(False, sql, [msg], failure_type=kind)


def validate(sql: str, schema: SchemaInfo, dialect: str = "sqlite") -> ValidationResult:
    text = (sql or "").strip()
    if not text:
        return _fail("syntax", "Empty query.")

    # 1. parse: exactly one statement ------------------------------------------------------
    try:
        stmts = [s for s in sqlglot.parse(text, dialect=dialect) if s is not None]
    except SqlglotError as e:
        return _fail("syntax", f"SQL syntax error: {str(e).splitlines()[0][:200]}")
    if len(stmts) == 0:
        return _fail("syntax", "Empty query.")
    if len(stmts) > 1:
        return _fail("multi_statement", "Only a single statement is allowed (found multiple statements separated by ';').")
    tree = stmts[0]

    # 2. root must be a SELECT / set operation; no write or admin nodes anywhere ------------
    if not isinstance(tree, (exp.Select, exp.SetOperation)):
        return _fail("not_select", f"Only SELECT queries are allowed (got {type(tree).__name__.upper()}).")
    bad = tree.find(*_FORBIDDEN_NODES) if _FORBIDDEN_NODES else None
    if bad is not None:
        return _fail("not_select", f"Statement contains a forbidden operation ({type(bad).__name__.upper()}).")

    # 3. functions: reject anything outside the allow-list ------------------------------------
    for fn in tree.find_all(exp.Anonymous):
        name = str(fn.name).lower()
        if name in {d.lower() for d in DENIED_FUNCTIONS} or name not in ALLOWED_FUNCTIONS:
            return _fail("forbidden_function", f"Function {name}() is not allowed. Use standard SQL/SQLite aggregate, "
                                               "string, math and date functions only.")

    # 4. table resolution (CTE names are not real tables) -----------------------------------
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    visible = {t.name.lower(): t for t in schema.visible_tables()}
    used: list[str] = []
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if not name or name in cte_names:
            continue
        if t.args.get("db"):
            return _fail("not_select", "Schema-qualified table names (other databases) are not allowed.")
        if name not in visible:
            hidden = schema.tables.get(name)
            if hidden is not None and hidden.hidden:
                return _fail("hidden", f"Table `{t.name}` is hidden and cannot be queried.")
            avail = ", ".join(sorted(v.name for v in visible.values()))
            return _fail("unknown_table", f"Unknown table `{t.name}`. Available tables: {avail}.")
        used.append(visible[name].name)

    # 5. column resolution via sqlglot's qualifier ------------------------------------------
    warnings: list[str] = []
    try:
        qualified = qualify(
            tree.copy(), schema=schema.to_validator_schema(), dialect=dialect,
            validate_qualify_columns=True, identify=False, quote_identifiers=False,
        )
    except SqlglotError as e:
        msg = str(e).splitlines()[0]
        kind = "unknown_column" if ("column" in msg.lower() or "resolve" in msg.lower()) else "syntax"
        return _fail(kind, f"{msg[:220]} Check column names against the schema.")
    except Exception as e:  # sqlglot internals occasionally raise KeyError etc. on odd input
        return _fail("syntax", f"Could not analyse the query: {type(e).__name__}: {str(e)[:150]}")

    # hidden columns must not be reachable through SELECT *
    if tree.find(exp.Star):
        for tname in set(used):
            t = visible[tname.lower()]
            hidden_cols = [c.name for c in t.columns if c.hidden]
            if hidden_cols:
                return _fail("hidden", f"SELECT * would include hidden columns of `{t.name}` ({', '.join(hidden_cols)}). "
                                       "List the columns you need explicitly.")

    # 6. soft warnings -------------------------------------------------------------------
    for j in tree.find_all(exp.Join):
        on = j.args.get("on")
        no_condition = on is None or (isinstance(on, exp.Boolean) and on.this is True)
        if (j.args.get("kind") or "").upper() == "CROSS" or (no_condition and not j.args.get("using")):
            warnings.append("join without a join condition (cartesian product: row counts multiply)")
            break

    return ValidationResult(True, sql=text.rstrip(";"), warnings=warnings, tables=sorted(set(used)))

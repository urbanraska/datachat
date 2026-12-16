"""AST-level validation. This layer gives precise, correctable errors and catches invented names;
the engine-level authorizer in adapter.py remains the layer that *guarantees* read-only behaviour."""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify

from .adapter import DENIED_FUNCTIONS, allowed_functions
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


def _own_scope(node: exp.Expression, select: exp.Select) -> bool:
    return node.find_ancestor(exp.Select) is select


def _fan_out(tree: exp.Expression, schema: SchemaInfo) -> tuple[list[str], list[str]]:
    """Find joins that repeat rows before a SUM/AVG (the "double counting" mistake).

    A row of table T is repeated when the same SELECT also joins a table U that has many rows per T row:
      * U is a child of T (U has a foreign key to T), or
      * U and T are siblings (both have a foreign key to the same parent), joined through that parent.
    Only aggregates whose argument uses ONE table are checked: an expression that mixes tables (green_kg * price)
    is computed per joined row, so it does not double count. SUM blocks the query (errors); AVG only warns.
    Helper queries (CTEs) are separate scopes, which is exactly the fix we ask for."""
    visible = {t.name.lower(): t for t in schema.visible_tables()}
    errors: list[str] = []
    warns: list[str] = []
    # SUM(DISTINCT x) adds each different VALUE once, so two payments of the same amount count once. It is almost never
    # what is meant and it hides a repeated-rows problem instead of fixing it.
    for agg in tree.find_all(exp.Sum):
        if agg.find(exp.Distinct) is not None:
            return ["SUM(DISTINCT ...) adds each different value only once (two payments of the same amount count once), so the "
                    "total is wrong. Use plain SUM over rows that are not repeated: add up each side in its own subquery or CTE "
                    "grouped by the shared key, then join the totals."], []
    for sel in tree.find_all(exp.Select):
        tables: dict[str, str] = {}                                   # alias -> real table name
        sources = [sel.args.get("from_") or sel.args.get("from")]
        sources += list(sel.args.get("joins") or [])
        for src in sources:
            node = src.this if src is not None else None
            if isinstance(node, exp.Table) and node.name.lower() in visible:
                tables[(node.alias_or_name or node.name).lower()] = node.name.lower()
        if len(tables) < 2:
            continue
        parents = {a: {f.ref_table.lower() for f in visible[n].fks} for a, n in tables.items()}
        for agg in sel.find_all(exp.Sum, exp.Avg):
            if not _own_scope(agg, sel) or agg.find(exp.Distinct) is not None:
                continue
            cols = {c.table.lower() for c in agg.find_all(exp.Column) if _own_scope(c, sel)}
            cols &= set(tables)
            if len(cols) != 1:
                continue
            t_alias = next(iter(cols))
            t_name = tables[t_alias]
            for u_alias, u_name in tables.items():
                if u_alias == t_alias or u_name == t_name:
                    continue
                child = t_name in parents[u_alias]
                sibling = bool(parents[t_alias] & parents[u_alias]) and u_name not in parents[t_alias]
                if child or sibling:
                    why = (f"`{u_name}` has many rows for each `{t_name}` row" if child else
                           f"`{t_name}` and `{u_name}` both belong to the same parent, so joining them repeats rows")
                    msg = (f"{type(agg).__name__.upper()} over `{t_name}` while `{u_name}` is joined in the same SELECT would count "
                           f"rows more than once ({why}). Add up each side in its own subquery or CTE grouped by the shared key, "
                           "then join the totals.")
                    (errors if isinstance(agg, exp.Sum) else warns).append(msg)
                    break
    return errors[:1], warns[:1]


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

    # 2b. SELECT ... INTO creates a table; FOR UPDATE takes row locks. Neither is a read.
    if tree.args.get("into") is not None or tree.find(exp.Lock) is not None:
        return _fail("not_select", "SELECT ... INTO and row-locking clauses (FOR UPDATE) are not allowed.")

    # 3. functions: reject anything outside the allow-list ------------------------------------
    allowed = allowed_functions(dialect)
    for fn in tree.find_all(exp.Anonymous):
        name = str(fn.name).lower()
        if name in {d.lower() for d in DENIED_FUNCTIONS} or name not in allowed:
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
    # (COUNT(*) only counts rows and returns no column values, so it is allowed)
    if any(not isinstance(st.parent, exp.Count) for st in tree.find_all(exp.Star)):
        for tname in set(used):
            t = visible[tname.lower()]
            hidden_cols = [c.name for c in t.columns if c.hidden]
            if hidden_cols:
                return _fail("hidden", f"SELECT * would include hidden columns of `{t.name}` ({', '.join(hidden_cols)}). "
                                       "List the columns you need explicitly.")

    # 5b. double counting: SUM over a table whose rows a join in the same SELECT repeats
    fo_errors, fo_warns = _fan_out(tree, schema)
    if fo_errors:
        return _fail("fan_out", fo_errors[0])
    warnings.extend(fo_warns)

    # 6. soft warnings -------------------------------------------------------------------
    for j in tree.find_all(exp.Join):
        on = j.args.get("on")
        no_condition = on is None or (isinstance(on, exp.Boolean) and on.this is True)
        if (j.args.get("kind") or "").upper() == "CROSS" or (no_condition and not j.args.get("using")):
            warnings.append("join without a join condition (cartesian product: row counts multiply)")
            break

    return ValidationResult(True, sql=text.rstrip(";"), warnings=warnings, tables=sorted(set(used)))

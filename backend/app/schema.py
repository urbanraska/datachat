"""Schema introspection, compact prompt rendering and table selection (schema linking)."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from . import config

_PII_COLUMN_HINT = re.compile(r"(email|phone|mobile|password|passwd|secret|token|ssn|iban|card|address|dob|birth)", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_DIGITS = re.compile(r"\d[\d\s().:+-]{7,}\d")
_ISO_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?")


def _mask_digits(m: re.Match) -> str:
    return m.group(0) if _ISO_DATETIME.fullmatch(m.group(0).strip()) else "***"


def mask_sample(value: str) -> str:
    """Truncate and mask obvious PII in a sample value before it can reach a prompt."""
    v = _EMAIL.sub("***@***", str(value))
    v = _LONG_DIGITS.sub(_mask_digits, v)
    v = v.replace("\n", " ").strip()
    return v[: config.SAMPLE_VALUE_MAX_LEN]


def _q(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


@dataclass
class Column:
    name: str
    type: str
    pk: bool = False
    notnull: bool = False
    samples: list[str] = field(default_factory=list)
    enum_values: bool = False   # True when `samples` is the full set of distinct values
    hidden: bool = False
    pii: bool = False           # personal data: no sample values are ever read for it


@dataclass
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass
class Table:
    name: str
    kind: str                      # table | view
    columns: list[Column]
    fks: list[ForeignKey]
    row_count: int
    hidden: bool = False

    def visible_columns(self) -> list[Column]:
        return [c for c in self.columns if not c.hidden]


@dataclass
class SchemaInfo:
    tables: dict[str, Table]       # key = lowercase table name
    # Things the DATABASE itself refuses (Postgres privileges). The owner's eye toggles can never un-hide these.
    locked_tables: set = field(default_factory=set)
    locked_columns: set = field(default_factory=set)

    def visible_tables(self) -> list[Table]:
        return [t for t in self.tables.values() if not t.hidden]

    def fingerprint(self) -> str:
        sig = "|".join(f"{t.name}:{','.join(c.name + ':' + c.type for c in t.columns)}" for t in self.tables.values())
        return hashlib.sha1(sig.encode()).hexdigest()[:12]

    def hidden_tables(self) -> set[str]:
        return {t.name for t in self.tables.values() if t.hidden}

    def hidden_columns(self) -> set[tuple[str, str]]:
        return {(t.name, c.name) for t in self.tables.values() for c in t.columns if c.hidden}

    def apply_hidden(self, tables: set[str], columns: set[tuple[str, str]]) -> None:
        lt = {t.lower() for t in tables} | {t.lower() for t in self.locked_tables}
        lc = {(t.lower(), c.lower()) for t, c in columns} | {(t.lower(), c.lower()) for t, c in self.locked_columns}
        for t in self.tables.values():
            t.hidden = t.name.lower() in lt
            for c in t.columns:
                c.hidden = (t.name.lower(), c.name.lower()) in lc

    def to_validator_schema(self) -> dict[str, dict[str, str]]:
        return {t.name.lower(): {c.name.lower(): (c.type or "TEXT") for c in t.visible_columns()}
                for t in self.visible_tables()}

    def to_public(self) -> list[dict]:
        return [
            {"name": t.name, "kind": t.kind, "rows": t.row_count, "hidden": t.hidden,
             "fks": [{"column": f.column, "ref_table": f.ref_table, "ref_column": f.ref_column} for f in t.fks],
             "columns": [{"name": c.name, "type": c.type, "pk": c.pk, "hidden": c.hidden, "pii": c.pii} for c in t.columns]}
            for t in self.tables.values()
        ]


def introspect(path: Path, sample_values: bool = True) -> SchemaInfo:
    """Read structure + a few safe sample values. Uses its own read-only connection; every identifier
    is quoted, and only SELECTs we construct ourselves are run."""
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA trusted_schema = OFF")
    tables: dict[str, Table] = {}
    try:
        rows = conn.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        for name, kind in rows[:200]:
            info = conn.execute(f"PRAGMA table_info({_q(name)})").fetchall()
            cols = [Column(name=r[1], type=(r[2] or "").upper() or "TEXT", pk=bool(r[5]), notnull=bool(r[3])) for r in info]
            fks = [ForeignKey(r[3], r[2], r[4] or "id") for r in conn.execute(f"PRAGMA foreign_key_list({_q(name)})").fetchall()]
            try:
                n = conn.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]
            except sqlite3.Error:
                n = 0
            t = Table(name=name, kind=kind, columns=cols, fks=fks, row_count=n)
            if sample_values and n:
                for c in t.columns:
                    if c.pk or _PII_COLUMN_HINT.search(c.name) or not (c.type.startswith(("TEXT", "VARCHAR", "CHAR")) or c.type == ""):
                        continue
                    try:
                        vals = [r[0] for r in conn.execute(
                            f"SELECT DISTINCT {_q(c.name)} FROM {_q(name)} WHERE {_q(c.name)} IS NOT NULL LIMIT {config.ENUM_MAX_DISTINCT + 1}")]
                    except sqlite3.Error:
                        continue
                    if len(vals) <= config.ENUM_MAX_DISTINCT:
                        c.samples, c.enum_values = [mask_sample(v) for v in vals], True
                    else:
                        c.samples = [mask_sample(v) for v in vals[:3]]
            tables[name.lower()] = t
    finally:
        conn.close()
    return SchemaInfo(tables)


# ---------------------------------------------------------------------------
# Prompt rendering
# ---------------------------------------------------------------------------
def render(schema: SchemaInfo, table_names: list[str] | None = None, mode: str = "full",
           values_for: set[tuple[str, str]] | None = None) -> str:
    """Compact text description. mode='names' is the ungrounded baseline used in the eval ablation.
    values_for: when given, sample values are shown only for these (table, column) pairs, lowercase (agentic mode);
    categorical columns are still flagged so a reader knows sample_values would help."""
    tables = [t for t in schema.visible_tables() if table_names is None or t.name.lower() in {n.lower() for n in table_names}]
    if mode == "names":
        return "Tables: " + ", ".join(t.name for t in tables)
    out: list[str] = []
    for t in tables:
        out.append(f"TABLE {t.name} ({t.kind}, ~{t.row_count} rows)")
        fk_map = {f.column.lower(): f for f in t.fks}
        for c in t.visible_columns():
            line = f"  {c.name} {c.type}"
            if c.pk:
                line += " PK"
            if c.pii:
                line += " (personal data)"
            f = fk_map.get(c.name.lower())
            if f:
                line += f" -> {f.ref_table}.{f.ref_column}"
            if c.samples and (values_for is None or (t.name.lower(), c.name.lower()) in values_for):
                label = "values" if c.enum_values else "e.g."
                line += f"   {label}: " + " | ".join(c.samples)
            elif c.samples and c.enum_values:
                line += "   (categorical)"
            out.append(line)
        private = [c.name for c in t.columns if c.hidden]
        if private:
            out.append(f"  PRIVATE (exists, but never available to you): {', '.join(private)}")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Table selection ("schema linking")
# ---------------------------------------------------------------------------
_STOP = {"the", "a", "an", "of", "for", "in", "on", "by", "per", "each", "and", "or", "to", "how", "many", "much",
         "what", "which", "who", "show", "me", "list", "give", "with", "all", "is", "are", "was", "were", "do", "does",
         "have", "has", "had", "last", "top", "than", "that", "their", "our", "my", "we", "from", "as", "at", "it"}


def tokens(text: str) -> list[str]:
    out = []
    for w in re.split(r"[^a-z0-9]+", text.lower()):
        if not w or w in _STOP:
            continue
        if len(w) > 3 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def keyword_scores(question: str, schema: SchemaInfo, extra_text: str = "") -> dict[str, float]:
    """Lexical score per visible table: table-name hits x3, column-name hits x1, sample-value hits x1.5."""
    q = set(tokens(question + " " + extra_text))
    scores: dict[str, float] = {}
    for t in schema.visible_tables():
        s = 3.0 * len(q & set(tokens(t.name.replace("_", " "))))
        for c in t.visible_columns():
            s += 1.0 * len(q & set(tokens(c.name.replace("_", " "))))
            for v in c.samples:
                s += 1.5 * len(q & set(tokens(v)))
        if s:
            scores[t.name] = s
    return scores


def keyword_ranking(question: str, schema: SchemaInfo, extra_text: str = "") -> list[str]:
    return [n for n, _ in sorted(keyword_scores(question, schema, extra_text).items(), key=lambda kv: -kv[1])]


def fuse(keyword_ranked: list[str], vector_ranked: list[str] | None, mode: str = "keyword", k: int = 6) -> list[str]:
    """Pick the top-k table names. keyword = lexical only; vector = embeddings only; hybrid = reciprocal rank fusion
    (each list gives a table 1/(60+rank); the sums decide). Falls back to keyword when there is no vector ranking."""
    if mode == "keyword" or not vector_ranked:
        return keyword_ranked[:k]
    if mode == "vector":
        return vector_ranked[:k]
    score: dict[str, float] = {}
    for ranking in (keyword_ranked, vector_ranked):
        for i, name in enumerate(ranking):
            score[name] = score.get(name, 0.0) + 1.0 / (60 + i + 1)
    return [n for n, _ in sorted(score.items(), key=lambda kv: -kv[1])][:k]


def expand_with_links(ranked: list[str], schema: SchemaInfo) -> list[str]:
    """Add tables referenced by foreign keys of the chosen ones, and junction tables that link two chosen tables."""
    visible = schema.visible_tables()
    by_key = {t.name.lower(): t for t in visible}
    chosen = {n.lower() for n in ranked}
    for n in list(chosen):
        for f in by_key[n].fks:
            if f.ref_table.lower() in by_key:
                chosen.add(f.ref_table.lower())
    for t in visible:
        if t.name.lower() not in chosen and len({f.ref_table.lower() for f in t.fks} & chosen) >= 2:
            chosen.add(t.name.lower())
    return [by_key[n].name for n in by_key if n in chosen]


def select_tables(question: str, schema: SchemaInfo, extra_text: str = "",
                  vector_ranked: list[str] | None = None, mode: str = "keyword") -> list[str]:
    """Small schema -> everything. Large schema -> keyword and/or vector ranking + foreign-key expansion."""
    visible = schema.visible_tables()
    if len(visible) <= config.SMALL_SCHEMA_TABLES:
        return [t.name for t in visible]
    ranked = fuse(keyword_ranking(question, schema, extra_text), vector_ranked, mode, config.TOP_K_TABLES)
    if not ranked:
        ranked = [t.name for t in visible[: config.TOP_K_TABLES]]
    return expand_with_links(ranked, schema)

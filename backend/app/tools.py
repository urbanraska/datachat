"""Retrieval tools for the agentic mode (agentic RAG).

The model does not receive the whole schema up front. It receives only the table names and a handful of
tools, and decides what to look up. Every tool is a read-only function over data DataChat already holds:
the introspected schema, the glossary and the verified-query memory.

Safety properties (tested in tests/test_agent.py)
* No tool runs SQL, so the agent has no way to read or change rows directly. SQL still has to pass the
  validator and the read-only engine at the end, exactly as in the classic pipeline.
* Hidden tables and columns are invisible to every tool.
* Tool output is data, never instructions: it is length-capped, and sample values were masked at introspection.
* Repeated identical calls are refused, and the loop in pipeline.py caps the number of steps.
"""
from __future__ import annotations

import difflib
import json
from typing import Any

from . import config
from .schema import Table, render, tokens

MAX_TOOL_CHARS = 1500
MAX_TABLES_PER_SEARCH = 4

TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "list_tables",
     "description": "List every table with its row count and column names. Use only if search_schema finds nothing.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "search_schema",
     "description": "Find the tables and columns relevant to a phrase. Returns table definitions (columns, types, "
                    "foreign keys) without example values. Categorical columns are marked (categorical).",
     "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "A phrase, e.g. the user's question"}},
                    "required": ["query"]}},
    {"name": "sample_values",
     "description": "Show the stored values of one column, so you can write exact filters (spelling and case matter).",
     "parameters": {"type": "object",
                    "properties": {"table": {"type": "string", "description": "Table name"},
                                   "column": {"type": "string", "description": "Column name"}},
                    "required": ["table", "column"]}},
    {"name": "lookup_term",
     "description": "Look up the shop's own definition of a business word (for example revenue, active customer, stuck order). "
                    "Pass a word, a phrase or the whole question; every glossary entry found in it is returned.",
     "parameters": {"type": "object", "properties": {"term": {"type": "string"}}, "required": ["term"]}},
    {"name": "find_similar_questions",
     "description": "Find earlier questions that a person confirmed were answered correctly, with the SQL that was used.",
     "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}},
    {"name": "finish",
     "description": "Call when you have gathered enough context for the SQL to be written.",
     "parameters": {"type": "object", "properties": {}}},
]
TOOL_NAMES = [s["name"] for s in TOOL_SPECS]


def _cap(text: str, limit: int = MAX_TOOL_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n...[truncated]"


class ToolBox:
    """One instance per question. Remembers what the agent looked at so the final prompt can be built from it."""

    def __init__(self, ctx, question: str):
        self.ctx = ctx
        self.schema = ctx.schema
        self.question = question
        self.seen_tables: list[str] = []                     # in discovery order
        self.inspected: set[tuple[str, str]] = set()         # (table, column), lowercase
        self.terms: dict[str, str] = {}
        self.examples: list[tuple[str, str]] = []
        self._done: set[str] = set()

    # ---- dispatch ------------------------------------------------------------------------------
    def call(self, name: str, args: dict | None) -> tuple[str, str]:
        """Returns (text shown to the model, one-line summary for the trace). Never raises."""
        args = {str(k): ("" if v is None else str(v)) for k, v in (args or {}).items()}
        key = name + json.dumps(args, sort_keys=True)
        if key in self._done:
            return "You already made this exact call; use the earlier result.", "repeated call skipped"
        self._done.add(key)
        fn = getattr(self, f"_t_{name}", None) if name in TOOL_NAMES and name != "finish" else None
        if fn is None:
            return f"Unknown tool '{name}'. Available tools: {', '.join(TOOL_NAMES)}.", "unknown tool refused"
        try:
            text, summary = fn(**args)
        except TypeError:
            return f"Bad arguments for {name}: {args}.", "bad arguments"
        return _cap(text), summary

    # ---- helpers -------------------------------------------------------------------------------
    def _table(self, name: str) -> Table | None:
        want = name.strip().lower()
        return next((t for t in self.schema.visible_tables() if t.name.lower() == want), None)

    def _remember(self, name: str) -> None:
        if name not in self.seen_tables:
            self.seen_tables.append(name)

    # ---- tools ---------------------------------------------------------------------------------
    def _t_list_tables(self) -> tuple[str, str]:
        rows = [f"{t.name} (~{t.row_count} rows): " + ", ".join(c.name for c in t.visible_columns()[:12])
                for t in self.schema.visible_tables()]
        return "\n".join(rows), f"{len(rows)} tables listed"

    def _t_search_schema(self, query: str) -> tuple[str, str]:
        glossary = self.ctx.store.get_glossary(self.ctx.session_id)
        base = set(tokens(query))
        defs = " ".join(f"{k} {v}" for k, v in glossary.items() if tokens(k) and set(tokens(k)) <= base)
        q = set(tokens(query + " " + defs))      # a defined shop term also searches by its definition
        scores: dict[str, float] = {}
        for t in self.schema.visible_tables():
            s = 3.0 * len(q & set(tokens(t.name.replace("_", " "))))
            for c in t.visible_columns():
                s += 1.0 * len(q & set(tokens(c.name.replace("_", " "))))
                for v in c.samples:
                    s += 1.5 * len(q & set(tokens(v)))
            if s:
                scores[t.name] = s
        ranked = [n for n, _ in sorted(scores.items(), key=lambda kv: -kv[1])][:MAX_TABLES_PER_SEARCH]
        if not ranked:
            return "No table matched. Try list_tables.", "no match"
        by_key = {t.name.lower(): t for t in self.schema.visible_tables()}
        chosen = {n.lower() for n in ranked}
        for n in list(chosen):                               # tables referenced by foreign keys
            for f in by_key[n].fks:
                if f.ref_table.lower() in by_key:
                    chosen.add(f.ref_table.lower())
        for t in by_key.values():                            # junction tables linking two chosen tables
            if t.name.lower() not in chosen and len({f.ref_table.lower() for f in t.fks} & chosen) >= 2:
                chosen.add(t.name.lower())
        names = [by_key[n].name for n in by_key if n in chosen]
        for n in names:
            self._remember(n)
        return render(self.schema, names, "full", values_for=set()), "found " + ", ".join(names) + (" (using the shop's definitions)" if defs else "")

    def _t_sample_values(self, table: str, column: str) -> tuple[str, str]:
        t = self._table(table)
        if t is None:
            near = difflib.get_close_matches(table.lower(), [x.name.lower() for x in self.schema.visible_tables()], n=3)
            return f"No table named '{table}'." + (f" Did you mean: {', '.join(near)}?" if near else ""), "unknown table"
        c = next((c for c in t.visible_columns() if c.name.lower() == column.strip().lower()), None)
        if c is None:
            near = difflib.get_close_matches(column.lower(), [x.name.lower() for x in t.visible_columns()], n=3)
            return f"Table {t.name} has no column '{column}'." + (f" Did you mean: {', '.join(near)}?" if near else ""), "unknown column"
        self._remember(t.name)
        self.inspected.add((t.name.lower(), c.name.lower()))
        if not c.samples:
            return f"{t.name}.{c.name}: no sample values available (id, numeric, date or private column).", "no samples"
        kind = "all distinct values" if c.enum_values else "examples only, not exhaustive"
        return f"{t.name}.{c.name} ({kind}): " + " | ".join(c.samples), f"{t.name}.{c.name}: {len(c.samples)} value(s)"

    def _t_lookup_term(self, term: str) -> tuple[str, str]:
        glossary = self.ctx.store.get_glossary(self.ctx.session_id)
        qt = set(tokens(term))
        found = {k: v for k, v in glossary.items()
                 if (tokens(k) and set(tokens(k)) <= qt) or difflib.SequenceMatcher(None, k.lower(), term.strip().lower()).ratio() >= 0.8}
        if not found:
            known = ", ".join(list(glossary)[:15]) or "none defined"
            return f"No glossary entry found. Known terms: {known}.", "no definition found"
        self.terms.update(found)
        return "\n".join(f"{k}: {v}" for k, v in found.items()), "defined " + ", ".join(found)

    def _t_find_similar_questions(self, question: str) -> tuple[str, str]:
        hits = self.ctx.store.search_verified(self.ctx.session_id, question, self.schema.fingerprint(), k=3)
        if not hits:
            return "No similar verified questions yet.", "none yet"
        self.examples = hits
        return "\n".join(f"Q: {q}\nSQL: {s}" for q, s in hits), f"{len(hits)} similar question(s)"

    # ---- building the final prompt from what was gathered ----------------------------------------
    def evidence_schema_text(self) -> str:
        return render(self.schema, self.seen_tables, "full", values_for=self.inspected)

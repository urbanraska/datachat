"""Does vector search find the right tables better than keyword search?

For each gold question (eval/golden_coffee.jsonl) we ask: of the tables the trusted query needs, how many appear in
the top 4 tables that `search_schema` would return? We test three modes (keyword, vector, hybrid), two ways of asking
(plain wording, and the owner's own words), and two schema sizes (13 tables, and 13 + 120 look-alike distractors).

    python -m eval.schema_retrieval                        # offline hash embedder (no key, no database)
    python -m eval.schema_retrieval --small                # only the 13-table schema (about 150 texts to embed)
    DATACHAT_EMBEDDER=gemini GEMINI_API_KEY=... python -m eval.schema_retrieval   # real meaning-based embeddings

IMPORTANT, read before quoting numbers: the offline hash embedder matches shared word pieces, not meaning. It proves
the plumbing works. It is NOT evidence that vector search beats keyword search. Only the Gemini run can show that.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.schema import Column, SchemaInfo, Table, fuse, keyword_ranking  # noqa: E402
from app.vecsearch import MemoryIndex, get_embedder  # noqa: E402

K = 4
GOLD = [json.loads(l) for l in (ROOT / "eval" / "golden_coffee.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]

_AREAS = ["hr", "fleet", "legal", "marketing", "finance", "support", "it", "facilities", "procurement", "training"]
_THINGS = ["records", "requests", "ledger", "audit", "schedule", "assets", "tickets", "budgets", "reviews", "vendors", "invoices", "events"]


def padded(schema: SchemaInfo, n: int = 120) -> SchemaInfo:
    tables = dict(schema.tables)
    count = 0
    for a in _AREAS:
        for th in _THINGS:
            if count >= n:
                break
            name = f"{a}_{th}"
            cols = [Column(name="id", type="INTEGER", pk=True, notnull=True), Column(name=f"{th[:-1]}_name", type="TEXT", pk=False, notnull=True),
                    Column(name="status", type="TEXT", pk=False, notnull=True), Column(name="created_at", type="DATE", pk=False, notnull=True),
                    Column(name="amount", type="NUMERIC(10,2)", pk=False, notnull=False)]
            tables[name] = Table(name=name, kind="table", columns=cols, fks=[], row_count=1000)
            count += 1
    return SchemaInfo(tables=tables)


def load_schema() -> SchemaInfo:
    from app import coffee_pg
    from app.pg import introspect_pg
    return introspect_pg("pg:coffee", True, pii_columns=coffee_pg.PII_COLUMNS)


def recall(schema: SchemaInfo, index: MemoryIndex, mode: str, field: str) -> tuple[float, float]:
    hit = full = 0.0
    for q in GOLD:
        text = q[field]
        kw = keyword_ranking(text, schema, "")
        vec = index.rank_tables("s", text, schema) if mode != "keyword" else []
        top = {t.lower() for t in fuse(kw, vec, mode, K)}
        need = {t.lower() for t in q["tables"]}
        got = len(need & top) / len(need)
        hit += got
        full += got == 1.0
    n = len(GOLD)
    return hit / n, full / n


def main() -> None:
    embedder = get_embedder()
    print(f"embedder: {embedder.name}  (dim {embedder.dim})   questions: {len(GOLD)}   top {K} tables\n")
    base = load_schema()
    rows = []
    sizes = [("13 tables", base)]
    if "--small" not in sys.argv:           # --small: skip the padded schema (about 800 texts to embed; the free daily quota may not cover it)
        sizes.append(("133 tables", padded(base)))
    for size_name, schema in sizes:
        index = MemoryIndex(embedder)
        index.index_schema("s", schema)
        for field, label in (("question", "plain wording"), ("owner_words", "owner's own words")):
            for mode in ("keyword", "vector", "hybrid"):
                r, f = recall(schema, index, mode, field)
                rows.append((size_name, label, mode, r, f))
    print(f"{'schema':11s} {'how the question is asked':20s} {'mode':8s} {'table recall':>12s} {'all tables found':>17s}")
    for size_name, label, mode, r, f in rows:
        print(f"{size_name:11s} {label:20s} {mode:8s} {r:>11.0%} {f:>16.0%}")
    out = ROOT / "eval" / "schema_retrieval_results.json"
    out.write_text(json.dumps({"embedder": embedder.name, "k": K, "rows": [dict(schema=a, asked=b, mode=c, recall=round(d, 3), all_found=round(e, 3)) for a, b, c, d, e in rows]}, indent=1), encoding="utf-8")
    print(f"\nsaved {out.name}")


if __name__ == "__main__":
    main()

"""Re-score saved eval results offline (no LLM calls, no quota).

    python -m eval.rescore                         # latest *_gemini.json
    python -m eval.rescore --file a.json --file b.json   # later files override per config (merge runs)

Re-executes each saved generated SQL against the demo DB and compares it with the gold result two ways:
  strict   = exactly what run_eval used (same columns; row order enforced if gold has ORDER BY, ties allowed)
  lenient  = compare result SETS, and allow extra columns (the model may add id/email/revenue next to the
             asked-for columns). Row order is ignored; the rows themselves must still match exactly.
Both are reported side by side so the loosening is visible, never hidden.
"""
from __future__ import annotations

import argparse
import glob
import itertools
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import seed  # noqa: E402
from app.adapter import SQLiteAdapter  # noqa: E402
from eval.run_eval import load_gold, rows_equal  # noqa: E402

MAX_MODEL_COLS = 8


def _cell(v):
    return round(v, 2) if isinstance(v, float) else v


def _rowset(rows):
    return sorted(json.dumps([_cell(v) for v in r], default=str) for r in rows)


def lenient_equal(got: list, gold: list) -> bool:
    """Same rows as gold in any order, after dropping/reordering extra model columns."""
    if len(got) != len(gold):
        return False
    if not gold:
        return True
    k, m = len(gold[0]), len(got[0])
    if m < k or m > MAX_MODEL_COLS:
        return _rowset(got) == _rowset(gold) if m == k else False
    want = _rowset(gold)
    for cols in itertools.permutations(range(m), k):
        if _rowset([tuple(r[i] for i in cols) for r in got]) == want:
            return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", action="append", default=[])
    ap.add_argument("--gold", default=str(ROOT / "eval" / "golden.jsonl"))
    ap.add_argument("--glob", default="*_gemini.json")
    args = ap.parse_args()

    files = args.file or [sorted(glob.glob(str(ROOT / "eval" / "results" / args.glob)))[-1]]
    merged: dict[str, dict] = {}
    model = None
    for f in files:
        d = json.load(open(f))
        model = d.get("model") or model
        print(f"using {Path(f).name}  (model: {d.get('model')}, configs: {','.join(d['results'])})")
        for key, res in d["results"].items():
            if key not in merged:
                merged[key] = {"label": res["label"], "questions": {q["id"]: q for q in res["questions"]}}
                continue
            # per-question merge: a later run replaces an earlier one, except that an API error
            # (llm_error) never replaces a real answer. This lets a partial re-run (--ids) patch a run.
            for q in res["questions"]:
                old = merged[key]["questions"].get(q["id"])
                if old is None or not (q.get("failure_type") == "llm_error" and old.get("failure_type") != "llm_error"):
                    merged[key]["questions"][q["id"]] = q
    gold_order = [g["id"] for g in load_gold(Path(args.gold))]
    for res in merged.values():
        res["questions"] = [res["questions"][i] for i in gold_order if i in res["questions"]]

    gold = {g["id"]: g for g in load_gold(Path(args.gold))}
    tmp = Path(tempfile.mkdtemp(prefix="datachat_rescore_"))
    db = seed.build(tmp / "demo.db")
    adapter = SQLiteAdapter()
    conn = adapter.connect(db)
    gold_rows = {i: adapter.execute(conn, g["sql"], 10_000).rows for i, g in gold.items()}
    gold_ordered = {i: bool(re.search(r"\border\s+by\b", g["sql"], re.I)) for i, g in gold.items()}

    print("\n| Config | Description | strict | lenient | llm errors | n |")
    print("|---|---|---|---|---|---|")
    diffs: list[str] = []
    for key in sorted(merged):
        qs = merged[key]["questions"]
        s = l = errs = 0
        for q in qs:
            if q["status"] == "error" and q.get("failure_type") == "llm_error":
                errs += 1
            got = None
            if q["sql"]:
                try:
                    got = adapter.execute(conn, q["sql"], 10_000).rows
                except Exception:  # noqa: BLE001
                    got = None
            ok_s = got is not None and rows_equal(got, gold_rows[q["id"]], gold_ordered[q["id"]])
            ok_l = got is not None and (ok_s or lenient_equal(got, gold_rows[q["id"]]))
            s += ok_s
            l += ok_l
            if ok_l != ok_s:
                diffs.append(f"{key} {q['id']}")
        n = len(qs)
        print(f"| {key} | {merged[key]['label']} | **{100 * s / n:.0f}%** | **{100 * l / n:.0f}%** | {errs} | {n} |")
    if diffs:
        print("\nlenient-only passes (strict said wrong):", ", ".join(diffs))
    print(f"\nmodel: {model}")


if __name__ == "__main__":
    main()

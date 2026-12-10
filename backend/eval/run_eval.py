"""Execution-accuracy evaluation with ablations.

    python -m eval.run_eval --provider gemini --configs A,B,C,D,E,F
    python -m eval.run_eval --provider mock          # pipeline smoke test; NOT a measurement

Configs: A names-only baseline | B full schema | C +validate/correct | D +verified few-shot (leave-one-out) | E +glossary
         F agentic retrieval: same safety nets as E, but the model gathers its own context with tools
`--confidence` additionally samples 3 candidates per question and records (correct, nonconformity) for calibrate.py.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, seed  # noqa: E402
from app.adapter import SQLiteAdapter  # noqa: E402
from app.llm import GeminiProvider, MockProvider  # noqa: E402
from app.pipeline import Pipeline, PipelineConfig, SessionCtx  # noqa: E402
from app.schema import introspect  # noqa: E402
from app.store import Store  # noqa: E402

CONFIGS = {
    "A": ("names-only baseline", dict(grounding="names", validate=False, correct=False, fewshot=False, glossary=False)),
    "B": ("+ full schema grounding", dict(grounding="full", validate=False, correct=False, fewshot=False, glossary=False)),
    "C": ("+ validate & 1 correction", dict(grounding="full", validate=True, correct=True, fewshot=False, glossary=False)),
    "D": ("+ verified few-shot memory", dict(grounding="full", validate=True, correct=True, fewshot=True, glossary=False)),
    "E": ("+ glossary (semantic layer)", dict(grounding="full", validate=True, correct=True, fewshot=True, glossary=True)),
    "F": ("agentic retrieval (tools)", dict(grounding="full", validate=True, correct=True, fewshot=True, glossary=True, agentic=True)),
}


def rows_equal(a: list, b: list, ordered: bool) -> bool:
    """Compare two result sets.

    Unordered gold: same rows in any order. Ordered gold (it has ORDER BY): same rows in the
    same order, EXCEPT that rows tied on every numeric column may swap places. Several gold
    queries add a name tiebreak (e.g. ORDER BY products DESC, category) that the plain-English
    question never asks for, so a model that sorts only by the count is not wrong. If a result
    has no numeric column, order is compared strictly. Applies equally to every config.
    """
    def cell(v):
        return round(v, 2) if isinstance(v, float) else v

    def norm(rows):
        return [json.dumps([cell(v) for v in r], default=str) for r in rows]

    def numeric_seq(rows):
        return [tuple(cell(v) for v in r if isinstance(v, (int, float)) and not isinstance(v, bool)) for r in rows]

    na, nb = norm(a), norm(b)
    if not ordered:
        return sorted(na) == sorted(nb)
    if na == nb:
        return True
    if sorted(na) != sorted(nb):
        return False
    sa = numeric_seq(a)
    return bool(sa and sa[0]) and sa == numeric_seq(b)


def load_gold(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["gemini", "mock"], default="mock")
    ap.add_argument("--configs", default="A,B,C,D,E,F")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.0, help="seconds between questions (free-tier rate limits)")
    ap.add_argument("--confidence", action="store_true")
    ap.add_argument("--ids", default="", help="only these question ids, e.g. q06,q22 (re-run the ones that hit API errors)")
    ap.add_argument("--gold", default=str(ROOT / "eval" / "golden.jsonl"))
    args = ap.parse_args()

    provider = GeminiProvider() if args.provider == "gemini" else MockProvider()
    if args.provider == "mock":
        print("!! MOCK PROVIDER: answers come from the gold file itself. This only smoke-tests the harness; it is NOT a measurement.\n")
    gold = load_gold(Path(args.gold))
    if args.limit:
        gold = gold[: args.limit]
    if args.ids:
        wanted = {i.strip() for i in args.ids.split(",") if i.strip()}
        gold = [g for g in gold if g["id"] in wanted]
        missing = wanted - {g["id"] for g in gold}
        if missing:
            sys.exit(f"unknown question ids: {', '.join(sorted(missing))}")

    tmp = Path(tempfile.mkdtemp(prefix="datachat_eval_"))
    db = seed.build(tmp / "demo.db")
    schema = introspect(db)
    adapter = SQLiteAdapter()
    conn = adapter.connect(db)
    gold_rows = {g["id"]: adapter.execute(conn, g["sql"], 10_000).rows for g in gold}
    gold_ordered = {g["id"]: bool(re.search(r"\border\s+by\b", g["sql"], re.I)) for g in gold}

    pipeline = Pipeline(provider)
    results: dict[str, dict] = {}
    calibration: list[dict] = []

    for key in [c.strip().upper() for c in args.configs.split(",")]:
        label, flags = CONFIGS[key]
        store = Store(tmp / f"app_{key}.db")
        sid = store.create_session("demo", db, "eval")
        if flags["glossary"]:
            store.set_glossary(sid, seed.DEMO_GLOSSARY)
        if flags["fewshot"]:   # leave-one-out memory: every OTHER gold query is a "verified" example
            for g in gold:
                store.add_verified(sid, g["question"], g["sql"], schema.fingerprint())
        ctx = SessionCtx(sid, "demo", db, schema, store)
        cfg_kwargs = dict(flags)
        if args.confidence and key == "E":
            cfg_kwargs["confidence_n"] = 3
        print(f"\nConfig {key}: {label}  ({len(gold)} questions)", flush=True)
        per_q, correct_n, started = [], 0, time.time()
        by_diff: dict[str, list[int]] = {}
        for g in gold:
            if flags["fewshot"]:
                with store._c() as c:
                    c.execute("DELETE FROM verified WHERE session=? AND question=?", (sid, g["question"]))
            res = None
            for ev in pipeline.run(ctx, g["question"], PipelineConfig(**cfg_kwargs)):
                if ev["type"] == "result":
                    res = ev
            ok = bool(res and res["status"] in ("ok", "low_confidence") and rows_equal(res["rows"], gold_rows[g["id"]], gold_ordered[g["id"]]))
            correct_n += ok
            print(f"  [{key}] {len(per_q) + 1:>2}/{len(gold)} {g['id']:<8} {'correct' if ok else 'WRONG  '}  "
                  f"{(res or {}).get('latency_ms', 0):>6} ms  status={(res or {}).get('status', 'none')}"
                  f"  tools={((res or {}).get('agent') or {}).get('steps', 0)}", flush=True)
            by_diff.setdefault(g["difficulty"], []).append(int(ok))
            per_q.append({"id": g["id"], "difficulty": g["difficulty"], "correct": ok, "status": res["status"] if res else "none",
                          "rounds": res["rounds"] if res else 0, "failure_type": res["failure_type"] if res else None,
                          "latency_ms": res["latency_ms"] if res else 0, "tokens": res["tokens"] if res else {}, "sql": res["sql"] if res else "",
                          "tool_calls": (res.get("agent") or {}).get("steps", 0) if res else 0,
                          "agent_fallback": bool((res.get("agent") or {}).get("fallback")) if res else False})
            if args.confidence and key == "E" and res and res.get("confidence"):
                calibration.append({"id": g["id"], "correct": ok, "nonconformity": res["confidence"]["nonconformity"]})
            if flags["fewshot"]:
                store.add_verified(sid, g["question"], g["sql"], schema.fingerprint())
            if args.sleep:
                time.sleep(args.sleep)
        corrected = [q for q in per_q if q["rounds"] > 0]
        results[key] = {
            "label": label, "n": len(gold), "accuracy": correct_n / len(gold),
            "by_difficulty": {d: sum(v) / len(v) for d, v in by_diff.items()},
            "executed_ok": sum(q["status"] in ("ok", "low_confidence") for q in per_q) / len(gold),
            "correction_triggered": len(corrected),
            "correction_success": (sum(q["correct"] for q in corrected) / len(corrected)) if corrected else None,
            "mean_latency_ms": sum(q["latency_ms"] for q in per_q) / len(per_q),
            "mean_tokens_in": sum(q["tokens"].get("in", 0) for q in per_q) / len(per_q),
            "mean_tokens_out": sum(q["tokens"].get("out", 0) for q in per_q) / len(per_q),
            "mean_tool_calls": sum(q["tool_calls"] for q in per_q) / len(per_q),
            "agent_fallbacks": sum(q["agent_fallback"] for q in per_q),
            "failure_types": {}, "questions": per_q, "wall_s": round(time.time() - started, 1),
        }
        for q in per_q:
            if q["failure_type"]:
                results[key]["failure_types"][q["failure_type"]] = results[key]["failure_types"].get(q["failure_type"], 0) + 1

    out = {"provider": args.provider, "model": getattr(provider, "model", None), "n": len(gold),
           "measurement": args.provider != "mock", "results": results, "calibration": calibration}
    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}_{args.provider}.json"
    path.write_text(json.dumps(out, indent=1))

    print(f"| Config | Description | Exec. accuracy | easy | medium | hard | executed | corrections (ok) | mean latency | tokens in/out | tool calls/q |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for k, r in results.items():
        d = r["by_difficulty"]
        pct = lambda x: "-" if x is None else f"{100 * x:.0f}%"
        corr = f"{r['correction_triggered']} ({pct(r['correction_success'])})" if r["correction_triggered"] else "0"
        print(f"| {k} | {r['label']} | **{pct(r['accuracy'])}** | {pct(d.get('easy'))} | {pct(d.get('medium'))} | {pct(d.get('hard'))} | "
              f"{pct(r['executed_ok'])} | {corr} | {r['mean_latency_ms']:.0f} ms | {r['mean_tokens_in']:.0f}/{r['mean_tokens_out']:.0f} | "
              f"{r['mean_tool_calls']:.1f} |")
    print(f"\nSaved {path.relative_to(ROOT)}{'' if out['measurement'] else '  (mock run - not a measurement)'}")


if __name__ == "__main__":
    main()

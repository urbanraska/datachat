"""Does the reviewer catch answers that look fine but are wrong?

Each case is a question, the SQL a careless model might write, and the correct SQL. Every "bad" SQL passes the
validator (it is a valid read-only SELECT on real columns), so the guards cannot catch it. The reviewer is the
only thing that can. We run both versions on the coffee database and ask the reviewer about each:

    bad SQL  -> we want "revise"     (caught)
    good SQL -> we want "approve"    (no false alarm)

    python -m eval.review_traps              # real Gemini through ADK (needs GEMINI_API_KEY; about 2 calls per SQL)
    python -m eval.review_traps --check      # no model: only proves each bad SQL passes the validator and gives a
                                               different answer from the good one

A model gives a second opinion, not a proof. Read the numbers as "on these cases", never as a general accuracy.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import coffee_pg, config  # noqa: E402
from app import reviewer as rv  # noqa: E402
from app.adapter import QueryRefused  # noqa: E402
from app.pg import PostgresAdapter, introspect_pg  # noqa: E402
from app.schema import render  # noqa: E402
from app.validate import validate  # noqa: E402

PAID = "('paid','shipped','delivered')"
CASES = [
    {"id": "t01", "q": "What was our total revenue?", "terms": ["revenue"],
     "bad": "SELECT SUM(amount) AS revenue FROM payments",
     "good": "SELECT SUM(amount) AS revenue FROM payments WHERE status = 'completed'",
     "why": "counts refunded and failed payments"},
    {"id": "t02", "q": "How many units did we sell?", "terms": ["units sold"],
     "bad": "SELECT SUM(quantity) AS units_sold FROM order_items",
     "good": f"SELECT SUM(oi.quantity) AS units_sold FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.status IN {PAID}",
     "why": "ignores the order-status rule in the definition"},
    {"id": "t03", "q": "How many active subscriptions do we have?", "terms": ["active subscription"],
     "bad": "SELECT COUNT(*) AS active_subscriptions FROM subscriptions",
     "good": "SELECT COUNT(*) AS active_subscriptions FROM subscriptions WHERE status = 'active'",
     "why": "counts paused and cancelled plans"},
    {"id": "t04", "q": "How many repeat customers do we have?", "terms": ["repeat customer"],
     "bad": "SELECT COUNT(*) AS repeat_customers FROM (SELECT customer_id FROM orders GROUP BY customer_id HAVING COUNT(*) >= 2) x",
     "good": f"SELECT COUNT(*) AS repeat_customers FROM (SELECT customer_id FROM orders WHERE status IN {PAID} GROUP BY customer_id HAVING COUNT(*) >= 2) x",
     "why": "counts orders of every status"},
    {"id": "t05", "q": "What was our cafe revenue?", "terms": ["cafe revenue"],
     "bad": "SELECT SUM(amount) AS cafe_revenue FROM payments WHERE status = 'completed'",
     "good": "SELECT SUM(revenue) AS cafe_revenue FROM cafe_sales",
     "why": "uses online payments instead of the till sales table"},
    {"id": "t06", "q": "What is our roast loss percent?", "terms": ["roast loss"],
     "bad": "SELECT AVG(100.0 * (green_kg - roasted_kg) / green_kg) AS roast_loss_pct FROM roast_batches",
     "good": "SELECT 100.0 * (SUM(green_kg) - SUM(roasted_kg)) / SUM(green_kg) AS roast_loss_pct FROM roast_batches",
     "why": "averages per-batch percentages; the definition says compute it from sums"},
    {"id": "t07", "q": "How many stuck orders are there?", "terms": ["stuck order"],
     "bad": "SELECT COUNT(*) AS stuck_orders FROM orders WHERE status = 'pending'",
     "good": "SELECT COUNT(*) AS stuck_orders FROM orders WHERE status = 'paid' AND created_at < DATE '2026-11-30' - 3",
     "why": "wrong status and no age rule"},
    {"id": "t08", "q": "How much revenue did we make in November 2026?", "terms": ["revenue"],
     "bad": "SELECT SUM(amount) AS revenue FROM payments WHERE status = 'completed'",
     "good": "SELECT SUM(amount) AS revenue FROM payments WHERE status = 'completed' AND paid_at >= DATE '2026-11-01' AND paid_at < DATE '2026-12-01'",
     "why": "forgot the month filter"},
    # controls: correct answers that need no definition. These must NOT be flagged.
    {"id": "g01", "q": "How many customers are in each segment?", "terms": [], "bad": None,
     "good": "SELECT segment, COUNT(*) AS customers FROM customers GROUP BY segment ORDER BY customers DESC, segment"},
    {"id": "g02", "q": "What are our five most expensive products?", "terms": [], "bad": None,
     "good": "SELECT name, price FROM products ORDER BY price DESC, name LIMIT 5"},
    {"id": "g03", "q": "How many roast batches did we run in November 2026?", "terms": [], "bad": None,
     "good": "SELECT COUNT(*) AS batches FROM roast_batches WHERE roasted_on >= DATE '2026-11-01' AND roasted_on < DATE '2026-12-01'"},
]


def run_sql(adapter, schema, sql: str):
    v = validate(sql, schema, "postgres")
    if not v.ok:
        return None, f"validator: {v.error_text}"
    conn = adapter.connect("pg:coffee", schema.hidden_tables(), schema.hidden_columns())
    try:
        return adapter.execute(conn, v.sql, 200), ""
    except QueryRefused as e:
        return None, str(e)
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="no model calls")
    ap.add_argument("--only", default="", help="comma-separated case ids, for example t03,t04,t06")
    ap.add_argument("--model", default="", help="reviewer model (default: DATACHAT_REVIEWER_MODEL or GEMINI_MODEL)")
    args = ap.parse_args()

    schema = introspect_pg("pg:coffee", True, pii_columns=coffee_pg.PII_COLUMNS)
    adapter = PostgresAdapter()
    schema_text = render(schema, [t.name for t in schema.visible_tables()], "full")
    reviewer = None if args.check else rv.AdkReviewer(model=args.model or None, retries=3, backoff_s=6.0)
    if reviewer and not config.GEMINI_API_KEY:
        print("No GEMINI_API_KEY set. Put it in backend/.env, or run with --check.")
        return 2

    caught = false_alarm = bad_n = good_n = skipped = 0
    rows = []
    interrupted = False
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    for c in CASES:
        if interrupted:
            break
        if only and c["id"] not in only:
            continue
        glossary = {k: v for k, v in coffee_pg.COFFEE_GLOSSARY.items() if k in c["terms"]}
        for kind in ("bad", "good"):
            sql = c.get(kind)
            if not sql:
                continue
            res, err = run_sql(adapter, schema, sql)
            if res is None:
                rows.append((c["id"], kind, "SQL FAILED", err[:90]))
                continue
            first = res.rows[0] if res.rows else []
            if args.check:
                rows.append((c["id"], kind, "ran", f"first row {first[:3]}"))
                continue
            inp = rv.ReviewInput(question=c["q"], sql=sql, dialect="postgres", schema_text=schema_text, glossary=glossary,
                                 columns=res.columns, rows=res.rows, truncated=res.truncated)
            print(f"  asking the reviewer about {c['id']} ({kind}) ...", flush=True)
            try:
                out = reviewer.review(inp)
            except KeyboardInterrupt:
                print("\nStopped by you. Partial results below.")
                interrupted = True
                break
            except Exception as e:   # noqa: BLE001
                skipped += 1
                msg = "Gemini is busy (503), gave up after retries" if "503" in str(e) or "UNAVAILABLE" in str(e) else f"{type(e).__name__}: {str(e)[:70]}"
                rows.append((c["id"], kind, "REVIEWER ERROR", msg))
                print(f"    error: {msg}", flush=True)
                continue
            v = out.verdict.verdict
            print(f"    {v} in {out.ms / 1000:.1f}s", flush=True)
            if kind == "bad":
                bad_n += 1
                caught += v == "revise"
            else:
                good_n += 1
                false_alarm += v == "revise"
            ok = (kind == "bad") == (v == "revise")
            rows.append((c["id"], kind, f"{v}{'' if ok else '   <-- WRONG'}", "; ".join(out.verdict.issues)[:90]))
            if not ok:
                print(f"    audit for {c['id']} ({kind}):\n      " + out.audit.replace("\n", "\n      "), flush=True)

    print(f"{'case':5} {'sql':5} {'result':22} detail")
    for r in rows:
        print(f"{r[0]:5} {r[1]:5} {r[2]:22} {r[3]}")
    if not args.check:
        print(f"\ncaught {caught}/{bad_n} bad answers; false alarms on {false_alarm}/{good_n} good answers; reviewer errors {skipped}")
        Path(ROOT / "eval" / "review_traps_results.json").write_text(
            json.dumps({"model": args.model or config.REVIEWER_MODEL or config.GEMINI_MODEL, "caught": caught, "bad": bad_n,
                        "false_alarms": false_alarm, "good": good_n, "errors": skipped}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

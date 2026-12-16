"""Builds eval/golden_coffee.jsonl: 25 hand-written questions on the Postgres coffee-shop database, each with
a trusted query. Every query is run against the real database and must return at least one row.

    python -m eval.make_golden_coffee           (needs the coffee database to be seeded; see docs/LAB.md)

Each row has `question` (plain wording) and `owner_words` (how a shop owner might say it, with different
vocabulary: used by eval/schema_retrieval.py to test meaning-based search). `tags` marks the traps worth testing,
for example `fan-out`: joining one order to many items AND many payments multiplies rows, so sums double-count.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from app.pg import PostgresAdapter  # noqa: E402

PAID = "('paid','shipped','delivered')"

Q = [
 # ---- easy ------------------------------------------------------------------------------------------------
 dict(question="How many customers are there?", owner_words="How many people have we got on our books?", difficulty="easy", tags=["count"],
      sql="SELECT COUNT(*) AS customers FROM customers"),
 dict(question="How many customers are in each segment?", owner_words="How many retail, subscription and wholesale buyers do we have?", difficulty="easy", tags=["group"],
      sql="SELECT segment, COUNT(*) AS customers FROM customers GROUP BY segment ORDER BY customers DESC, segment",
      chart={"type": "bar", "x": "segment", "y": "customers"}),
 dict(question="How many suppliers do we buy green coffee from?", owner_words="How many growers and importers supply us?", difficulty="easy", tags=["count"],
      sql="SELECT COUNT(*) AS suppliers FROM suppliers"),
 dict(question="What are our five most expensive products?", owner_words="What are the priciest things we sell?", difficulty="easy", tags=["topn"],
      sql="SELECT name, price FROM products ORDER BY price DESC, name LIMIT 5"),
 dict(question="How many roast batches did we run in November 2026?", owner_words="How many times did we fire up the roaster this month?", difficulty="easy", tags=["count", "date"],
      sql="SELECT COUNT(*) AS batches FROM roast_batches WHERE roasted_on >= DATE '2026-11-01' AND roasted_on < DATE '2026-12-01'"),
 dict(question="How many active subscriptions are there?", owner_words="How many people are on a coffee plan right now?", difficulty="easy", tags=["count", "glossary"],
      needs_glossary=True, sql="SELECT COUNT(*) AS active_subscriptions FROM subscriptions WHERE status = 'active'"),
 dict(question="What was our total revenue?", owner_words="How much money have we taken from online orders?", difficulty="easy", tags=["sum", "glossary"],
      needs_glossary=True, sql="SELECT ROUND(SUM(amount), 2) AS revenue FROM payments WHERE status = 'completed'"),
 # ---- medium ----------------------------------------------------------------------------------------------
 dict(question="What is the sales value by product category for delivered orders?", owner_words="Where does our delivered-order money come from: single origins, blends, decaf or gear?", difficulty="medium", tags=["join", "group"],
      sql="SELECT p.category, ROUND(SUM(oi.quantity * oi.unit_price), 2) AS sales FROM order_items oi JOIN orders o ON o.id = oi.order_id "
          "JOIN products p ON p.id = oi.product_id WHERE o.status = 'delivered' GROUP BY p.category ORDER BY sales DESC, p.category",
      chart={"type": "bar", "x": "category", "y": "sales"}),
 dict(question="Which five products sold the most units?", owner_words="What are our top five sellers by number sold?", difficulty="medium", tags=["join", "topn"],
      sql="SELECT p.name, SUM(oi.quantity) AS units FROM order_items oi JOIN products p ON p.id = oi.product_id JOIN orders o ON o.id = oi.order_id "
          "WHERE o.status NOT IN ('cancelled','refunded') GROUP BY p.name ORDER BY units DESC, p.name LIMIT 5"),
 dict(question="What is the average order value by customer segment?", owner_words="Which kind of customer spends the most per order?", difficulty="medium", tags=["join", "avg"],
      assumptions=["Only orders with status paid, shipped or delivered"],
      sql=f"SELECT c.segment, ROUND(AVG(o.total), 2) AS avg_order_value FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.status IN {PAID} "
          "GROUP BY c.segment ORDER BY avg_order_value DESC, c.segment"),
 dict(question="How do customers like their beans ground?", owner_words="Whole bean, espresso, filter or coarse: what do people pick for their bags?", difficulty="medium", tags=["group"],
      sql="SELECT grind, COUNT(*) AS order_lines FROM order_items WHERE grind IS NOT NULL GROUP BY grind ORDER BY order_lines DESC, grind",
      chart={"type": "bar", "x": "grind", "y": "order_lines"}),
 dict(question="How many kilos have we roasted and what is the roast loss by roast level?", owner_words="How much weight do we lose in the roaster for light, medium and dark?", difficulty="medium", tags=["glossary", "group"],
      needs_glossary=True,
      sql="SELECT roast_level, ROUND(SUM(roasted_kg), 1) AS roasted_kg, ROUND(100 * (SUM(green_kg) - SUM(roasted_kg)) / SUM(green_kg), 1) AS roast_loss_pct "
          "FROM roast_batches GROUP BY roast_level ORDER BY roast_level"),
 dict(question="Which supplier have we bought the most green coffee from, in kilos?", owner_words="Who is our biggest green coffee supplier?", difficulty="medium", tags=["join", "topn"],
      sql="SELECT s.name, SUM(g.kg_purchased) AS kg FROM green_lots g JOIN suppliers s ON s.id = g.supplier_id GROUP BY s.name ORDER BY kg DESC, s.name LIMIT 1"),
 dict(question="What is our cafe revenue by month this year?", owner_words="How is the cafe doing month by month this year?", difficulty="medium", tags=["date", "glossary"],
      needs_glossary=True,
      sql="SELECT to_char(date_trunc('month', sold_on), 'YYYY-MM') AS month, ROUND(SUM(revenue), 2) AS cafe_revenue FROM cafe_sales "
          "WHERE sold_on >= DATE '2026-01-01' GROUP BY 1 ORDER BY 1", chart={"type": "line", "x": "month", "y": "cafe_revenue"}),
 dict(question="Which hour of the day is the cafe busiest on weekdays?", owner_words="When is the cafe at its busiest on a weekday?", difficulty="medium", tags=["date", "topn"],
      sql="SELECT sold_hour, SUM(quantity) AS items FROM cafe_sales WHERE EXTRACT(isodow FROM sold_on) BETWEEN 1 AND 5 GROUP BY sold_hour ORDER BY items DESC, sold_hour LIMIT 1"),
 dict(question="How much oat milk did we waste in November 2026, in litres?", owner_words="How much oat milk went down the drain in November?", difficulty="medium", tags=["sum", "date"],
      sql="SELECT ROUND(SUM(quantity), 1) AS litres FROM cafe_waste WHERE item = 'oat milk' AND wasted_on >= DATE '2026-11-01' AND wasted_on < DATE '2026-12-01'"),
 dict(question="Which three coffee origins have the most roast batches?", owner_words="Which countries do we roast the most often?", difficulty="medium", tags=["join", "topn"],
      sql="SELECT p.origin, COUNT(*) AS batches FROM roast_batches rb JOIN products p ON p.id = rb.product_id GROUP BY p.origin ORDER BY batches DESC, p.origin LIMIT 3"),
 # ---- hard ------------------------------------------------------------------------------------------------
 dict(question="How many lapsed subscribers do we have?", owner_words="How many of our subscribers have gone quiet for six weeks?", difficulty="hard", tags=["glossary", "date", "left-join"],
      needs_glossary=True,
      sql=f"SELECT COUNT(*) AS lapsed_subscribers FROM (SELECT c.id FROM customers c LEFT JOIN orders o ON o.customer_id = c.id AND o.status IN {PAID} "
          "AND o.created_at > DATE '2026-11-30' - 42 WHERE c.segment = 'subscriber' GROUP BY c.id HAVING COUNT(o.id) = 0) x"),
 dict(question="What is the average number of days between roasting and shipping, by roast level?", owner_words="How fresh are the bags when they leave us: light, medium and dark?", difficulty="hard", tags=["join", "date"],
      sql="SELECT rb.roast_level, ROUND(AVG(s.shipped_at - rb.roasted_on), 1) AS avg_days FROM order_items oi JOIN roast_batches rb ON rb.id = oi.batch_id "
          "JOIN shipments s ON s.order_id = oi.order_id GROUP BY rb.roast_level ORDER BY rb.roast_level"),
 dict(question="How many stale bags have we shipped?", owner_words="How many bags went out past our freshness limit?", difficulty="hard", tags=["glossary", "join", "date"],
      needs_glossary=True,
      sql="SELECT COUNT(*) AS stale_bags FROM order_items oi JOIN roast_batches rb ON rb.id = oi.batch_id JOIN shipments s ON s.order_id = oi.order_id "
          "WHERE s.shipped_at - rb.roasted_on > 14"),
 dict(question="For each customer segment, show revenue and the number of units sold.", owner_words="Per kind of customer, how much did we earn and how many items did we sell?", difficulty="hard", tags=["glossary", "fan-out"],
      needs_glossary=True, assumptions=["Units = quantity on order lines of paid, shipped or delivered orders"],
      sql="WITH rev AS (SELECT o.customer_id, SUM(p.amount) AS revenue FROM payments p JOIN orders o ON o.id = p.order_id WHERE p.status = 'completed' GROUP BY o.customer_id), "
          f"units AS (SELECT o.customer_id, SUM(oi.quantity) AS units FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.status IN {PAID} GROUP BY o.customer_id) "
          "SELECT c.segment, ROUND(SUM(COALESCE(rev.revenue, 0)), 2) AS revenue, SUM(COALESCE(units.units, 0)) AS units FROM customers c "
          "LEFT JOIN rev ON rev.customer_id = c.id LEFT JOIN units ON units.customer_id = c.id GROUP BY c.segment ORDER BY revenue DESC, c.segment"),
 dict(question="Who are our top five customers by revenue, with their segment?", owner_words="Who are our best customers?", difficulty="hard", tags=["glossary", "join", "topn"],
      needs_glossary=True,
      sql="SELECT c.name, c.segment, ROUND(SUM(p.amount), 2) AS revenue FROM payments p JOIN orders o ON o.id = p.order_id JOIN customers c ON c.id = o.customer_id "
          "WHERE p.status = 'completed' GROUP BY c.id, c.name, c.segment ORDER BY revenue DESC, c.name LIMIT 5"),
 dict(question="Which product and grind combinations are most common among active subscriptions?", owner_words="What are people on a plan actually getting each time?", difficulty="hard", tags=["join", "glossary", "topn"],
      needs_glossary=True,
      sql="SELECT p.name, s.grind, COUNT(*) AS subscriptions FROM subscriptions s JOIN products p ON p.id = s.product_id WHERE s.status = 'active' "
          "GROUP BY p.name, s.grind ORDER BY subscriptions DESC, p.name, s.grind LIMIT 5"),
 dict(question="What is our online revenue by month in 2026?", owner_words="How are online sales trending this year?", difficulty="hard", tags=["glossary", "date"],
      needs_glossary=True,
      sql="SELECT to_char(date_trunc('month', paid_at), 'YYYY-MM') AS month, ROUND(SUM(amount), 2) AS revenue FROM payments "
          "WHERE status = 'completed' AND paid_at >= DATE '2026-01-01' GROUP BY 1 ORDER BY 1", chart={"type": "line", "x": "month", "y": "revenue"}),
 dict(question="What does green coffee cost per roasted kilo for each single origin country?", owner_words="What does a kilo of roasted coffee really cost us, by country?", difficulty="hard", tags=["join", "math"],
      sql="SELECT p.origin, ROUND(SUM(rb.green_kg * g.price_per_kg) / SUM(rb.roasted_kg), 2) AS cost_per_roasted_kg FROM roast_batches rb "
          "JOIN green_lots g ON g.id = rb.lot_id JOIN products p ON p.id = rb.product_id WHERE p.origin <> 'Blend' GROUP BY p.origin "
          "ORDER BY cost_per_roasted_kg DESC, p.origin"),
]


def tables_of(sql: str) -> list[str]:
    tree = sqlglot.parse_one(sql, dialect="postgres")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return sorted({t.name for t in tree.find_all(exp.Table) if t.name.lower() not in ctes})


def main() -> None:
    adapter = PostgresAdapter()
    conn = adapter.connect("pg:coffee")
    out = []
    for i, q in enumerate(Q, 1):
        res = adapter.execute(conn, q["sql"])
        if not res.rows:
            raise SystemExit(f"q{i:02d} returned no rows: {q['question']}")
        out.append({"id": f"c{i:02d}", "question": q["question"], "owner_words": q["owner_words"], "sql": q["sql"],
                    "difficulty": q["difficulty"], "tags": q["tags"], "chart": q.get("chart"), "explanation": None,
                    "assumptions": q.get("assumptions", []), "needs_glossary": q.get("needs_glossary", False),
                    "tables": tables_of(q["sql"]), "dialect": "postgres"})
        print(f"c{i:02d} {q['difficulty']:6s} {len(res.rows):>3} row(s)  {q['question'][:70]}")
    conn.close()
    (ROOT / "eval" / "golden_coffee.jsonl").write_text("\n".join(json.dumps(r) for r in out) + "\n", encoding="utf-8")
    counts = {d: sum(1 for r in out if r["difficulty"] == d) for d in ("easy", "medium", "hard")}
    print(f"\nwrote {len(out)} questions {counts}")


if __name__ == "__main__":
    main()

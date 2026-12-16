"""The Postgres coffee-shop dataset: Ember Lane Coffee, the café AND the roastery.

It extends the 7 tables of the SQLite demo (seed.py, copied across so both demos tell the same story) with the parts
of the business a roaster needs: green-coffee suppliers and lots, roast batches, custom grinds per order line, café
till sales, waste and subscriptions. All names, people and numbers are invented.

    python -m app.coffee_pg seed        # needs docker compose up (see docs/LAB.md); connects as datachat_owner

What the seeder does, in order: create tables (typed: DATE, NUMERIC, FKs, CHECKs) -> load data -> ANALYZE ->
grant the read-only role exactly what it may see. Column-level privileges hide `suppliers.bank_iban`, so the engine
itself refuses to return it, whatever SQL the model writes.
"""
from __future__ import annotations

import random
import sqlite3
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import psycopg

from . import config, seed
from .seed import ANCHOR

# Columns that hold personal data: no sample values are ever read for them, so they cannot reach a prompt.
PII_COLUMNS = {("customers", "name"), ("customers", "email"), ("suppliers", "contact_email")}

# What the shop means by its own words. Applied by the glossary tool / prompt, exactly as written.
COFFEE_GLOSSARY = {
    "revenue": "Sum of payments.amount where payments.status = 'completed' (refunded and failed payments are NOT revenue).",
    "repeat customer": "A customer with at least two orders whose status is 'paid', 'shipped' or 'delivered'.",
    "regulars": "Same as repeat customer.",
    "stuck order": "An order with status 'paid' (money received, not shipped) created more than 3 days before 2026-11-30.",
    "lapsed subscriber": "A customer in segment 'subscriber' with no order of status 'paid', 'shipped' or 'delivered' in the 42 days up to 2026-11-30.",
    "stale bag": "An order line (order_items) shipped more than 14 days after its roast batch was roasted: shipments.shipped_at - roast_batches.roasted_on > 14, via order_items.batch_id.",
    "roast loss": "Percent of green weight lost in the roaster: 100 * (green_kg - roasted_kg) / green_kg, from roast_batches. Compute it from SUMs, not an average of per-batch percentages.",
    "active subscription": "A row in subscriptions with status = 'active'.",
    "units sold": "Sum of order_items.quantity for orders with status 'paid', 'shipped' or 'delivered'.",
    "cafe revenue": "Sum of cafe_sales.revenue (till sales in the café; separate from online bean orders).",
}

DDL = """
DROP TABLE IF EXISTS cafe_waste, cafe_sales, subscriptions, shipments, payments, order_items, orders, roast_batches,
                     green_lots, suppliers, discount_codes, products, customers CASCADE;

CREATE TABLE customers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  segment TEXT NOT NULL CHECK (segment IN ('retail','subscriber','wholesale')),
  city TEXT NOT NULL,
  country TEXT NOT NULL,
  signup_date DATE NOT NULL
);
CREATE TABLE products (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('Single Origin','Blend','Decaf','Gear')),
  origin TEXT NOT NULL,
  roast TEXT NOT NULL CHECK (roast IN ('light','medium','dark','none')),
  size_g INTEGER NOT NULL,
  price NUMERIC(8,2) NOT NULL,
  stock INTEGER NOT NULL
);
CREATE TABLE discount_codes (
  code TEXT PRIMARY KEY,
  percent_off INTEGER NOT NULL,
  valid_until DATE NOT NULL
);
CREATE TABLE suppliers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  country TEXT NOT NULL,
  contact_email TEXT NOT NULL,
  bank_iban TEXT NOT NULL
);
CREATE TABLE green_lots (
  id INTEGER PRIMARY KEY,
  supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
  origin TEXT NOT NULL,
  kg_purchased NUMERIC(8,1) NOT NULL,
  price_per_kg NUMERIC(6,2) NOT NULL,
  received_on DATE NOT NULL
);
CREATE TABLE roast_batches (
  id INTEGER PRIMARY KEY,
  lot_id INTEGER NOT NULL REFERENCES green_lots(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  roasted_on DATE NOT NULL,
  green_kg NUMERIC(6,2) NOT NULL,
  roasted_kg NUMERIC(6,2) NOT NULL,
  roast_level TEXT NOT NULL CHECK (roast_level IN ('light','medium','dark'))
);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  status TEXT NOT NULL CHECK (status IN ('pending','paid','shipped','delivered','cancelled','refunded')),
  created_at DATE NOT NULL,
  total NUMERIC(10,2) NOT NULL,
  discount_code TEXT REFERENCES discount_codes(code)
);
CREATE TABLE order_items (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  quantity INTEGER NOT NULL,
  unit_price NUMERIC(8,2) NOT NULL,
  grind TEXT CHECK (grind IN ('whole_bean','espresso','filter','coarse')),
  batch_id INTEGER REFERENCES roast_batches(id)
);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  amount NUMERIC(10,2) NOT NULL,
  method TEXT NOT NULL CHECK (method IN ('card','paypal','bank_transfer')),
  status TEXT NOT NULL CHECK (status IN ('completed','failed','refunded')),
  paid_at DATE NOT NULL
);
CREATE TABLE shipments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  carrier TEXT NOT NULL CHECK (carrier IN ('UPS','USPS','DHL')),
  shipped_at DATE NOT NULL,
  delivered_at DATE
);
CREATE TABLE subscriptions (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  grind TEXT NOT NULL CHECK (grind IN ('whole_bean','espresso','filter','coarse')),
  frequency_days INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active','paused','cancelled')),
  started_on DATE NOT NULL,
  next_ship DATE
);
CREATE TABLE cafe_sales (
  id INTEGER PRIMARY KEY,
  sold_on DATE NOT NULL,
  sold_hour INTEGER NOT NULL CHECK (sold_hour BETWEEN 0 AND 23),
  item TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('espresso','filter','milk_drink','pastry')),
  quantity INTEGER NOT NULL,
  revenue NUMERIC(8,2) NOT NULL
);
CREATE TABLE cafe_waste (
  id INTEGER PRIMARY KEY,
  wasted_on DATE NOT NULL,
  item TEXT NOT NULL,
  quantity NUMERIC(6,2) NOT NULL,
  unit TEXT NOT NULL CHECK (unit IN ('litre','piece')),
  reason TEXT NOT NULL CHECK (reason IN ('expired','spilled','returned','overproduced'))
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_batch ON order_items(batch_id);
CREATE INDEX idx_payments_order ON payments(order_id);
CREATE INDEX idx_shipments_order ON shipments(order_id);
CREATE INDEX idx_batches_product ON roast_batches(product_id, roasted_on);
CREATE INDEX idx_cafe_sales_day ON cafe_sales(sold_on);
"""

GRANTS = """
GRANT SELECT ON ALL TABLES IN SCHEMA public TO datachat_ro;
REVOKE SELECT ON suppliers FROM datachat_ro;
GRANT SELECT (id, name, country, contact_email) ON suppliers TO datachat_ro;   -- bank_iban stays private: the ENGINE refuses it
"""

SUPPLIERS = [("Highland Green Importers", "Ethiopia"), ("Kenya Estate Coffee Co", "Kenya"), ("Andes Origin Trading", "Colombia"),
             ("Santos Export House", "Brazil"), ("Antigua Cooperative", "Guatemala"), ("Sumatra Bean Traders", "Indonesia"),
             ("Rift Valley Exporters", "Rwanda"), ("Tarrazu Growers Union", "Costa Rica")]
GRINDS = ["whole_bean"] * 9 + ["filter"] * 5 + ["espresso"] * 4 + ["coarse"] * 2
CAFE_ITEMS = [("espresso", "espresso", 3.00), ("flat white", "milk_drink", 4.20), ("cappuccino", "milk_drink", 4.00),
              ("oat latte", "milk_drink", 4.60), ("iced latte", "milk_drink", 4.80), ("filter coffee", "filter", 3.20),
              ("croissant", "pastry", 3.50), ("banana bread", "pastry", 3.20)]
WASTE_ITEMS = [("whole milk", "litre"), ("oat milk", "litre"), ("croissant", "piece"), ("banana bread", "piece")]


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _copy_core_from_sqlite(rng: random.Random) -> dict[str, list[tuple]]:
    """Build the 7 SQLite demo tables (same seed, same story) and read them back with proper date objects."""
    with tempfile.TemporaryDirectory() as tmp:
        path = seed.build(Path(tmp) / "core.db")
        con = sqlite3.connect(path)
        data = {t: con.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
                for t in ("customers", "products", "discount_codes", "orders", "order_items", "payments", "shipments")}
        con.close()
    data["customers"] = [(i, n, e, s, c, k, _d(sd)) for i, n, e, s, c, k, sd in data["customers"]]
    data["discount_codes"] = [(c, p, _d(v)) for c, p, v in data["discount_codes"]]
    data["orders"] = [(i, c, st, _d(ca), t, dc) for i, c, st, ca, t, dc in data["orders"]]
    data["payments"] = [(i, o, a, m, st, _d(pa)) for i, o, a, m, st, pa in data["payments"]]
    data["shipments"] = [(i, o, ca, _d(sa), _d(da) if da else None) for i, o, ca, sa, da in data["shipments"]]
    return data


def generate(seed_value: int = 2026) -> dict[str, list[tuple]]:
    rng = random.Random(seed_value)
    data = _copy_core_from_sqlite(rng)
    products = data["products"]                                        # (id, name, category, origin, roast, size_g, price, stock)
    beans = [p for p in products if p[2] != "Gear"]

    # suppliers (bank details are invented and obviously fake)
    data["suppliers"] = [(i + 1, n, c, f"orders@{n.lower().replace(' ', '')}.example.com", f"ZZ{rng.randint(10, 99)} FAKE {rng.randint(10**7, 10**8 - 1)}")
                         for i, (n, c) in enumerate(SUPPLIERS)]
    sup_by_country = {s[2]: s[0] for s in data["suppliers"]}

    # green lots: a few per month per origin
    origins = sorted({p[3] for p in beans if p[3] != "Blend"})
    lots, lot_id = [], 0
    d = date(2024, 11, 1)
    while d <= ANCHOR:
        for origin in origins:
            if rng.random() < 0.55:
                lot_id += 1
                lots.append((lot_id, sup_by_country.get(origin, rng.choice(data["suppliers"])[0]), origin,
                             round(rng.uniform(60, 300), 1), round(rng.uniform(6.5, 14.5), 2), d + timedelta(days=rng.randint(0, 27))))
        d += timedelta(days=30)
    data["green_lots"] = lots
    lots_by_origin: dict[str, list[tuple]] = {}
    for lot in lots:
        lots_by_origin.setdefault(lot[2], []).append(lot)

    # roast batches: each bean product is roasted roughly every two weeks
    batches, bid = [], 0
    for p in beans:
        d = date(2024, 12, 1) + timedelta(days=rng.randint(0, 10))
        while d <= ANCHOR:
            pool = lots_by_origin.get(p[3]) or lots
            lot = rng.choice([x for x in pool if x[5] <= d] or pool)
            green = round(rng.uniform(8, 25), 2)
            loss = rng.uniform(0.12, 0.17) if p[4] != "dark" else rng.uniform(0.15, 0.20)
            bid += 1
            batches.append((bid, lot[0], p[0], d, green, round(green * (1 - loss), 2), p[4]))
            d += timedelta(days=rng.randint(10, 18))
    data["roast_batches"] = batches
    by_product: dict[int, list[tuple]] = {}
    for b in batches:
        by_product.setdefault(b[2], []).append(b)

    # order lines: add a grind and the roast batch the bag was packed from (latest batch roasted on/before the order)
    order_date = {o[0]: o[3] for o in data["orders"]}
    prod_cat = {p[0]: p[2] for p in products}
    items = []
    for (iid, oid, pid, qty, price) in data["order_items"]:
        if prod_cat[pid] == "Gear":
            items.append((iid, oid, pid, qty, price, None, None))
            continue
        placed = order_date[oid]
        older = [b for b in by_product.get(pid, []) if b[3] <= placed]
        batch = (older[-1] if older else by_product[pid][0])[0]
        items.append((iid, oid, pid, qty, price, rng.choice(GRINDS), batch))
    data["order_items"] = items

    # subscriptions for subscriber customers
    subs, sid = [], 0
    for c in data["customers"]:
        if c[3] != "subscriber":
            continue
        for _ in range(rng.choice([1, 1, 2])):
            sid += 1
            status = rng.choices(["active", "paused", "cancelled"], weights=[70, 10, 20])[0]
            started = max(c[6], date(2025, 1, 1)) + timedelta(days=rng.randint(0, 60))
            started = min(started, ANCHOR)
            freq = rng.choice([7, 14, 28])
            subs.append((sid, c[0], rng.choice(beans)[0], rng.choice(GRINDS), freq, status, started,
                         ANCHOR + timedelta(days=rng.randint(0, freq)) if status == "active" else None))
    data["subscriptions"] = subs

    # café till sales per day, hour and item (busier at 8-9 and on weekends), 2026 only
    sales, sid = [], 0
    d = date(2026, 1, 1)
    while d <= ANCHOR:
        weekend = d.weekday() >= 5
        for hour in range(7, 18):
            rush = 1.8 if hour in (8, 9) else (1.3 if hour in (12, 13) else 1.0)
            for item, cat, price in CAFE_ITEMS:
                if rng.random() < 0.55:
                    qty = max(1, int(rng.gauss(4 * rush * (1.2 if weekend else 1.0), 2)))
                    sid += 1
                    sales.append((sid, d, hour, item, cat, qty, round(qty * price, 2)))
        d += timedelta(days=1)
    data["cafe_sales"] = sales

    waste, wid = [], 0
    d = date(2026, 1, 1)
    while d <= ANCHOR:
        for item, unit in rng.sample(WASTE_ITEMS, 2):
            wid += 1
            qty = round(rng.uniform(0.5, 4.0), 2) if unit == "litre" else float(rng.randint(1, 6))
            waste.append((wid, d, item, qty, unit, rng.choice(["expired", "spilled", "returned", "overproduced"])))
        d += timedelta(days=1)
    data["cafe_waste"] = waste
    return data


ORDER = ["customers", "products", "discount_codes", "suppliers", "green_lots", "roast_batches", "orders", "order_items",
         "payments", "shipments", "subscriptions", "cafe_sales", "cafe_waste"]


def build(owner_dsn: str | None = None) -> dict[str, int]:
    """Create and fill the coffee database. Returns row counts per table."""
    data = generate()
    counts: dict[str, int] = {}
    with psycopg.connect(owner_dsn or config.PG_COFFEE_OWNER_DSN, connect_timeout=config.PG_CONNECT_TIMEOUT_S) as conn:
        conn.execute(DDL)
        for table in ORDER:
            rows = data[table]
            width = len(rows[0])
            with conn.cursor() as cur:
                cur.executemany(f"INSERT INTO {table} VALUES ({', '.join(['%s'] * width)})", rows)
            counts[table] = len(rows)
        conn.execute(GRANTS)
    with psycopg.connect(owner_dsn or config.PG_COFFEE_OWNER_DSN, autocommit=True) as conn:
        conn.execute("ANALYZE")
    return counts


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "seed":
        for table, n in build().items():
            print(f"{table:16s} {n:>7,} rows")
        print("\nDone. The read-only role can now query everything except suppliers.bank_iban.")
    else:
        print("usage: python -m app.coffee_pg seed")

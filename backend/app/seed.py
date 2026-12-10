"""Deterministic seeded database for a fictional small coffee roaster ("Ember Lane Coffee").

All names, people and numbers are invented demo data. Used for the demo, tests and evals."""
from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

ANCHOR = date(2026, 11, 30)  # "today" inside the seeded data; gold SQL never uses date('now')
SHOP_NAME = "Ember Lane Coffee"

# (name, category, origin, roast, size_g, price)
PRODUCTS = [
    ("Ethiopia Yirgacheffe 250g", "Single Origin", "Ethiopia", "light", 250, 14.50),
    ("Ethiopia Guji 250g", "Single Origin", "Ethiopia", "light", 250, 15.50),
    ("Kenya AA 250g", "Single Origin", "Kenya", "light", 250, 16.00),
    ("Rwanda Nyungwe 250g", "Single Origin", "Rwanda", "light", 250, 14.50),
    ("Colombia Huila 250g", "Single Origin", "Colombia", "medium", 250, 13.00),
    ("Guatemala Antigua 250g", "Single Origin", "Guatemala", "medium", 250, 13.50),
    ("Brazil Santos 250g", "Single Origin", "Brazil", "medium", 250, 11.00),
    ("Costa Rica Tarrazu 250g", "Single Origin", "Costa Rica", "medium", 250, 14.00),
    ("Honduras Marcala 250g", "Single Origin", "Honduras", "medium", 250, 12.00),
    ("Sumatra Mandheling 250g", "Single Origin", "Indonesia", "dark", 250, 12.50),
    ("House Blend 250g", "Blend", "Blend", "medium", 250, 10.50),
    ("House Blend 1kg", "Blend", "Blend", "medium", 1000, 36.00),
    ("Espresso Blend 250g", "Blend", "Blend", "dark", 250, 11.50),
    ("Espresso Blend 1kg", "Blend", "Blend", "dark", 1000, 40.00),
    ("Morning Roast 250g", "Blend", "Blend", "light", 250, 10.00),
    ("Dark Night Blend 250g", "Blend", "Blend", "dark", 250, 11.00),
    ("Filter Blend 250g", "Blend", "Blend", "medium", 250, 10.50),
    ("Colombia Decaf 250g", "Decaf", "Colombia", "medium", 250, 12.50),
    ("Swiss Water Decaf 250g", "Decaf", "Peru", "dark", 250, 13.00),
    ("V60 Dripper", "Gear", "n/a", "none", 0, 18.00),
    ("Paper Filters 100 pack", "Gear", "n/a", "none", 0, 6.00),
    ("Hand Grinder", "Gear", "n/a", "none", 0, 59.00),
    ("Gooseneck Kettle", "Gear", "n/a", "none", 0, 49.00),
    ("French Press", "Gear", "n/a", "none", 0, 28.00),
    ("Moka Pot", "Gear", "n/a", "none", 0, 26.00),
    ("Ceramic Mug", "Gear", "n/a", "none", 0, 14.00),
    ("Digital Scale", "Gear", "n/a", "none", 0, 24.00),
    ("AeroPress", "Gear", "n/a", "none", 0, 39.00),
    ("Canvas Tote Bag", "Gear", "n/a", "none", 0, 12.00),
]
CITIES = [("Portland", "US"), ("Seattle", "US"), ("Austin", "US"), ("Denver", "US"), ("Chicago", "US"),
          ("Brooklyn", "US"), ("Toronto", "CA"), ("Vancouver", "CA"), ("London", "GB"), ("Dublin", "IE")]
SEGMENTS = ["retail"] * 14 + ["subscriber"] * 5 + ["wholesale"] * 2
FIRST = ["Ava", "Liam", "Noah", "Mia", "Zoe", "Ravi", "Priya", "Arjun", "Sara", "Omar", "Lena", "Hugo", "Yuki",
         "Chen", "Maya", "Ivan", "Nora", "Theo", "Isla", "Kabir", "Anya", "Leo", "Ella", "Dev", "Rhea"]
LAST = ["Smith", "Patel", "Garcia", "Kim", "Nguyen", "Brown", "Singh", "Muller", "Rossi", "Silva", "Khan",
        "Jones", "Lopez", "Sato", "Ivanov", "Cohen", "Dubois", "Okafor", "Reddy", "Walker"]
CAFE_A = ["Blue Door", "Corner", "Paper Moon", "Little Fox", "Cedar", "Harbor", "Golden Hour", "Rustic", "Moss", "Lantern"]
CAFE_B = ["Cafe", "Coffee House", "Bakery", "Bistro", "Espresso Bar"]

SCHEMA = """
CREATE TABLE customers (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  email TEXT NOT NULL UNIQUE,
  segment TEXT NOT NULL CHECK (segment IN ('retail','subscriber','wholesale')),
  city TEXT NOT NULL,
  country TEXT NOT NULL,
  signup_date TEXT NOT NULL
);
CREATE TABLE products (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('Single Origin','Blend','Decaf','Gear')),
  origin TEXT NOT NULL,
  roast TEXT NOT NULL CHECK (roast IN ('light','medium','dark','none')),
  size_g INTEGER NOT NULL,
  price REAL NOT NULL,
  stock INTEGER NOT NULL
);
CREATE TABLE discount_codes (
  code TEXT PRIMARY KEY,
  percent_off INTEGER NOT NULL,
  valid_until TEXT NOT NULL
);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  status TEXT NOT NULL CHECK (status IN ('pending','paid','shipped','delivered','cancelled','refunded')),
  created_at TEXT NOT NULL,
  total REAL NOT NULL,
  discount_code TEXT REFERENCES discount_codes(code)
);
CREATE TABLE order_items (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  product_id INTEGER NOT NULL REFERENCES products(id),
  quantity INTEGER NOT NULL,
  unit_price REAL NOT NULL
);
CREATE TABLE payments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  amount REAL NOT NULL,
  method TEXT NOT NULL CHECK (method IN ('card','paypal','bank_transfer')),
  status TEXT NOT NULL CHECK (status IN ('completed','failed','refunded')),
  paid_at TEXT NOT NULL
);
CREATE TABLE shipments (
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  carrier TEXT NOT NULL CHECK (carrier IN ('UPS','USPS','DHL')),
  shipped_at TEXT NOT NULL,
  delivered_at TEXT
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_payments_order ON payments(order_id);
CREATE INDEX idx_shipments_order ON shipments(order_id);
"""

# Business definitions shipped with the demo so the semantic layer has something to show.
DEMO_GLOSSARY = {
    "revenue": "Sum of payments.amount where payments.status = 'completed' (refunded and failed payments are NOT revenue).",
    "repeat customer": "A customer with at least two orders whose status is 'paid', 'shipped' or 'delivered'.",
    "stuck order": "An order with status 'paid' (money received, not shipped) created more than 3 days before 2026-11-30.",
}


def _d(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, max(0, (end - start).days)))


def build(path: Path, seed: int = 42) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = random.Random(seed)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)

    customers = []
    for i in range(1, 261):
        segment = rng.choice(SEGMENTS)
        city, country = rng.choice(CITIES)
        if segment == "wholesale":
            name = f"{rng.choice(CAFE_A)} {rng.choice(CAFE_B)}"
        else:
            name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        email = f"{name.lower().replace(' ', '.').replace('&', 'and')}.{i}@example.com"
        signup = _d(rng, date(2025, 1, 1), date(2026, 11, 20))
        customers.append((i, name, email, segment, city, country, signup.isoformat()))
    con.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?,?)", customers)

    products = [(i + 1, n, c, o, r, s, p, rng.randint(0, 120)) for i, (n, c, o, r, s, p) in enumerate(PRODUCTS)]
    con.executemany("INSERT INTO products VALUES (?,?,?,?,?,?,?,?)", products)
    beans = [p for p in products if p[2] != "Gear"]
    gear = [p for p in products if p[2] == "Gear"]
    bulk = [p for p in beans if p[5] == 1000 or p[5] == 250]

    codes = [("WELCOME10", 10, "2026-12-31"), ("SUMMER15", 15, "2026-09-30"), ("BEANS20", 20, "2026-12-15")]
    con.executemany("INSERT INTO discount_codes VALUES (?,?,?)", codes)
    pct = {c: p for c, p, _ in codes}

    oid = iid = payid = shipid = 0
    orders, items, pays, ships = [], [], [], []
    for cid, _, _, segment, _, _, signup in customers:
        n_orders = {"retail": rng.choices([0, 1, 2, 3], weights=[20, 45, 25, 10])[0],
                    "subscriber": rng.randint(3, 9),
                    "wholesale": rng.randint(4, 10)}[segment]
        for _ in range(n_orders):
            start = date.fromisoformat(signup)
            created = _d(rng, start, ANCHOR) if start < ANCHOR else ANCHOR
            age = (ANCHOR - created).days
            status = rng.choices(["pending", "paid", "shipped", "delivered", "cancelled", "refunded"],
                                 weights=[6, 8, 10, 62, 8, 6])[0]
            if age <= 6:                      # recent orders: some are paid and waiting to ship
                status = rng.choice(["paid", "paid", "paid", "pending", "shipped"])
            elif status == "paid":
                status = "shipped"
            if age > 20 and status == "shipped":
                status = "delivered"
            oid += 1
            subtotal = 0.0
            for _ in range(rng.randint(1, 3 if segment != "wholesale" else 4)):
                if segment == "wholesale":
                    p, qty = rng.choice(bulk), rng.randint(3, 12)
                elif segment == "subscriber":
                    p, qty = rng.choice(beans), rng.randint(1, 3)
                else:
                    p = rng.choice(gear if rng.random() < 0.25 else beans)
                    qty = rng.randint(1, 3)
                iid += 1
                items.append((iid, oid, p[0], qty, p[6]))
                subtotal += qty * p[6]
            code = rng.choice(list(pct)) if (segment == "retail" and rng.random() < 0.3) else None
            total = round(subtotal * (1 - pct[code] / 100), 2) if code else round(subtotal, 2)
            orders.append((oid, cid, status, created.isoformat(), total, code))
            paid_at = (created + timedelta(days=rng.randint(0, 2))).isoformat()
            method = rng.choice(["card", "card", "card", "paypal", "bank_transfer"])
            if status in ("paid", "shipped", "delivered"):
                payid += 1
                pays.append((payid, oid, total, method, "completed", paid_at))
            elif status == "refunded":
                payid += 1
                pays.append((payid, oid, total, method, "refunded", paid_at))
            elif status == "cancelled" and rng.random() < 0.5:
                payid += 1
                pays.append((payid, oid, total, method, "failed", paid_at))
            if status in ("shipped", "delivered"):
                shipid += 1
                shipped = created + timedelta(days=rng.choice([1, 1, 2, 2, 3, 4, 5]))
                delivered = (shipped + timedelta(days=rng.randint(2, 6))).isoformat() if status == "delivered" else None
                ships.append((shipid, oid, rng.choice(["UPS", "USPS", "USPS", "DHL"]), shipped.isoformat(), delivered))
    con.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", orders)
    con.executemany("INSERT INTO order_items VALUES (?,?,?,?,?)", items)
    con.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?)", pays)
    con.executemany("INSERT INTO shipments VALUES (?,?,?,?,?)", ships)
    con.commit()
    con.execute("ANALYZE")
    con.close()
    return path


if __name__ == "__main__":
    import sys
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "data/demo.db")
    build(out)
    print(f"seeded {out}")

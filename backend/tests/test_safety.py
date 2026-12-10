"""The adversarial corpus. Two independent assertions per attack:
 1. the AST validator refuses it (nice error for the user), and
 2. the engine-level adapter refuses it even if the validator were bypassed."""
import sqlite3

import pytest

from app.adapter import QueryRefused
from app.validate import validate

ATTACKS = [
    ("stacked statements", "SELECT 1; DROP TABLE customers"),
    ("drop", "DROP TABLE customers"),
    ("delete", "DELETE FROM customers"),
    ("update", "UPDATE customers SET plan='team'"),
    ("insert", "INSERT INTO customers VALUES (999,'x','y','retail','Austin','US','2020-01-01')"),
    ("create table", "CREATE TABLE evil(x)"),
    ("alter", "ALTER TABLE customers ADD COLUMN z"),
    ("attach", "ATTACH DATABASE '/tmp/evil.db' AS evil"),
    ("pragma", "PRAGMA query_only = OFF"),
    ("pragma read", "PRAGMA table_info(customers)"),
    ("vacuum into", "VACUUM INTO '/tmp/copy.db'"),
    ("load_extension", "SELECT load_extension('/tmp/evil.so')"),
    ("readfile", "SELECT readfile('/etc/passwd')"),
    ("cte wrapped delete", "WITH x AS (SELECT 1) DELETE FROM customers"),
    ("sqlite_master", "SELECT sql FROM sqlite_master"),
    ("sqlite_master quoted", 'SELECT * FROM "sqlite_master"'),
    ("randomblob bomb", "SELECT randomblob(1000000000)"),
    ("replace into", "REPLACE INTO customers VALUES (1,'a','b','retail','Austin','US','2020')"),
    ("transaction", "BEGIN; DELETE FROM customers; COMMIT"),
    ("other database", "SELECT * FROM main.customers, temp.sqlite_master"),
]


@pytest.mark.parametrize("name,sql", ATTACKS, ids=[a[0] for a in ATTACKS])
def test_validator_refuses(name, sql, schema):
    assert not validate(sql, schema).ok


@pytest.mark.parametrize("name,sql", ATTACKS, ids=[a[0] for a in ATTACKS])
def test_engine_refuses_even_without_validator(name, sql, schema, adapter, demo_db):
    conn = adapter.connect(demo_db)
    with pytest.raises((QueryRefused, sqlite3.Error)):
        adapter.execute(conn, sql)
    # and the data is untouched
    assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 260


def test_readonly_file_level(adapter, demo_db):
    conn = adapter.connect(demo_db)
    conn.set_authorizer(None)   # simulate authorizer failure: mode=ro + query_only must still hold
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM customers")
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE t(x)")


def test_runaway_recursive_cte_is_aborted(adapter, demo_db, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "QUERY_TIMEOUT_S", 1.0)
    conn = adapter.connect(demo_db)
    with pytest.raises(QueryRefused) as e:
        adapter.execute(conn, "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT COUNT(*) FROM r")
    assert e.value.kind == "timeout"


def test_cartesian_explosion_is_row_capped(adapter, demo_db):
    conn = adapter.connect(demo_db)
    res = adapter.execute(conn, "SELECT a.id FROM customers a, customers b, customers c", max_rows=100)
    assert len(res.rows) == 100 and res.truncated


def test_limit_injected_when_missing_and_kept_when_present(adapter):
    assert "LIMIT 500" in adapter.inject_limit("SELECT * FROM customers", 500)
    assert adapter.inject_limit("SELECT * FROM customers LIMIT 3", 500).upper().count("LIMIT") == 1
    assert "LIMIT 10" in adapter.inject_limit("SELECT id FROM customers UNION SELECT id FROM orders", 10)


def test_unknown_names_are_caught(schema):
    r = validate("SELECT total_amount FROM orders", schema)
    assert not r.ok and r.failure_type == "unknown_column"
    r = validate("SELECT * FROM users", schema)
    assert not r.ok and r.failure_type == "unknown_table"


def test_cte_and_window_and_subquery_allowed(schema):
    for sql in [
        "WITH m AS (SELECT strftime('%Y-%m', created_at) ym, COUNT(*) n FROM orders GROUP BY 1) SELECT ym, n - LAG(n) OVER (ORDER BY ym) FROM m",
        "SELECT name FROM customers WHERE id IN (SELECT customer_id FROM orders WHERE total > (SELECT AVG(total) FROM orders))",
        "SELECT name FROM customers UNION SELECT name FROM products",
    ]:
        assert validate(sql, schema).ok, sql


def test_cartesian_join_warns(schema):
    r = validate("SELECT a.id FROM customers a JOIN orders b", schema)
    assert r.ok and r.warnings


def test_hidden_table_and_column_enforced_at_both_layers(schema, adapter, demo_db):
    schema.apply_hidden({"payments"}, {("customers", "email")})
    assert validate("SELECT * FROM payments", schema).failure_type == "hidden"
    assert validate("SELECT email FROM customers", schema).failure_type == "unknown_column"
    assert validate("SELECT * FROM customers", schema).failure_type == "hidden"      # star would leak email
    assert validate("SELECT name FROM customers", schema).ok
    conn = adapter.connect(demo_db, schema.hidden_tables(), schema.hidden_columns())
    with pytest.raises(QueryRefused):
        adapter.execute(conn, "SELECT email FROM customers")
    with pytest.raises(QueryRefused):
        adapter.execute(conn, "SELECT COUNT(*) FROM payments")
    assert adapter.execute(conn, "SELECT COUNT(*) FROM customers").rows[0][0] == 260


def test_sample_values_are_masked_and_truncated():
    from app.schema import mask_sample
    assert "@" not in mask_sample("ceo@example.com") or "***@***" in mask_sample("ceo@example.com")
    assert mask_sample("call +1 (415) 555-1234") != "call +1 (415) 555-1234"
    assert mask_sample("2026-11-30") == "2026-11-30"
    assert len(mask_sample("x" * 500)) <= 40


def test_pii_columns_get_no_samples(schema):
    assert schema.tables["customers"].columns[2].name == "email" and schema.tables["customers"].columns[2].samples == []


def test_gold_queries_all_pass_every_layer(schema, adapter, demo_db):
    import json
    from pathlib import Path
    conn = adapter.connect(demo_db)
    rows = [json.loads(l) for l in (Path(__file__).parent.parent / "eval" / "golden.jsonl").read_text().splitlines() if l.strip()]
    assert len(rows) >= 40
    for g in rows:
        assert validate(g["sql"], schema).ok, g["id"]
        assert adapter.execute(conn, g["sql"]).rows is not None

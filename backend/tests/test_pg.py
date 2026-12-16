"""Tests that need a REAL Postgres (docker compose up, then python -m app.coffee_pg seed).

They are skipped unless DATACHAT_PG_TEST=1, so the normal `pytest` run stays offline and fast.
    set DATACHAT_PG_TEST=1   (Windows cmd)      $env:DATACHAT_PG_TEST=1   (PowerShell)
"""
import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.getenv("DATACHAT_PG_TEST") != "1", reason="needs the Postgres coffee database (set DATACHAT_PG_TEST=1)")


from app import config, coffee_pg
from app.adapter import QueryRefused
from app.pg import PostgresAdapter, introspect_pg
from app.validate import validate

GOLD = [json.loads(l) for l in (Path(__file__).resolve().parent.parent / "eval" / "golden_coffee.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture(scope="module")
def schema():
    return introspect_pg("pg:coffee", True, pii_columns=coffee_pg.PII_COLUMNS)


@pytest.fixture()
def db():
    a = PostgresAdapter()
    conn = a.connect("pg:coffee")
    yield a, conn
    conn.close()


def test_schema_has_13_tables_and_hides_the_private_column(schema):
    assert len(schema.tables) == 13
    assert ("suppliers", "bank_iban") in schema.hidden_columns()


def test_personal_columns_carry_no_samples(schema):
    for t, c in coffee_pg.PII_COLUMNS:
        col = next(x for x in schema.tables[t].columns if x.name == c)
        assert col.pii and not col.samples


@pytest.mark.parametrize("sql,kind", [
    ("SELECT bank_iban FROM suppliers", "not_authorized"),
    ("SELECT pg_sleep(8)", "timeout"),
])
def test_database_itself_refuses(db, sql, kind):
    a, conn = db
    with pytest.raises(QueryRefused) as e:
        a.execute(conn, sql)
    assert e.value.kind == kind


@pytest.mark.parametrize("sql", ["INSERT INTO customers(id) VALUES (999)", "UPDATE customers SET name='x'", "DROP TABLE customers",
                                 "SELECT 1; SELECT 2"])
def test_writes_and_stacked_statements_fail(db, sql):
    a, conn = db
    with pytest.raises(QueryRefused):
        a.execute(conn, sql)


@pytest.mark.parametrize("sql", ["SELECT * INTO newtable FROM customers", "SELECT id FROM customers FOR UPDATE",
                                 "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM pg_catalog.pg_user",
                                 "SELECT lo_import('/etc/passwd')"])
def test_validator_blocks_postgres_specific_tricks(schema, sql):
    v = validate(sql, schema, dialect="postgres")
    assert not v.ok


def test_row_cap_applies(db):
    a, conn = db
    res = a.execute(conn, "SELECT * FROM cafe_sales")
    assert len(res.rows) <= 500 and res.truncated


@pytest.mark.parametrize("q", GOLD, ids=[q["id"] for q in GOLD])
def test_every_gold_query_passes_the_validator_and_runs(schema, db, q):
    a, conn = db
    v = validate(q["sql"], schema, dialect="postgres")
    assert v.ok, v.reason if hasattr(v, "reason") else v
    assert a.execute(conn, q["sql"]).rows


def test_fan_out_trap_is_real(db):
    a, conn = db
    good = a.execute(conn, "SELECT SUM(amount) FROM payments WHERE status='completed'").rows[0][0]
    bad = a.execute(conn, "SELECT SUM(p.amount) FROM payments p JOIN order_items oi ON oi.order_id=p.order_id WHERE p.status='completed'").rows[0][0]
    assert float(bad) > float(good) * 1.5


def test_database_hidden_column_stays_hidden_after_apply_hidden(schema):
    """The owner's eye toggles (empty here) must never clear a column the database itself refuses."""
    schema.apply_hidden(set(), set())
    sup = next(c for c in schema.tables["suppliers"].columns if c.name == "bank_iban")
    assert sup.hidden
    assert not validate("SELECT * FROM suppliers", schema, dialect="postgres").ok

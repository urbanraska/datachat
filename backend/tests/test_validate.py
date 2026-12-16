

def test_count_star_is_allowed_on_a_table_with_hidden_columns():
    from app.schema import Column, SchemaInfo, Table
    from app.validate import validate
    t = Table(name="suppliers", kind="table", columns=[Column(name="id", type="INTEGER", pk=True, notnull=True),
                                                       Column(name="bank_iban", type="TEXT", pk=False, notnull=True, hidden=True)], fks=[], row_count=3)
    sch = SchemaInfo(tables={"suppliers": t})
    assert validate("SELECT COUNT(*) FROM suppliers", sch, dialect="postgres").ok
    assert not validate("SELECT * FROM suppliers", sch, dialect="postgres").ok
    assert not validate("SELECT COUNT(*), s.* FROM suppliers s", sch, dialect="postgres").ok


def _shop():
    from app.schema import Column, ForeignKey, SchemaInfo, Table
    def t(name, cols, fks=()):
        return Table(name=name, kind="table", columns=[Column(name=c, type="NUMERIC", pk=(c == "id"), notnull=True) for c in cols],
                     fks=[ForeignKey(column=c, ref_table=r, ref_column="id") for c, r in fks], row_count=10)
    return SchemaInfo(tables={
        "orders": t("orders", ["id", "total"]),
        "order_items": t("order_items", ["id", "order_id", "quantity", "unit_price"], [("order_id", "orders")]),
        "payments": t("payments", ["id", "order_id", "amount"], [("order_id", "orders")]),
    })


def test_fan_out_sibling_tables_are_refused():
    from app.validate import validate
    v = validate("SELECT SUM(p.amount), SUM(oi.quantity) FROM payments p JOIN order_items oi ON oi.order_id = p.order_id", _shop())
    assert not v.ok and v.failure_type == "fan_out"


def test_fan_out_parent_total_with_child_join_is_refused():
    from app.validate import validate
    v = validate("SELECT SUM(o.total) FROM orders o JOIN order_items oi ON oi.order_id = o.id", _shop())
    assert not v.ok and v.failure_type == "fan_out"


def test_fan_out_safe_patterns_pass():
    from app.validate import validate
    sch = _shop()
    assert validate("SELECT SUM(oi.quantity * oi.unit_price) FROM order_items oi JOIN orders o ON o.id = oi.order_id", sch).ok       # child with its parent
    assert validate("SELECT SUM(o.total) FROM orders o", sch).ok
    assert validate("WITH rev AS (SELECT order_id, SUM(amount) a FROM payments GROUP BY order_id), "
                    "u AS (SELECT order_id, SUM(quantity) q FROM order_items GROUP BY order_id) "
                    "SELECT SUM(rev.a), SUM(u.q) FROM rev JOIN u ON u.order_id = rev.order_id", sch).ok                             # the recommended fix
    assert validate("SELECT COUNT(*) FROM payments p JOIN order_items oi ON oi.order_id = p.order_id", sch).ok                       # COUNT(*) counts joined rows on purpose


def test_sum_distinct_is_refused_because_it_collapses_equal_values():
    from app.validate import validate
    sch = _shop()
    for sql in ("SELECT SUM(DISTINCT p.amount) FROM payments p",
                "SELECT ROUND(SUM(DISTINCT p.amount)::numeric, 2) FROM orders o LEFT JOIN payments p ON p.order_id = o.id"):
        v = validate(sql, sch, dialect="postgres")
        assert not v.ok and v.failure_type == "fan_out"
    assert validate("SELECT COUNT(DISTINCT p.order_id) FROM payments p", sch).ok      # counting distinct keys is fine

import io
import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def parse_sse(text: str):
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(l.split(": ", 1) for l in block.splitlines() if ": " in l)
        out.append((lines["event"], json.loads(lines["data"])))
    return out


@pytest.fixture(scope="module")
def session(client):
    r = client.post("/api/connect/demo", json={})
    assert r.status_code == 200
    return r.json()["session"]


def test_connect_demo_returns_schema_and_glossary(client):
    r = client.post("/api/connect/demo", json={}).json()
    names = {t["name"] for t in r["tables"]}
    assert {"customers", "orders", "payments", "products", "order_items", "shipments", "discount_codes"} == names
    assert "revenue" in r["glossary"] and r["provider"] == "mock"


def test_chat_streams_stage_events_then_result(client, session):
    r = client.post("/api/chat", json={"session": session, "question": "How many customers are in each segment?"})
    assert r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert [e for e, _ in events].count("stage") >= 4 and events[-1][0] == "result"
    assert events[-1][1]["rows"]


def test_edit_and_rerun_goes_through_guards(client, session):
    ok = client.post("/api/query", json={"session": session, "sql": "SELECT segment, COUNT(*) c FROM customers GROUP BY segment"}).json()
    assert ok["status"] == "ok" and len(ok["rows"]) == 3
    bad = client.post("/api/query", json={"session": session, "sql": "DROP TABLE customers"}).json()
    assert bad["status"] == "error" and bad["failure_type"] == "not_select"
    again = client.post("/api/query", json={"session": session, "sql": "SELECT COUNT(*) FROM customers"}).json()
    assert again["rows"][0][0] == 260   # still there


def test_hide_column_removes_it_everywhere(client, session):
    r = client.put("/api/schema/visibility", json={"session": session, "hidden_columns": [["customers", "country"]]}).json()
    customers = next(t for t in r["tables"] if t["name"] == "customers")
    assert next(c for c in customers["columns"] if c["name"] == "country")["hidden"] is True
    res = client.post("/api/query", json={"session": session, "sql": "SELECT country FROM customers"}).json()
    assert res["status"] == "error"
    client.put("/api/schema/visibility", json={"session": session})


def test_feedback_thumbs_up_stores_verified_query(client, session):
    events = parse_sse(client.post("/api/chat", json={"session": session, "question": "How many customers are there?"}).text)
    hid = events[-1][1]["history_id"]
    r = client.post("/api/feedback", json={"session": session, "history_id": hid, "value": 1}).json()
    assert r["verified_count"] >= 1
    hist = client.get("/api/history", params={"session": session}).json()
    assert hist[0]["feedback"] == 1


def test_glossary_roundtrip(client, session):
    client.put("/api/glossary", json={"session": session, "entries": {"vip": "customers on the subscriber segment"}})
    assert client.get("/api/glossary", params={"session": session}).json() == {"vip": "customers on the subscriber segment"}


def test_upload_rejects_non_sqlite(client):
    r = client.post("/api/connect/upload", files={"file": ("evil.db", io.BytesIO(b"not a database at all"), "application/octet-stream")})
    assert r.status_code == 400


def test_upload_accepts_real_sqlite_and_is_read_only(client, tmp_path):
    import sqlite3
    p = tmp_path / "mine.db"
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT, kind TEXT); "
                    "INSERT INTO notes(body, kind) VALUES ('a','x'),('b','y'),('c','x');")
    c.commit(); c.close()
    r = client.post("/api/connect/upload", files={"file": ("mine.db", p.read_bytes(), "application/octet-stream")})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]
    assert r.json()["tables"][0]["name"] == "notes"
    q = client.post("/api/query", json={"session": sid, "sql": "SELECT kind, COUNT(*) n FROM notes GROUP BY kind ORDER BY n DESC"}).json()
    assert q["rows"][0] == ["x", 2]
    w = client.post("/api/query", json={"session": sid, "sql": "DELETE FROM notes"}).json()
    assert w["status"] == "error"


def test_upload_size_cap(client, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0)
    r = client.post("/api/connect/upload", files={"file": ("big.db", b"SQLite format 3\x00" + b"0" * 2048, "application/octet-stream")})
    assert r.status_code == 413


def test_unknown_session_404(client):
    assert client.get("/api/schema", params={"session": "nope"}).status_code == 404

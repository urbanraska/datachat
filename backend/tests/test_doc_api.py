"""The /api/docs endpoints end to end, with the in-memory store, the offline embedder and the offline answerer."""
import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, main
from app.docqa import DocService, ExtractiveAnswerer
from app.docstore import MemoryDocStore
from app.vecsearch import HashEmbedder

from docfiles import make_docx, make_pdf

SAMPLE = Path(__file__).resolve().parent.parent / "eval" / "docs" / "ember-lane-policies.md"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(main, "_docsvc", DocService(MemoryDocStore(), HashEmbedder(256), ExtractiveAnswerer()))
    monkeypatch.setattr(main, "_docs_ready", True)
    with TestClient(main.app) as c:
        yield c


def _up(client, name, data, ws=None):
    return client.post("/api/docs/upload" + (f"?workspace={ws}" if ws else ""), files={"file": (name, io.BytesIO(data), "application/octet-stream")})


def test_upload_list_ask_delete_roundtrip(client):
    r = _up(client, "policies.md", SAMPLE.read_bytes())
    assert r.status_code == 200
    body = r.json()
    ws, doc = body["workspace"], body["document"]
    assert len(ws) >= 16 and doc["name"] == "policies.md" and doc["chunks"] >= 2
    assert client.get(f"/api/docs?workspace={ws}").json()["documents"][0]["id"] == doc["id"]

    a = client.post("/api/docs/ask", json={"workspace": ws, "question": "How many days do I have to return unopened beans?"}).json()
    assert a["found"] is True and "30 days" in a["answer"] and a["mode"] == "extractive"
    assert a["sources"][0]["file"] == "policies.md" and any(s["cited"] for s in a["sources"])

    d = client.delete(f"/api/docs/{doc['id']}?workspace={ws}")
    assert d.status_code == 200 and d.json()["documents"] == []
    assert client.delete(f"/api/docs/{doc['id']}?workspace={ws}").status_code == 404


def test_pdf_and_docx_uploads_work_and_pdf_keeps_page_numbers(client):
    ws = _up(client, "a.docx", make_docx(["Cafes must order ten bags of one roast."])).json()["workspace"]
    r = _up(client, "b.pdf", make_pdf(["Refunds take five to seven working days", "Support answers within one working day"]), ws)
    assert r.status_code == 200 and r.json()["document"]["pages"] == 2 and len(r.json()["documents"]) == 2
    a = client.post("/api/docs/ask", json={"workspace": ws, "question": "How long do support answers take?"}).json()
    assert a["sources"][0]["page"] == 2


def test_workspaces_cannot_see_each_other(client):
    w1 = _up(client, "a.md", b"Secret recipe: ratio is sixteen to one for every brew.").json()["workspace"]
    w2 = _up(client, "b.md", b"Other file about delivery times in three days.").json()["workspace"]
    assert w1 != w2
    a = client.post("/api/docs/ask", json={"workspace": w2, "question": "What is the secret recipe ratio?"}).json()
    assert all("sixteen" not in s["text"] for s in a["sources"])
    assert client.get(f"/api/docs?workspace={w2}").json()["documents"][0]["name"] == "b.md"


def test_refusals(client, monkeypatch):
    assert _up(client, "x.exe", b"MZ").status_code == 400
    assert _up(client, "fake.pdf", b"plain text").status_code == 400
    monkeypatch.setattr(config, "DOC_MAX_MB", 0.001)
    r = _up(client, "big.txt", b"a" * 5000)
    assert r.status_code == 413 and "MB" in r.json()["detail"]


def test_bad_workspace_ids_and_questions(client):
    assert client.get("/api/docs?workspace=../etc/passwd").status_code == 400
    assert client.get("/api/docs?workspace=short").status_code == 400
    assert client.post("/api/docs/ask", json={"workspace": "w" * 16, "question": "x"}).status_code == 422
    assert client.post("/api/docs/ask", json={"workspace": "w" * 16, "question": "x" * 501}).status_code == 422
    r = client.post("/api/docs/ask", json={"workspace": "w" * 16, "question": "anything at all?"}).json()
    assert r["found"] is False and r["sources"] == []


def test_upload_name_is_cleaned(client):
    r = _up(client, "../../etc/passwd.txt", b"just some plain text to read here")
    assert r.status_code == 200 and r.json()["document"]["name"] == "passwd.txt"


def test_switched_off_and_store_down(monkeypatch):
    monkeypatch.setattr(config, "DOCS", "off")
    with TestClient(main.app) as c:
        assert c.get("/api/docs/config").json()["enabled"] is False
        assert c.get("/api/docs?workspace=" + "w" * 16).status_code == 404
    monkeypatch.setattr(config, "DOCS", "on")

    class Down(MemoryDocStore):
        def ping(self):
            raise ConnectionError("no database")

    monkeypatch.setattr(main, "_docsvc", DocService(Down(), HashEmbedder(256), ExtractiveAnswerer()))
    monkeypatch.setattr(main, "_docs_ready", False)
    with TestClient(main.app) as c:
        r = c.get("/api/docs?workspace=" + "w" * 16)
        assert r.status_code == 503 and "not reachable" in r.json()["detail"]
        assert "no database" not in r.text                  # internal errors are not shown


def test_unexpected_failure_is_a_safe_503(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internal detail 429")
    monkeypatch.setattr(main._docsvc.answerer, "answer", boom)
    ws = _up(client, "a.md", b"Returns are accepted within thirty days of delivery.").json()["workspace"]
    r = client.post("/api/docs/ask", json={"workspace": ws, "question": "What are the returns rules?"})
    assert r.status_code == 503 and "secret internal detail" not in r.text


def test_health_reports_docs(client):
    assert client.get("/api/health").json()["docs"] == "on"


def test_expired_uploads_are_cleaned_up_when_the_feature_is_used(client, monkeypatch):
    calls = []
    real = main._docsvc.store.purge_older_than
    monkeypatch.setattr(main._docsvc.store, "purge_older_than", lambda h: (calls.append(h), real(h))[1])
    monkeypatch.setattr(main, "_last_purge", float("-inf"))
    client.get("/api/docs/config")                       # config does not touch the store
    client.get("/api/docs?workspace=" + "w" * 16)
    client.get("/api/docs?workspace=" + "w" * 16)        # second call within ten minutes: no second clean-up
    assert calls == [config.DOC_TTL_HOURS]

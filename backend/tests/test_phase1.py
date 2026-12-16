"""Offline tests for the Phase 1 pieces (no Postgres, no network)."""
import io
import json
from types import SimpleNamespace

from app import config, obs
from app.masking import RegexMasker, SdpMasker
from app.schema import Column, SchemaInfo, Table, fuse
from app.vecsearch import HashEmbedder, MemoryIndex


def _schema():
    def t(name, cols):
        return Table(name=name, kind="table", columns=[Column(name=c, type="TEXT", pk=False, notnull=False) for c in cols], fks=[], row_count=5)
    return SchemaInfo(tables={"roast_batches": t("roast_batches", ["roasted_on", "green_kg", "roasted_kg"]),
                              "cafe_sales": t("cafe_sales", ["sold_on", "item", "revenue"]),
                              "suppliers": t("suppliers", ["name", "country"])})


def test_regex_masker_hides_emails_and_long_numbers():
    out = RegexMasker().mask_many(["maria@example.com", "call 5551234567 now", "retail"])
    assert "maria" not in out[0] and "example" not in out[0] and "5551234567" not in out[1] and out[2] == "retail"


def test_sdp_masker_uses_the_service_result():
    cell = lambda v: SimpleNamespace(string_value=v)
    row = lambda v: SimpleNamespace(values=[cell(v)])
    client = SimpleNamespace(deidentify_content=lambda request: SimpleNamespace(item=SimpleNamespace(table=SimpleNamespace(rows=[row("[PERSON_NAME] was here")]))))
    assert SdpMasker(project="p", client=client).mask_many(["Maria was here"]) == ["[PERSON_NAME] was here"]


def test_sdp_masker_fails_closed_to_regex(capsys):
    def boom(request):
        raise RuntimeError("service down")
    out = SdpMasker(project="p", client=SimpleNamespace(deidentify_content=boom)).mask_many(["maria@example.com"])
    assert "maria" not in out[0]                  # never the raw value
    assert "sdp_failed" in capsys.readouterr().out


def test_sdp_without_project_is_regex_only():
    assert "a@b.com" not in SdpMasker(project="", client=None).mask_many(["a@b.com"])[0]


def test_hash_embedder_is_deterministic_and_normalised():
    e = HashEmbedder(64)
    a, b = e.embed(["roast loss by batch"], "query")[0], e.embed(["roast loss by batch"], "query")[0]
    assert a == b and abs(sum(x * x for x in a) - 1) < 1e-6


def test_memory_index_ranks_the_matching_table_first():
    sch = _schema()
    idx = MemoryIndex(HashEmbedder(256))
    idx.index_schema("s", sch)
    assert idx.rank_tables("s", "green kg roasted kg per roast batch", sch)[0] == "roast_batches"


def test_fuse_modes():
    kw, vec = ["a", "b", "c"], ["c", "d", "a"]
    assert fuse(kw, vec, "keyword", 2) == ["a", "b"]
    assert fuse(kw, vec, "vector", 2) == ["c", "d"]
    assert fuse(kw, vec, "hybrid", 2)[0] in ("a", "c")      # both lists rank these highly
    assert fuse(kw, [], "hybrid", 2) == ["a", "b"]          # no vectors: falls back to keyword


def test_logs_are_json_and_hold_no_question_text(capsys):
    obs.request_id.set("req1")
    obs.log("pipeline_result", status="ok", question_hash=obs.short_hash("secret question"), question_chars=15)
    line = capsys.readouterr().out.strip()
    rec = json.loads(line)
    assert rec["severity"] == "INFO" and rec["message"] == "pipeline_result" and rec["request_id"] == "req1"
    assert "secret question" not in line


def test_gemini_embedder_waits_and_retries_on_rate_limit(monkeypatch):
    import time
    from app.vecsearch import GeminiEmbedder
    monkeypatch.setattr(time, "sleep", lambda s: None)
    calls = {"n": 0}

    class Models:
        def embed_content(self, model, contents, config):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 5.0s.")
            return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0]) for _ in contents])

    emb = GeminiEmbedder(dim=2, client=SimpleNamespace(models=Models()))
    out = emb.embed(["a", "b"], "query")
    assert calls["n"] == 2 and abs(out[0][0] - 0.6) < 1e-9
    emb.embed(["a"], "query")                       # cached: no new call
    assert calls["n"] == 2


def test_gemini_embedder_gives_up_when_asked_to_wait_hours(monkeypatch):
    import pytest
    from app.vecsearch import GeminiEmbedder

    class Models:
        def embed_content(self, model, contents, config):
            raise RuntimeError("429 RESOURCE_EXHAUSTED. Please retry in 43980.5s.")

    with pytest.raises(RuntimeError, match="quota used up"):
        GeminiEmbedder(dim=2, client=SimpleNamespace(models=Models())).embed(["a"], "query")


def test_private_columns_are_named_as_private_not_dropped():
    from app.prompts import system_prompt
    from app.schema import render
    sch = _schema()
    sch.tables["suppliers"].columns.append(Column(name="bank_iban", type="TEXT", pk=False, notnull=True, hidden=True))
    text = render(sch)
    assert "PRIVATE (exists, but never available to you): bank_iban" in text
    assert "bank_iban TEXT" not in text                       # the column is not offered as a usable one
    for dialect in ("sqlite", "postgres"):
        assert "never say the data does not exist" in system_prompt(dialect)

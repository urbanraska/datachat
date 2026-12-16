"""Meaning-based schema search with pgvector.

Why: keyword scoring (schema.py) only matches words that literally appear in table/column names or sample values.
A question about "buyers" or "bags" misses `customers` and `order_items` unless a glossary entry bridges the gap.
Embeddings place texts with similar MEANING close together, so "buyers" lands near "customers".

How: each table and each column becomes one short text document ("table orders: customer id, status, created at ...").
The documents are embedded and stored in Postgres in a `vector(N)` column. A question is embedded the same way and
the nearest documents are found with pgvector's cosine distance operator (<=>). Column hits are rolled up to tables.
schema.fuse() can use the result alone ("vector") or merge it with the keyword ranking ("hybrid").

Two embedders share one interface:
* HashEmbedder: offline and deterministic (hashed word and character n-grams). It is LEXICAL, not semantic: it is good
  for tests and for checking the plumbing, and it will NOT show the benefit of real embeddings.
* GeminiEmbedder: real semantic embeddings through the Gemini API (needs a key; DATACHAT_EMBEDDER=gemini).

The index lives in a separate application database (config.PG_APP_DSN), never in the database being queried.
"""
from __future__ import annotations

import hashlib
import math
from typing import Protocol

from . import config, obs
from .schema import SchemaInfo, tokens


def _l2(vec: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / n for x in vec]


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str], task: str = "document") -> list[list[float]]: ...


class HashEmbedder:
    name = "hash"

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _features(self, text: str) -> list[str]:
        feats: list[str] = []
        for w in tokens(text.replace("_", " ")):
            feats.append("w:" + w)
            padded = f"^{w}$"
            feats.extend("c:" + padded[i:i + 3] for i in range(len(padded) - 2))
        return feats

    def embed(self, texts: list[str], task: str = "document") -> list[list[float]]:
        out = []
        for text in texts:
            v = [0.0] * self.dim
            for f in self._features(text):
                h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
                v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
            out.append(_l2(v))
        return out


class GeminiEmbedder:
    """Real semantic embeddings. Not exercised by the offline tests (no key in CI); see docs/LAB.md to try it."""
    name = "gemini"

    def __init__(self, model: str | None = None, dim: int | None = None, client=None):
        self.model = model or config.EMBED_MODEL
        self.dim = dim or config.EMBED_DIM
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from google import genai
            self._client = genai.Client(api_key=config.GEMINI_API_KEY)
        return self._client

    BATCH = 50              # the free tier counts requests per minute; small batches plus the wait below stay inside it
    MAX_TRIES = 8

    def _call(self, batch: list[str], cfg):
        """One API call. On a rate limit (429) wait as long as Google asks, then try again."""
        import re
        import time
        for attempt in range(self.MAX_TRIES):
            try:
                return self.client.models.embed_content(model=self.model, contents=batch, config=cfg)
            except Exception as e:
                text = str(e)
                if "429" not in text and "RESOURCE_EXHAUSTED" not in text:
                    raise
                m = re.search(r"retry in ([\d.]+)s", text) or re.search(r"'retryDelay': '(\d+)s'", text)
                wait = (float(m.group(1)) if m else 10.0) + 1.0 + attempt
                if wait > 120:
                    raise RuntimeError(f"Gemini embedding quota used up; Google asks you to wait about {round(wait / 3600, 1)} hours. "
                                       "On the free tier this is the daily limit. Try again later, or use a billed project.") from e
                obs.log("embed_rate_limited", "WARNING", wait_s=round(wait, 1), attempt=attempt + 1)
                time.sleep(wait)
        raise RuntimeError("embedding rate limit: still refused after several waits")

    def embed(self, texts: list[str], task: str = "document") -> list[list[float]]:
        from google.genai import types
        cache = self.__dict__.setdefault("_qcache", {})
        if task == "query" and all(t in cache for t in texts):          # the same question is embedded once
            return [cache[t] for t in texts]
        cfg = types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT" if task == "document" else "RETRIEVAL_QUERY",
                                       output_dimensionality=self.dim)
        out: list[list[float]] = []
        for i in range(0, len(texts), self.BATCH):
            resp = self._call(texts[i:i + self.BATCH], cfg)
            out.extend(_l2(list(e.values)) for e in resp.embeddings)     # shortened vectors must be re-normalised
        if task == "query":
            cache.update(zip(texts, out))
        return out


def get_embedder() -> Embedder:
    if config.EMBEDDER.lower() == "gemini":
        return GeminiEmbedder()
    return HashEmbedder(config.EMBED_DIM)


# -------------------------------------------------------------------------------------------------------------
def schema_documents(schema: SchemaInfo) -> list[tuple[str, str, str]]:
    """(kind, ref, text) for every visible table and column. Texts read like short descriptions, using the
    already-masked sample values for categorical columns (never personal-data columns: they have no samples)."""
    docs: list[tuple[str, str, str]] = []
    for t in schema.visible_tables():
        cols = [c.name.replace("_", " ") for c in t.visible_columns()]
        links = [f.ref_table.replace("_", " ") for f in t.fks]
        text = f"table {t.name.replace('_', ' ')}: columns {', '.join(cols)}"
        if links:
            text += f"; linked to {', '.join(links)}"
        docs.append(("table", t.name, text))
        for c in t.visible_columns():
            vals = f"; values {' | '.join(c.samples[:6])}" if c.samples else ""
            docs.append(("column", f"{t.name}.{c.name}", f"{t.name.replace('_', ' ')} {c.name.replace('_', ' ')} ({c.type}){vals}"))
    return docs


def _rank_tables_from_hits(hits: list[tuple[str, float]], schema: SchemaInfo) -> list[str]:
    visible = {t.name.lower(): t.name for t in schema.visible_tables()}
    best: dict[str, float] = {}
    for ref, sim in hits:
        key = ref.split(".")[0].lower()
        if key in visible and sim > best.get(visible[key], -2.0):
            best[visible[key]] = sim
    return [n for n, _ in sorted(best.items(), key=lambda kv: -kv[1])]


class MemoryIndex:
    """Same interface, no database. Used by tests and by the retrieval comparison when Postgres is not available."""

    def __init__(self, embedder: Embedder):
        self.embedder = embedder
        self._docs: dict[str, list[tuple[str, str, list[float]]]] = {}

    def index_schema(self, session_id: str, schema: SchemaInfo) -> int:
        docs = schema_documents(schema)
        vecs = self.embedder.embed([d[2] for d in docs], "document")
        self._docs[session_id] = [(k, r, v) for (k, r, _), v in zip(docs, vecs)]
        return len(docs)

    def rank_tables(self, session_id: str, text: str, schema: SchemaInfo, k: int = 24) -> list[str]:
        q = self.embedder.embed([text], "query")[0]
        scored = sorted(((sum(a * b for a, b in zip(q, v)), r) for _, r, v in self._docs.get(session_id, [])), reverse=True)[:k]
        return _rank_tables_from_hits([(r, s) for s, r in scored], schema)


class PgVectorIndex:
    """pgvector-backed index. One table per embedding size (`schema_vectors_<dim>`), rows keyed by session."""

    def __init__(self, dsn: str | None = None, embedder: Embedder | None = None):
        self.dsn = dsn or config.PG_APP_DSN
        self.embedder = embedder or get_embedder()
        self.table = f"schema_vectors_{int(self.embedder.dim)}"

    def _conn(self):
        import psycopg
        return psycopg.connect(self.dsn, connect_timeout=config.PG_CONNECT_TIMEOUT_S)

    def ensure(self) -> None:
        dim = int(self.embedder.dim)
        with self._conn() as conn:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {self.table}(session text NOT NULL, kind text NOT NULL, ref text NOT NULL, "
                         f"content text NOT NULL, embedding vector({dim}) NOT NULL, PRIMARY KEY(session, kind, ref))")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {self.table}_hnsw ON {self.table} USING hnsw (embedding vector_cosine_ops)")

    @staticmethod
    def _lit(vec: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    def index_schema(self, session_id: str, schema: SchemaInfo) -> int:
        self.ensure()
        docs = schema_documents(schema)
        vecs = self.embedder.embed([d[2] for d in docs], "document")
        with self._conn() as conn:
            conn.execute(f"DELETE FROM {self.table} WHERE session = %s", (session_id,))
            with conn.cursor() as cur:
                cur.executemany(f"INSERT INTO {self.table}(session, kind, ref, content, embedding) VALUES (%s,%s,%s,%s,%s::vector)",
                                [(session_id, k, r, t, self._lit(v)) for (k, r, t), v in zip(docs, vecs)])
        obs.log("vector_index_built", documents=len(docs), embedder=self.embedder.name, dim=self.embedder.dim)
        return len(docs)

    def rank_tables(self, session_id: str, text: str, schema: SchemaInfo, k: int = 24) -> list[str]:
        q = self._lit(self.embedder.embed([text], "query")[0])
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT ref, 1 - (embedding <=> %s::vector) AS sim FROM {self.table} WHERE session = %s "
                f"ORDER BY embedding <=> %s::vector LIMIT %s", (q, session_id, q, k)).fetchall()
        return _rank_tables_from_hits([(r[0], float(r[1])) for r in rows], schema)

"""Where document chunks and their embedding vectors are kept (Phase 3b).

Two stores share one interface:
* MemoryDocStore: a Python dict. Used by the tests and for trying the feature with no database.
* PgDocStore: Postgres with the pgvector extension, in the application database `datachat_app`
  (never in the shop database). The same database already holds the schema-search vectors from Phase 1.

Every row belongs to a workspace: a random id the browser keeps for one visit. A search only looks at one workspace.
Uploads are deleted after config.DOC_TTL_HOURS.

No vector index on the chunk table, on purpose. A workspace holds at most a few hundred chunks, so an exact scan
(ORDER BY embedding <=> query) takes milliseconds, and the answers are exact. An approximate index (HNSW) combined with a
WHERE workspace = ... filter can return fewer than k rows, which would make answers quietly worse for no gain at this size.
"""
from __future__ import annotations

import math
import secrets
import time
from dataclasses import dataclass
from typing import Protocol

from . import config, obs
from .doc_loaders import Chunk


@dataclass
class DocInfo:
    id: str
    name: str
    pages: int
    chunks: int
    created_at: float            # unix seconds


@dataclass
class Hit:
    doc_id: str
    name: str
    page: int | None
    chunk_no: int
    content: str
    similarity: float            # cosine similarity, -1..1 (higher is closer)


class DocStore(Protocol):
    def add(self, workspace: str, name: str, pages: int, chunks: list[Chunk], vectors: list[list[float]]) -> DocInfo: ...
    def list(self, workspace: str) -> list[DocInfo]: ...
    def delete(self, workspace: str, doc_id: str) -> bool: ...
    def search(self, workspace: str, qvec: list[float], k: int) -> list[Hit]: ...
    def chunk_count(self, workspace: str) -> int: ...
    def purge_older_than(self, hours: float) -> int: ...
    def ping(self) -> None: ...


def _cos(a: list[float], b: list[float]) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class MemoryDocStore:
    def __init__(self):
        self._docs: dict[str, dict[str, tuple[DocInfo, list[Chunk], list[list[float]]]]] = {}

    def add(self, workspace, name, pages, chunks, vectors):
        info = DocInfo(secrets.token_hex(6), name, pages, len(chunks), time.time())
        self._docs.setdefault(workspace, {})[info.id] = (info, list(chunks), list(vectors))
        return info

    def list(self, workspace):
        return sorted((v[0] for v in self._docs.get(workspace, {}).values()), key=lambda d: d.created_at)

    def delete(self, workspace, doc_id):
        return self._docs.get(workspace, {}).pop(doc_id, None) is not None

    def search(self, workspace, qvec, k):
        scored = []
        for info, chunks, vecs in self._docs.get(workspace, {}).values():
            for c, v in zip(chunks, vecs):
                scored.append(Hit(info.id, info.name, c.page, c.chunk_no, c.content, _cos(qvec, v)))
        scored.sort(key=lambda h: -h.similarity)
        return scored[:k]

    def chunk_count(self, workspace):
        return sum(v[0].chunks for v in self._docs.get(workspace, {}).values())

    def purge_older_than(self, hours):
        cutoff, n = time.time() - hours * 3600, 0
        for ws in list(self._docs):
            for did in [d for d, v in self._docs[ws].items() if v[0].created_at < cutoff]:
                del self._docs[ws][did]
                n += 1
        return n

    def ping(self):
        return None


class PgDocStore:
    """pgvector-backed store. Tables are named for the vector size (`doc_files_768`), like the schema index."""

    def __init__(self, dim: int, dsn: str | None = None):
        self.dim = int(dim)
        self.dsn = dsn or config.PG_APP_DSN
        self.files = f"doc_files_{self.dim}"
        self.chunks = f"doc_chunks_{self.dim}"
        self._ready = False

    def _conn(self):
        import psycopg
        return psycopg.connect(self.dsn, connect_timeout=config.PG_CONNECT_TIMEOUT_S)

    def ping(self) -> None:
        with self._conn() as conn:
            conn.execute("SELECT 1")
        self.ensure()

    def ensure(self) -> None:
        if self._ready:
            return
        with self._conn() as conn:
            conn.execute(f"CREATE TABLE IF NOT EXISTS {self.files}(id text PRIMARY KEY, workspace text NOT NULL, name text NOT NULL, "
                         f"pages int NOT NULL, chunks int NOT NULL, created_at timestamptz NOT NULL DEFAULT now())")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {self.files}_ws ON {self.files}(workspace)")
            conn.execute(f"CREATE TABLE IF NOT EXISTS {self.chunks}(doc_id text NOT NULL REFERENCES {self.files}(id) ON DELETE CASCADE, "
                         f"workspace text NOT NULL, chunk_no int NOT NULL, page int, content text NOT NULL, "
                         f"embedding vector({self.dim}) NOT NULL, PRIMARY KEY(doc_id, chunk_no))")
            conn.execute(f"CREATE INDEX IF NOT EXISTS {self.chunks}_ws ON {self.chunks}(workspace)")
        self._ready = True

    @staticmethod
    def _lit(vec: list[float]) -> str:
        return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    def add(self, workspace, name, pages, chunks, vectors):
        self.ensure()
        doc_id = secrets.token_hex(6)
        with self._conn() as conn:                          # one transaction: all chunks or none
            row = conn.execute(f"INSERT INTO {self.files}(id, workspace, name, pages, chunks) VALUES (%s,%s,%s,%s,%s) "
                               f"RETURNING extract(epoch FROM created_at)", (doc_id, workspace, name, pages, len(chunks))).fetchone()
            with conn.cursor() as cur:
                cur.executemany(f"INSERT INTO {self.chunks}(doc_id, workspace, chunk_no, page, content, embedding) VALUES (%s,%s,%s,%s,%s,%s::vector)",
                                [(doc_id, workspace, c.chunk_no, c.page, c.content, self._lit(v)) for c, v in zip(chunks, vectors)])
        return DocInfo(doc_id, name, pages, len(chunks), float(row[0]))

    def list(self, workspace):
        self.ensure()
        with self._conn() as conn:
            rows = conn.execute(f"SELECT id, name, pages, chunks, extract(epoch FROM created_at) FROM {self.files} "
                                f"WHERE workspace = %s ORDER BY created_at, id", (workspace,)).fetchall()
        return [DocInfo(r[0], r[1], r[2], r[3], float(r[4])) for r in rows]

    def delete(self, workspace, doc_id):
        self.ensure()
        with self._conn() as conn:
            cur = conn.execute(f"DELETE FROM {self.files} WHERE id = %s AND workspace = %s", (doc_id, workspace))
            return cur.rowcount > 0

    def search(self, workspace, qvec, k):
        self.ensure()
        q = self._lit(qvec)
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT f.id, f.name, c.page, c.chunk_no, c.content, 1 - (c.embedding <=> %s::vector) "
                f"FROM {self.chunks} c JOIN {self.files} f ON f.id = c.doc_id WHERE c.workspace = %s "
                f"ORDER BY c.embedding <=> %s::vector LIMIT %s", (q, workspace, q, k)).fetchall()
        return [Hit(r[0], r[1], r[2], r[3], r[4], float(r[5])) for r in rows]

    def chunk_count(self, workspace):
        self.ensure()
        with self._conn() as conn:
            return int(conn.execute(f"SELECT coalesce(sum(chunks), 0) FROM {self.files} WHERE workspace = %s", (workspace,)).fetchone()[0])

    def purge_older_than(self, hours):
        self.ensure()
        with self._conn() as conn:
            n = conn.execute(f"DELETE FROM {self.files} WHERE created_at < now() - make_interval(secs => %s)", (hours * 3600,)).rowcount
        if n:
            obs.log("docs_purged", files=n)
        return n


def get_docstore(dim: int) -> DocStore:
    return MemoryDocStore() if config.DOCSTORE == "memory" else PgDocStore(dim)

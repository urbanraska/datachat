"""App store: sessions, history, glossary, verified queries, hidden schema objects.
Plain SQLite, one short-lived connection per call (simple and thread-safe)."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config
from .schema import tokens

DDL = """
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, kind TEXT, db_path TEXT, label TEXT, sample_values INTEGER, created REAL);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, question TEXT, sql TEXT, status TEXT,
  rounds INTEGER, latency_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, failure_type TEXT, feedback INTEGER, created REAL);
CREATE TABLE IF NOT EXISTS glossary(session TEXT, term TEXT, definition TEXT, PRIMARY KEY(session, term));
CREATE TABLE IF NOT EXISTS verified(id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, question TEXT, sql TEXT, fingerprint TEXT, created REAL);
CREATE TABLE IF NOT EXISTS hidden(session TEXT, tbl TEXT, col TEXT, PRIMARY KEY(session, tbl, col));
"""


class Store:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or config.APP_DB)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._c() as c:
            c.executescript(DDL)

    @contextmanager
    def _c(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # sessions ------------------------------------------------------------------
    def create_session(self, kind: str, db_path: Path, label: str, sample_values: bool = True) -> str:
        sid = uuid.uuid4().hex[:16]
        with self._c() as c:
            c.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)", (sid, kind, str(db_path), label, int(sample_values), time.time()))
        return sid

    def get_session(self, sid: str) -> dict | None:
        with self._c() as c:
            r = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    def cleanup_expired(self) -> int:
        cutoff = time.time() - config.SESSION_TTL_HOURS * 3600
        with self._c() as c:
            rows = c.execute("SELECT id, db_path FROM sessions WHERE kind='upload' AND created < ?", (cutoff,)).fetchall()
            for r in rows:
                Path(r["db_path"]).unlink(missing_ok=True)
                for t in ("history", "glossary", "verified", "hidden"):
                    c.execute(f"DELETE FROM {t} WHERE session=?", (r["id"],))
                c.execute("DELETE FROM sessions WHERE id=?", (r["id"],))
        return len(rows)

    # hidden --------------------------------------------------------------------
    def set_hidden(self, sid: str, tables: list[str], columns: list[tuple[str, str]]) -> None:
        with self._c() as c:
            c.execute("DELETE FROM hidden WHERE session=?", (sid,))
            c.executemany("INSERT OR IGNORE INTO hidden VALUES (?,?,?)", [(sid, t, "") for t in tables])
            c.executemany("INSERT OR IGNORE INTO hidden VALUES (?,?,?)", [(sid, t, col) for t, col in columns])

    def get_hidden(self, sid: str) -> tuple[set[str], set[tuple[str, str]]]:
        with self._c() as c:
            rows = c.execute("SELECT tbl, col FROM hidden WHERE session=?", (sid,)).fetchall()
        return {r["tbl"] for r in rows if r["col"] == ""}, {(r["tbl"], r["col"]) for r in rows if r["col"]}

    # glossary ------------------------------------------------------------------
    def get_glossary(self, sid: str) -> dict[str, str]:
        with self._c() as c:
            return {r["term"]: r["definition"] for r in c.execute("SELECT term, definition FROM glossary WHERE session=?", (sid,))}

    def set_glossary(self, sid: str, entries: dict[str, str]) -> None:
        with self._c() as c:
            c.execute("DELETE FROM glossary WHERE session=?", (sid,))
            c.executemany("INSERT INTO glossary VALUES (?,?,?)",
                          [(sid, t.strip(), d.strip()) for t, d in entries.items() if t.strip() and d.strip()][:50])

    # history -------------------------------------------------------------------
    def add_history(self, sid: str, question: str, sql: str, status: str, rounds: int, latency_ms: int,
                    tokens_in: int, tokens_out: int, failure_type: str | None) -> int:
        with self._c() as c:
            cur = c.execute(
                "INSERT INTO history(session,question,sql,status,rounds,latency_ms,tokens_in,tokens_out,failure_type,feedback,created)"
                " VALUES (?,?,?,?,?,?,?,?,?,NULL,?)",
                (sid, question, sql, status, rounds, latency_ms, tokens_in, tokens_out, failure_type, time.time()))
            return int(cur.lastrowid)

    def list_history(self, sid: str, limit: int = 50) -> list[dict]:
        with self._c() as c:
            return [dict(r) for r in c.execute("SELECT * FROM history WHERE session=? ORDER BY id DESC LIMIT ?", (sid, limit))]

    def recent_ok(self, sid: str, n: int = 2) -> list[tuple[str, str]]:
        with self._c() as c:
            rows = c.execute("SELECT question, sql FROM history WHERE session=? AND status IN ('ok','low_confidence') "
                             "AND question NOT LIKE '(edited)%' ORDER BY id DESC LIMIT ?", (sid, n)).fetchall()
        return [(r["question"], r["sql"]) for r in reversed(rows)]

    def set_feedback(self, history_id: int, value: int) -> dict | None:
        with self._c() as c:
            c.execute("UPDATE history SET feedback=? WHERE id=?", (value, history_id))
            r = c.execute("SELECT * FROM history WHERE id=?", (history_id,)).fetchone()
        return dict(r) if r else None

    # verified queries ----------------------------------------------------------
    def add_verified(self, sid: str, question: str, sql: str, fingerprint: str) -> None:
        with self._c() as c:
            c.execute("DELETE FROM verified WHERE session=? AND question=?", (sid, question))
            c.execute("INSERT INTO verified(session,question,sql,fingerprint,created) VALUES (?,?,?,?,?)",
                      (sid, question, sql, fingerprint, time.time()))

    def search_verified(self, sid: str, question: str, fingerprint: str, k: int = 3, min_sim: float = 0.3) -> list[tuple[str, str]]:
        qt = set(tokens(question))
        if not qt:
            return []
        with self._c() as c:
            rows = c.execute("SELECT question, sql FROM verified WHERE session=? AND fingerprint=?", (sid, fingerprint)).fetchall()
        scored = []
        for r in rows:
            rt = set(tokens(r["question"]))
            sim = len(qt & rt) / max(1, len(qt | rt))
            if sim >= min_sim:
                scored.append((sim, r["question"], r["sql"]))
        scored.sort(reverse=True)
        return [(q, s) for _, q, s in scored[:k]]

    def count_verified(self, sid: str) -> int:
        with self._c() as c:
            return c.execute("SELECT COUNT(*) FROM verified WHERE session=?", (sid,)).fetchone()[0]

    # stats ---------------------------------------------------------------------
    def stats(self, sid: str | None = None) -> dict:
        where, args = ("WHERE session=?", (sid,)) if sid else ("", ())
        with self._c() as c:
            r = c.execute(f"SELECT COUNT(*) n, AVG(latency_ms) lat, SUM(tokens_in) ti, SUM(tokens_out) tout, "
                          f"SUM(rounds>0) corrected, SUM(status='ok') ok, SUM(feedback=1) up, SUM(feedback=-1) down FROM history {where}", args).fetchone()
            fails = c.execute(f"SELECT failure_type, COUNT(*) n FROM history {where} {'AND' if sid else 'WHERE'} failure_type IS NOT NULL GROUP BY 1", args).fetchall()
        d = dict(r)
        d["failure_types"] = {f["failure_type"]: f["n"] for f in fails}
        return d

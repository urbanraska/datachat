"""FastAPI app: connect, schema, glossary, chat (SSE), query, history, feedback, stats."""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Iterator

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import coffee_pg, config, obs, seed
from .llm import get_provider
from .pipeline import Pipeline, PipelineConfig, SessionCtx
from .masking import get_masker
from .schema import SchemaInfo, introspect
from .store import Store

from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if not config.DEMO_DB.exists():
        seed.build(config.DEMO_DB)
    store.cleanup_expired()
    yield


app = FastAPI(title="DataChat", version="2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])

store = Store()
provider = get_provider()
pipeline = Pipeline(provider)
_schema_cache: dict[str, SchemaInfo] = {}
_vector_indexes: dict[str, object] = {}


# ---------------------------------------------------------------------------------------------
# startup + rate limiting
# ---------------------------------------------------------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)


@app.middleware("http")
async def request_log(request: Request, call_next):
    """Gives every request an id and writes one structured log line. Never logs bodies, questions or SQL."""
    rid = request.headers.get("x-request-id") or obs.new_request_id()
    obs.request_id.set(rid)
    t0 = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["x-request-id"] = rid
        return response
    finally:
        if request.url.path.startswith("/api/") and request.url.path != "/api/health":
            obs.log("http_request", "INFO" if status < 500 else "ERROR", method=request.method, path=request.url.path,
                    status=status, ms=round((time.perf_counter() - t0) * 1000))


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    if request.url.path in ("/api/chat", "/api/query") and config.RATE_LIMIT_PER_MIN > 0:
        ip = request.client.host if request.client else "?"
        now = time.monotonic()
        q = _hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= config.RATE_LIMIT_PER_MIN:
            return JSONResponse({"detail": "Rate limit exceeded; try again in a minute."}, status_code=429)
        q.append(now)
    return await call_next(request)


# ---------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------
def _pg_index(session_id: str, schema: SchemaInfo):
    """The schema-search index for a Postgres session, or None in keyword mode. Failure falls back to keyword search."""
    if config.SEARCH_MODE == "keyword":
        return None
    if session_id in _vector_indexes:
        return _vector_indexes[session_id]
    from .vecsearch import PgVectorIndex
    try:
        idx = PgVectorIndex()
        idx.ensure()
        idx.index_schema(session_id, schema)
    except Exception as e:
        obs.log("vector_index_unavailable", "WARNING", error_type=type(e).__name__)
        idx = None
    _vector_indexes[session_id] = idx
    return idx


def get_ctx(session_id: str) -> SessionCtx:
    s = store.get_session(session_id)
    is_pg = bool(s) and s["kind"] == "pg"
    if not s or (not is_pg and not Path(s["db_path"]).exists()):
        raise HTTPException(404, "Unknown or expired session. Reconnect a database.")
    schema = _schema_cache.get(session_id)
    if schema is None:
        if is_pg:
            from .pg import introspect_pg
            try:
                schema = introspect_pg(s["db_path"], sample_values=bool(s["sample_values"]), masker=get_masker(),
                                       pii_columns=coffee_pg.PII_COLUMNS)
            except Exception as e:
                obs.log("postgres_unreachable", "ERROR", error_type=type(e).__name__)
                raise HTTPException(503, "The Postgres database is not reachable. Is `docker compose up` running?") from None
        else:
            schema = introspect(Path(s["db_path"]), sample_values=bool(s["sample_values"]))
        _schema_cache[session_id] = schema
    tables, cols = store.get_hidden(session_id)
    schema.apply_hidden(tables, cols)
    ctx = SessionCtx(session_id, s["kind"], Path(s["db_path"]), schema, store)
    if is_pg:
        ctx.index = _pg_index(session_id, schema)
    return ctx


def sse(events: Iterator[dict]) -> Iterator[str]:
    try:
        for ev in events:
            name = ev.get("type", "message")
            yield f"event: {name}\ndata: {json.dumps(ev, default=str)}\n\n"
    except Exception as e:  # never leave the stream hanging
        yield f"event: error\ndata: {json.dumps({'type': 'error', 'message': f'{type(e).__name__}: {e}'})}\n\n"


def schema_payload(session_id: str, ctx: SessionCtx) -> dict:
    s = store.get_session(session_id)
    return {"session": session_id, "kind": s["kind"], "label": s["label"], "provider": provider.name,
            "tables": ctx.schema.to_public(), "glossary": store.get_glossary(session_id),
            "verified_count": store.count_verified(session_id)}


# ---------------------------------------------------------------------------------------------
# connect
# ---------------------------------------------------------------------------------------------
class DemoReq(BaseModel):
    sample_values: bool = True


@app.post("/api/connect/demo")
def connect_demo(req: DemoReq | None = None):
    req = req or DemoReq()
    sid = store.create_session("demo", config.DEMO_DB, "Ember Lane Coffee (demo data)", req.sample_values)
    store.set_glossary(sid, seed.DEMO_GLOSSARY)
    return schema_payload(sid, get_ctx(sid))


@app.post("/api/connect/coffee")
def connect_coffee(req: DemoReq | None = None):
    """Connect the Postgres coffee-shop database (docker compose up, then python -m app.coffee_pg seed)."""
    req = req or DemoReq()
    sid = store.create_session("pg", "pg:coffee", "Ember Lane Coffee (Postgres)", req.sample_values)  # type: ignore[arg-type]
    store.set_glossary(sid, coffee_pg.COFFEE_GLOSSARY)
    try:
        return schema_payload(sid, get_ctx(sid))
    except HTTPException:
        raise


@app.post("/api/connect/upload")
async def connect_upload(file: UploadFile = File(...), sample_values: bool = Query(True)):
    store.cleanup_expired()
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = config.UPLOAD_DIR / f"tmp_{int(time.time() * 1000)}.db"
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    size = 0
    try:
        with tmp.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"File larger than {config.MAX_UPLOAD_MB} MB.")
                f.write(chunk)
        with tmp.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                raise HTTPException(400, "Not a SQLite database file.")
        conn = sqlite3.connect(f"file:{tmp.as_posix()}?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            ok = conn.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            conn.close()
        if ok != "ok":
            raise HTTPException(400, "The database failed an integrity check.")
        sid = store.create_session("upload", tmp, (file.filename or "upload")[:60], sample_values)
        final = config.UPLOAD_DIR / f"{sid}.db"
        shutil.move(tmp, final)
        with store._c() as c:
            c.execute("UPDATE sessions SET db_path=? WHERE id=?", (str(final), sid))
        ctx = get_ctx(sid)
        if not ctx.schema.tables:
            raise HTTPException(400, "The database has no tables.")
        return schema_payload(sid, ctx)
    except sqlite3.DatabaseError as e:
        raise HTTPException(400, f"Could not open database: {e}")
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------
# schema / glossary
# ---------------------------------------------------------------------------------------------
@app.get("/api/schema")
def get_schema(session: str):
    return schema_payload(session, get_ctx(session))


class VisibilityReq(BaseModel):
    session: str
    hidden_tables: list[str] = Field(default_factory=list)
    hidden_columns: list[list[str]] = Field(default_factory=list)   # [[table, column], ...]


@app.put("/api/schema/visibility")
def set_visibility(req: VisibilityReq):
    ctx = get_ctx(req.session)
    store.set_hidden(req.session, req.hidden_tables, [(t, c) for t, c in req.hidden_columns])
    return schema_payload(req.session, get_ctx(req.session))


class GlossaryReq(BaseModel):
    session: str
    entries: dict[str, str]


@app.get("/api/glossary")
def get_glossary(session: str):
    get_ctx(session)
    return store.get_glossary(session)


@app.put("/api/glossary")
def put_glossary(req: GlossaryReq):
    get_ctx(req.session)
    store.set_glossary(req.session, req.entries)
    return store.get_glossary(req.session)


# ---------------------------------------------------------------------------------------------
# chat / query
# ---------------------------------------------------------------------------------------------
class ChatReq(BaseModel):
    session: str
    question: str = Field(min_length=2, max_length=1000)
    confidence: bool = False
    validate_sql: bool = True      # exposed for the demo/ablation toggle; the engine layer is always on
    agentic: bool | None = None   # None = server default (DATACHAT_AGENTIC); False = classic fixed pipeline


@app.post("/api/chat")
def chat(req: ChatReq):
    ctx = get_ctx(req.session)
    cfg = PipelineConfig(confidence_n=3 if req.confidence else 0, validate=req.validate_sql,
                         agentic=config.AGENTIC_DEFAULT if req.agentic is None else req.agentic,
                         review=config.REVIEWER == "on")
    return StreamingResponse(sse(pipeline.run(ctx, req.question.strip(), cfg)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class QueryReq(BaseModel):
    session: str
    sql: str = Field(min_length=2, max_length=20000)
    question: str = ""


@app.post("/api/query")
def run_query(req: QueryReq):
    ctx = get_ctx(req.session)
    result = None
    for ev in pipeline.run_sql(ctx, req.question or "edited SQL", req.sql):
        if ev.get("type") == "result":
            result = ev
    return result


# ---------------------------------------------------------------------------------------------
# history / feedback / stats
# ---------------------------------------------------------------------------------------------
@app.get("/api/history")
def history(session: str, limit: int = 50):
    get_ctx(session)
    return store.list_history(session, min(limit, 200))


class FeedbackReq(BaseModel):
    session: str
    history_id: int
    value: int = Field(ge=-1, le=1)


@app.post("/api/feedback")
def feedback(req: FeedbackReq):
    ctx = get_ctx(req.session)
    row = store.set_feedback(req.history_id, req.value)
    if not row or row["session"] != req.session:
        raise HTTPException(404, "Unknown history entry.")
    if req.value == 1 and row["status"] in ("ok", "low_confidence") and not row["question"].startswith("(edited)") and row["sql"]:
        store.add_verified(req.session, row["question"], row["sql"], ctx.schema.fingerprint())
    elif req.value == 1 and row["question"].startswith("(edited)"):
        store.add_verified(req.session, row["question"].replace("(edited) ", "", 1), row["sql"], ctx.schema.fingerprint())
    return {"ok": True, "verified_count": store.count_verified(req.session)}


@app.get("/api/stats")
def stats(session: str | None = None):
    return store.stats(session)


@app.get("/api/health")
def health():
    return {"ok": True, "provider": provider.name, "model": getattr(provider, "model", None)}

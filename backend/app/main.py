"""FastAPI app: connect, schema, glossary, chat (SSE), query, history, feedback, stats."""
from __future__ import annotations

import json
import re
import secrets
import shutil
import sqlite3
import tempfile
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
    if request.url.path in ("/api/chat", "/api/query", "/api/docs/upload", "/api/docs/ask") and config.RATE_LIMIT_PER_MIN > 0:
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


# ---------------------------------------------------------------------------------------------
# documents (Phase 3b): upload files, ask questions about them. See docs/adr/0004-document-qa.md
# ---------------------------------------------------------------------------------------------
from .doc_loaders import ALLOWED_EXTENSIONS, DocumentRejected  # noqa: E402
from .docqa import DocService, get_answerer  # noqa: E402

_docsvc: DocService | None = None
_docs_ready = False
_last_purge = 0.0                       # monotonic time of the last clean-up of old uploads
_WORKSPACE_RE = re.compile(r"^[A-Za-z0-9_-]{16,40}$")


def get_docs() -> DocService:
    """The document service, built on first use. Raises 404 when the feature is switched off, 503 when the store is down."""
    global _docsvc, _docs_ready, _last_purge
    if config.DOCS != "on":
        raise HTTPException(404, "Document questions are switched off on this server.")
    if _docsvc is None:
        from .docstore import get_docstore
        from .vecsearch import get_embedder
        emb = get_embedder()
        _docsvc = DocService(get_docstore(emb.dim), emb, get_answerer(provider))
    if not _docs_ready:
        try:
            _docsvc.store.ping()
        except Exception as e:
            obs.log("doc_store_unreachable", "ERROR", error_type=type(e).__name__)
            raise HTTPException(503, "The document store is not reachable right now. Try again in a minute.") from None
        _docs_ready = True
    if time.monotonic() - _last_purge > 600:         # remove expired uploads at most every 10 minutes, whenever the feature is used
        _last_purge = time.monotonic()
        try:
            _docsvc.store.purge_older_than(config.DOC_TTL_HOURS)
        except Exception as e:                       # a failed clean-up must never block a question
            obs.log("doc_purge_failed", "WARNING", error_type=type(e).__name__)
    return _docsvc


def _workspace(value: str | None, create: bool = False) -> str:
    if not value:
        if create:
            return secrets.token_urlsafe(16)
        raise HTTPException(400, "Missing workspace.")
    if not _WORKSPACE_RE.match(value):
        raise HTTPException(400, "Invalid workspace.")
    return value


def _doc_json(d) -> dict:
    return {"id": d.id, "name": d.name, "pages": d.pages, "chunks": d.chunks, "uploaded_at": d.created_at}


def _docs_failure(e: Exception):
    """Turn an unexpected failure inside the document code into a short, safe message."""
    obs.log("doc_request_failed", "ERROR", error_type=type(e).__name__)
    text = str(e)
    if isinstance(e, RuntimeError) and "quota" in text.lower():
        return HTTPException(503, text)
    if any(k in text for k in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")):
        return HTTPException(503, "The AI service is busy. Please try again in a minute.")
    return HTTPException(503, "Something went wrong while reading the documents. Please try again.")


@app.get("/api/docs/config")
def docs_config():
    on = config.DOCS == "on"
    return {"enabled": on, "accept": ",".join(ALLOWED_EXTENSIONS), "max_mb": config.DOC_MAX_MB, "max_files": config.DOC_MAX_FILES,
            "ttl_hours": config.DOC_TTL_HOURS, "ai_answers": getattr(provider, "name", "") == "gemini",
            "sends_text_to_google": getattr(provider, "name", "") == "gemini" or config.EMBEDDER.lower() == "gemini"}


@app.post("/api/docs/upload")
def docs_upload(file: UploadFile = File(...), workspace: str | None = Query(None)):
    svc = get_docs()
    ws = _workspace(workspace, create=True)
    name = re.sub(r"[\x00-\x1f\x7f]", "", Path(file.filename or "upload").name).strip()[:80] or "upload"
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Files of type {ext or 'without an extension'} are not supported. Use PDF, Word (.docx), .txt or .md.")
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    limit = int(config.DOC_MAX_MB * 1024 * 1024)
    size = 0
    fd, tmp_name = tempfile.mkstemp(dir=config.UPLOAD_DIR, suffix=ext, prefix="doc_")
    tmp = Path(tmp_name)
    try:
        with open(fd, "wb") as f:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"File larger than {config.DOC_MAX_MB:g} MB.")
                f.write(chunk)
        info = svc.ingest(ws, tmp, name)
        return {"workspace": ws, "document": _doc_json(info), "documents": [_doc_json(d) for d in svc.store.list(ws)]}
    except DocumentRejected as e:
        raise HTTPException(400, str(e)) from None
    except HTTPException:
        raise
    except Exception as e:
        raise _docs_failure(e) from None
    finally:
        tmp.unlink(missing_ok=True)


@app.get("/api/docs")
def docs_list(workspace: str = Query(...)):
    svc = get_docs()
    ws = _workspace(workspace)
    try:
        return {"workspace": ws, "documents": [_doc_json(d) for d in svc.store.list(ws)]}
    except Exception as e:
        raise _docs_failure(e) from None


@app.delete("/api/docs/{doc_id}")
def docs_delete(doc_id: str, workspace: str = Query(...)):
    svc = get_docs()
    ws = _workspace(workspace)
    try:
        if not svc.store.delete(ws, doc_id):
            raise HTTPException(404, "No such document.")
        return {"workspace": ws, "documents": [_doc_json(d) for d in svc.store.list(ws)]}
    except HTTPException:
        raise
    except Exception as e:
        raise _docs_failure(e) from None


class DocAskReq(BaseModel):
    workspace: str
    question: str = Field(min_length=2, max_length=500)


@app.post("/api/docs/ask")
def docs_ask(req: DocAskReq):
    svc = get_docs()
    ws = _workspace(req.workspace)
    try:
        a = svc.ask(ws, req.question)
    except Exception as e:
        raise _docs_failure(e) from None
    return {"answer": a.answer, "found": a.found, "mode": a.mode, "ms": a.ms,
            "sources": [{"n": s.n, "file": s.file, "page": s.page, "similarity": s.similarity, "text": s.text, "cited": s.cited}
                        for s in a.sources]}


@app.get("/api/stats")
def stats(session: str | None = None):
    return store.stats(session)


@app.get("/api/health")
def health():
    return {"ok": True, "provider": provider.name, "model": getattr(provider, "model", None), "docs": config.DOCS}

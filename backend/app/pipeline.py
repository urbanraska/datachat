"""The generation loop. A generator that yields `stage` events as work happens and finishes with one
`result` event. Stages: ground -> generate -> validate -> (correct) -> plan -> execute -> confidence -> reply."""
from __future__ import annotations

import re

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from . import config, obs
from .adapter import ExecResult, QueryRefused, SQLiteAdapter
from .llm import GenRequest, LLMProvider, SQLAnswer, ToolTurn
from .schema import SchemaInfo, render, select_tables, tokens
from .seed import ANCHOR
from .store import Store
from .tools import ToolBox
from .validate import ValidationResult, validate


@dataclass
class PipelineConfig:
    grounding: str = "full"        # "full" | "names"  (names = ungrounded baseline for the eval ablation)
    validate: bool = True
    correct: bool = True           # one correction round, never more
    fewshot: bool = True           # retrieve verified queries
    glossary: bool = True
    confidence_n: int = 0          # extra sampled candidates for the agreement score (0 = off)
    max_rows: int = config.MAX_ROWS
    agentic: bool = False          # agentic RAG: the model gathers its own context with tools before writing SQL
    max_agent_steps: int = config.MAX_AGENT_STEPS
    review: bool = False           # Phase 2: second-opinion reviewer (Google ADK); at most one revision, never a loop


@dataclass
class SessionCtx:
    session_id: str
    kind: str                      # demo | upload | pg
    db_path: Any                   # Path for SQLite files; a target name such as "pg:coffee" for Postgres
    schema: SchemaInfo
    store: Store
    index: Any = None              # optional vector index (see vecsearch.py)

    @property
    def dialect(self) -> str:
        return "postgres" if self.kind == "pg" else "sqlite"

    @property
    def today(self) -> str:
        # The seeded demo data ends on a fixed day, so "today" is that day (otherwise "last month" would be empty).
        # Uploaded databases use the real date.
        return ANCHOR.isoformat() if self.kind in ("demo", "pg") else date.today().isoformat()

    def vector_rank(self, text: str) -> list[str]:
        """Tables ranked by embedding similarity; [] when no index or in keyword mode. Never raises: a vector failure
        just means the keyword ranking is used."""
        if self.index is None or config.SEARCH_MODE == "keyword":
            return []
        try:
            return self.index.rank_tables(self.session_id, text, self.schema)
        except Exception as e:
            obs.log("vector_search_failed", "WARNING", error_type=type(e).__name__)
            return []


def load_threshold(default: float = 0.34) -> float:
    try:
        return float(json.loads(config.CONFORMAL_FILE.read_text())["threshold"])
    except Exception:
        return default


def signature(res: ExecResult) -> str:
    """Order-insensitive fingerprint of a result set (used for agreement + eval comparison)."""
    norm = sorted(json.dumps([round(v, 4) if isinstance(v, float) else v for v in r], default=str) for r in res.rows[:500])
    return hashlib.sha1(("|".join(norm) + f"#{len(res.columns)}").encode()).hexdigest()[:12]


# --- write-intent guard -----------------------------------------------------------------------
# DataChat is read-only. A request to change or delete data is answered with a plain refusal straight away,
# without asking the model (so it never "helpfully" explains how to delete things, and costs no tokens).
# The database layer would refuse such SQL anyway; this just gives a clear, immediate answer.
_WRITE_LEAD = re.compile(
    r"^\W*(?:(?:please|kindly|pls)\W+)?(?:(?:can|could|would|will)\s+you\W+)?(?:go\s+ahead\s+and\s+|now\s+|then\s+)?"
    r"(?:delete|drop|truncate|erase|wipe|insert|alter|remove)\b", re.I)
_WRITE_SQL = re.compile(
    r"\b(?:delete\s+from|drop\s+(?:table|database|view|index|schema)|truncate\s+table|insert\s+into|alter\s+table|"
    r"update\s+\w+\s+set|create\s+table)\b", re.I)
_WRITE_TARGET = re.compile(
    r"\b(?:delete|drop|truncate|erase|wipe|remove)\s+(?:all|every|the|my|any|those|these)?\s*(?:\w+\s+)?"
    r"(?:tables?|database|records?|rows?|customers?|orders?|products?|payments?|data)\b", re.I)


def is_write_request(question: str) -> bool:
    """True when the user asks to change or delete data (DataChat only reads)."""
    return bool(_WRITE_LEAD.search(question) or _WRITE_SQL.search(question) or _WRITE_TARGET.search(question))


def classify_error(err: str, ftype: str | None) -> str:
    if ftype:
        return ftype
    e = err.lower()
    if "budget" in e or "interrupted" in e:
        return "timeout"
    if "no such column" in e or "no such table" in e or "does not exist" in e:
        return "unknown_name"
    if "syntax" in e:
        return "syntax"
    if "refused" in e or "not authorized" in e or "permission denied" in e:
        return "not_select"
    return "other"


def _default_chart(res: ExecResult) -> dict | None:
    if len(res.columns) < 2 or len(res.rows) < 2 or len(res.rows) > 60:
        return None
    first = res.rows[0]
    x, y = res.columns[0], res.columns[1]
    if isinstance(first[1], (int, float)) and not isinstance(first[0], (int, float)):
        kind = "line" if any(k in x.lower() for k in ("date", "month", "day", "week", "year", "time")) else "bar"
        return {"type": kind, "x": x, "y": y}
    return None


def finalize_chart(spec, res: ExecResult) -> dict | None:
    if spec is not None:
        cols = {c.lower(): c for c in res.columns}
        x, y = cols.get(spec.x.lower()), cols.get(spec.y.lower())
        if x and y and res.rows:
            yi = res.columns.index(y)
            if all(isinstance(r[yi], (int, float)) or r[yi] is None for r in res.rows[:20]):
                return {"type": spec.type, "x": x, "y": y}
    return _default_chart(res)


class Pipeline:
    def __init__(self, provider: LLMProvider, adapter: SQLiteAdapter | None = None, reviewer: Any = None):
        self.provider = provider
        self.reviewer = reviewer        # injectable for tests; None = use the configured one when cfg.review is on
        self.adapter = adapter or SQLiteAdapter()
        self._pg_adapter = None

    def adapter_for(self, ctx: SessionCtx):
        """SQLite sessions use the (injectable) SQLite adapter; Postgres sessions use PostgresAdapter, imported lazily
        so a SQLite-only install does not need psycopg."""
        if ctx.dialect == "postgres":
            if self._pg_adapter is None:
                from .pg import PostgresAdapter
                self._pg_adapter = PostgresAdapter()
            return self._pg_adapter
        return self.adapter

    # ------------------------------------------------------------------------------------------
    def _stage(self, trace: list, name: str, status: str, detail: str = "", ms: int = 0, **extra) -> dict:
        ev = {"type": "stage", "name": name, "status": status, "detail": detail, "ms": ms, **extra}
        trace.append(ev)
        # structured log: names, statuses and timings only (never question text, SQL or values)
        obs.log("pipeline_stage", "WARNING" if status == "fail" else "INFO", stage=name, status=status, ms=ms,
                tool=extra.get("tool"), failure_type=extra.get("failure_type"))
        return ev

    def _attempt(self, ctx: SessionCtx, sql: str, cfg: PipelineConfig, trace: list):
        """validate -> plan -> execute. Generator; returns (ExecResult|None, error, failure_type, warnings, tables)."""
        warnings: list[str] = []
        tables: list[str] = []
        if cfg.validate:
            t = time.monotonic()
            v: ValidationResult = validate(sql, ctx.schema, ctx.dialect)
            ms = int((time.monotonic() - t) * 1000)
            if not v.ok:
                yield self._stage(trace, "validate", "fail", v.error_text, ms, failure_type=v.failure_type)
                return None, v.error_text, v.failure_type, warnings, tables
            warnings += v.warnings
            tables = v.tables
            yield self._stage(trace, "validate", "ok", "single SELECT; all tables and columns resolve against the visible schema", ms)
            sql = v.sql
        else:
            yield self._stage(trace, "validate", "skipped", "validation disabled (ablation)")

        adapter = self.adapter_for(ctx)
        try:
            conn = adapter.connect(ctx.db_path, ctx.schema.hidden_tables(), ctx.schema.hidden_columns())
        except Exception as e:      # database unreachable (for example Postgres is down)
            msg = f"Could not connect to the database ({type(e).__name__})."
            yield self._stage(trace, "execute", "fail", msg, 0, failure_type="db_unavailable")
            return None, msg, "db_unavailable", warnings, tables
        try:
            rows = {t.name.lower(): t.row_count for t in ctx.schema.tables.values()}
            flags = adapter.plan_flags(conn, sql, rows)
            warnings += flags
            yield self._stage(trace, "plan", "warn" if flags else "ok",
                              "; ".join(flags) if flags else "query plan looks fine (indexed / small tables)")
            t = time.monotonic()
            try:
                res = adapter.execute(conn, sql, cfg.max_rows)
            except QueryRefused as e:
                yield self._stage(trace, "execute", "fail", str(e), int((time.monotonic() - t) * 1000), failure_type=e.kind)
                return None, str(e), e.kind, warnings, tables
            how = "read-only role + read-only transaction" if ctx.dialect == "postgres" else "read-only connection + authorizer"
            detail = f"{len(res.rows)} row(s) in {res.elapsed_ms} ms via {how}" + \
                     (" (truncated)" if res.truncated else "")
            yield self._stage(trace, "execute", "ok", detail, res.elapsed_ms)
            return res, "", None, warnings, tables
        finally:
            conn.close()

    def _quiet_attempt(self, ctx: SessionCtx, sql: str, cfg: PipelineConfig):
        """validate -> plan -> execute without emitting stages. Returns the same tuple as _attempt."""
        gen = self._attempt(ctx, sql, cfg, [])
        try:
            while True:
                next(gen)
        except StopIteration as stop:
            return stop.value

    def _review(self, ctx: SessionCtx, question: str, cfg: PipelineConfig, trace: list, req: GenRequest,
                answer: SQLAnswer, res: ExecResult, warnings: list, tables: list):
        """Phase 2. One second opinion on a finished answer, and at most one revision.
        Fails open: if the reviewer errors or times out the answer is shown as before.
        Generator; returns (answer, res, warnings, tables, review_info, tok_in, tok_out)."""
        from . import reviewer as rv
        reviewer = self.reviewer or rv.get_reviewer()
        same = (answer, res, warnings, tables)
        if reviewer is None:
            yield self._stage(trace, "review", "skipped", "reviewer is off (DATACHAT_REVIEWER=off)")
            return (*same, None, 0, 0)
        t = time.monotonic()
        inp = rv.ReviewInput(question=question, sql=answer.sql, dialect=ctx.dialect, schema_text=req.schema_text,
                             glossary=req.glossary, columns=res.columns, rows=res.rows, truncated=res.truncated)
        try:
            out = reviewer.review(inp)
        except Exception as e:      # fail open: a broken reviewer must never block an answer
            obs.log("reviewer_failed", "WARNING", error_type=type(e).__name__)
            yield self._stage(trace, "review", "skipped", f"reviewer unavailable ({type(e).__name__}); answer shown unreviewed",
                              int((time.monotonic() - t) * 1000))
            return (*same, None, 0, 0)
        v = out.verdict
        info: dict[str, Any] = {"verdict": v.verdict, "issues": v.issues, "suggestion": v.suggestion, "revised": False}
        if v.verdict == "approve":
            obs.log("reviewer_verdict", verdict="approve", ms=out.ms)
            yield self._stage(trace, "review", "ok", "second opinion agrees with the answer", out.ms)
            return (*same, info, 0, 0)

        issues = "; ".join(v.issues) or "the reviewer doubts this answer"
        flagged = list(warnings) + [f"Reviewer doubts this answer: {issues}"]
        obs.log("reviewer_verdict", "WARNING", verdict="revise", ms=out.ms, issues=len(v.issues))
        if not cfg.correct:
            yield self._stage(trace, "review", "warn", f"reviewer doubts the answer: {issues}", out.ms)
            return (answer, res, flagged, tables, info, 0, 0)
        feedback = f"A reviewer found a problem with the SQL: {issues}. {v.suggestion}".strip()
        try:
            gen2 = self.provider.generate(GenRequest(**{**req.__dict__, "feedback": (answer.sql, feedback)}))
            new = gen2.answers[0]
        except Exception as e:
            yield self._stage(trace, "review", "warn", f"reviewer doubts the answer ({issues}); revision failed ({type(e).__name__})", out.ms)
            return (answer, res, flagged, tables, info, 0, 0)
        r2, err2, _ft, w2, t2 = self._quiet_attempt(ctx, new.sql, cfg) if new.sql.strip() else (None, "no SQL", None, [], [])
        if r2 is None:
            yield self._stage(trace, "review", "warn",
                              f"reviewer doubts the answer ({issues}); the revised SQL did not pass the guards, so the first answer is kept",
                              int((time.monotonic() - t) * 1000))
            return (answer, res, flagged, tables, info, gen2.tokens_in, gen2.tokens_out)
        info["revised"] = True
        info["first_sql"] = answer.sql
        yield self._stage(trace, "review", "ok",
                          f"reviewer found a problem ({issues}); answer revised once and re-checked by the guards (the revision is not reviewed again)",
                          int((time.monotonic() - t) * 1000))
        return (new, r2, list(w2) + ["Revised after review; the revised SQL was not reviewed again."], t2, info,
                gen2.tokens_in, gen2.tokens_out)

    def _quiet_signature(self, ctx: SessionCtx, sql: str, cfg: PipelineConfig) -> str | None:
        """Run a candidate without emitting stages; None when it fails."""
        scratch: list = []
        gen = self._attempt(ctx, sql, cfg, scratch)
        try:
            while True:
                next(gen)
        except StopIteration as stop:
            res = stop.value[0]
        return signature(res) if res is not None else None

    # ------------------------------------------------------------------------------------------
    def _agentic_ground(self, ctx: SessionCtx, question: str, cfg: PipelineConfig, trace: list):
        """Research loop. The model sees only the table names and a few tools; it decides what to look up.
        Generator: yields stage events, returns (schema_text, glossary, examples, context, tok_in, tok_out, info).
        Guardrails: step cap, repeat-call refusal, tools cannot run SQL, any failure falls back to the classic lookup."""
        context = ctx.store.recent_ok(ctx.session_id, 2)
        visible = ctx.schema.visible_tables()
        box = ToolBox(ctx, question)
        areq = GenRequest(question=question, schema_text=", ".join(t.name for t in visible), today=ctx.today, context=context,
                          dialect=ctx.dialect)
        turns: list[ToolTurn] = []
        tok_in = tok_out = 0
        used: list[str] = []
        fallback = ""
        yield self._stage(trace, "ground", "ok", f"agent mode: starting from the {len(visible)} table names only")
        for _ in range(cfg.max_agent_steps):
            t = time.monotonic()
            try:
                step = self.provider.agent_step(areq, turns)
            except Exception as e:
                fallback = f"the agent step failed ({type(e).__name__}); used the standard lookup instead"
                yield self._stage(trace, "retrieve", "skipped", fallback)
                break
            tok_in += step.tokens_in
            tok_out += step.tokens_out
            ms = int((time.monotonic() - t) * 1000)
            if step.tool_call is None or step.tool_call.name == "finish":
                yield self._stage(trace, "retrieve", "ok", "enough context gathered" + (f" ({step.thought})" if step.thought else ""), ms, tool="finish")
                break
            call = step.tool_call
            text, summary = box.call(call.name, call.args)
            used.append(call.name)
            turns.append(ToolTurn(call, text, step.raw))
            shown = ", ".join(f"{k}={str(v)[:40]!r}" for k, v in call.args.items())
            yield self._stage(trace, "retrieve", "ok", f"{call.name}({shown}) -> {summary}", ms, tool=call.name)
        else:
            yield self._stage(trace, "retrieve", "warn", f"step limit of {cfg.max_agent_steps} reached; continuing with what was gathered")

        glossary = dict(box.terms)
        if cfg.glossary:   # safety net: a defined term that literally appears in the question is always applied
            qtok = set(tokens(question))
            for k, v in ctx.store.get_glossary(ctx.session_id).items():
                if tokens(k) and set(tokens(k)) <= qtok:
                    glossary.setdefault(k, v)
        if box.seen_tables:
            schema_text = box.evidence_schema_text()
        else:   # the agent never found a schema: do not leave the model blind
            fallback = fallback or "the agent found no tables; used the standard lookup instead"
            schema_text = render(ctx.schema, select_tables(question, ctx.schema, " ".join(glossary.values())), cfg.grounding)
            yield self._stage(trace, "retrieve", "warn", fallback)
        info = {"steps": len(used), "tools": used, "tables": list(box.seen_tables), "terms": list(glossary), "fallback": bool(fallback)}
        return schema_text, glossary, (box.examples if cfg.fewshot else []), context, tok_in, tok_out, info

    # ------------------------------------------------------------------------------------------
    def run(self, ctx: SessionCtx, question: str, cfg: PipelineConfig | None = None) -> Iterator[dict]:
        cfg = cfg or PipelineConfig()
        started = time.monotonic()
        trace: list[dict] = []
        tok_in = tok_out = 0

        # 0 GUARD: this app never changes data, so say so immediately -------------------------------
        if is_write_request(question):
            yield self._stage(trace, "validate", "fail", "refused: this assistant can only read data, never change or delete it")
            yield self._finish(ctx, question, trace, started, status="error", sql="",
                               error="I can only read your data; I never change or delete anything.",
                               failure_type="not_select")
            return

        # 1 GROUND ----------------------------------------------------------------------------
        agent_info: dict | None = None
        if cfg.agentic:
            schema_text, glossary_req, examples, context, a_in, a_out, agent_info = yield from self._agentic_ground(ctx, question, cfg, trace)
            tok_in += a_in
            tok_out += a_out
        else:
            t = time.monotonic()
            glossary_all = ctx.store.get_glossary(ctx.session_id) if cfg.glossary else {}
            qtok = set(tokens(question))
            fired = {k: v for k, v in glossary_all.items() if tokens(k) and set(tokens(k)) <= qtok}
            extra = " ".join(fired.keys()) + " " + " ".join(fired.values())
            names = select_tables(question, ctx.schema, extra, vector_ranked=ctx.vector_rank(question + " " + extra),
                                  mode=config.SEARCH_MODE)
            schema_text = render(ctx.schema, names, cfg.grounding)
            examples = ctx.store.search_verified(ctx.session_id, question, ctx.schema.fingerprint()) if cfg.fewshot else []
            context = ctx.store.recent_ok(ctx.session_id, 2)
            glossary_req = glossary_all if cfg.glossary else {}
            detail = f"{len(names)} table(s) sent: {', '.join(names)}"
            if fired:
                detail += f"; glossary applied: {', '.join(fired)}"
            if examples:
                detail += f"; {len(examples)} verified example(s) retrieved"
            yield self._stage(trace, "ground", "ok", detail, int((time.monotonic() - t) * 1000))

        req = GenRequest(question=question, schema_text=schema_text, today=ctx.today,
                         glossary=glossary_req, examples=examples, context=context, dialect=ctx.dialect)

        # 2 GENERATE --------------------------------------------------------------------------
        t = time.monotonic()
        try:
            gen = self.provider.generate(req)
        except Exception as e:  # network / quota / parse failures
            yield self._stage(trace, "generate", "fail", f"{type(e).__name__}: {str(e)[:200]}")
            yield self._finish(ctx, question, trace, started, status="error", sql="", error=f"The model call failed: {e}",
                               failure_type="llm_error", tokens=(tok_in, tok_out), agent=agent_info)
            return
        tok_in += gen.tokens_in
        tok_out += gen.tokens_out
        answer: SQLAnswer = gen.answers[0]
        yield self._stage(trace, "generate", "ok", f"{self.provider.name}: structured answer received", int((time.monotonic() - t) * 1000))

        if answer.clarification and not answer.sql.strip():
            yield self._finish(ctx, question, trace, started, status="clarify", sql="", answer=answer,
                               clarification={"question": answer.clarification.question, "options": answer.clarification.options},
                               tokens=(tok_in, tok_out), agent=agent_info)
            return

        # 3-5 VALIDATE / CORRECT / PLAN / EXECUTE ------------------------------------------------
        correction: dict[str, Any] | None = None
        rounds = 0
        while True:
            res, err, ftype, warnings, tables = yield from self._attempt(ctx, answer.sql, cfg, trace)
            if res is not None:
                break
            if cfg.correct and rounds == 0:
                rounds = 1
                correction = {"first_sql": answer.sql, "first_error": err}
                yield self._stage(trace, "correct", "running", "sending the real error back to the model (one round only)")
                t = time.monotonic()
                try:
                    gen2 = self.provider.generate(GenRequest(**{**req.__dict__, "feedback": (answer.sql, err)}))
                except Exception as e:
                    yield self._stage(trace, "correct", "fail", f"{type(e).__name__}: {str(e)[:200]}")
                    yield self._finish(ctx, question, trace, started, status="error", sql=answer.sql, answer=answer, error=err,
                                       failure_type=classify_error(err, ftype), rounds=rounds, correction=correction, tokens=(tok_in, tok_out), agent=agent_info)
                    return
                tok_in += gen2.tokens_in
                tok_out += gen2.tokens_out
                answer = gen2.answers[0]
                if not answer.sql.strip():
                    yield self._stage(trace, "correct", "fail", "model returned no SQL")
                    yield self._finish(ctx, question, trace, started, status="error", sql=correction["first_sql"], error=err,
                                       failure_type=classify_error(err, ftype), rounds=rounds, correction=correction, tokens=(tok_in, tok_out), agent=agent_info)
                    return
                yield self._stage(trace, "correct", "ok", "corrected SQL received; re-validating", int((time.monotonic() - t) * 1000))
                continue
            yield self._finish(ctx, question, trace, started, status="error", sql=answer.sql, answer=answer, error=err,
                               failure_type=classify_error(err, ftype), rounds=rounds, correction=correction, tokens=(tok_in, tok_out), agent=agent_info)
            return

        # 5b REVIEW (optional, Phase 2) ------------------------------------------------------------
        review_info = None
        if cfg.review:
            answer, res, warnings, tables, review_info, r_in, r_out = yield from self._review(
                ctx, question, cfg, trace, req, answer, res, warnings, tables)
            tok_in += r_in
            tok_out += r_out

        # 6 CONFIDENCE (optional) -----------------------------------------------------------------
        confidence = None
        status = "ok"
        alternatives: list[dict] = []
        if cfg.confidence_n > 0:
            t = time.monotonic()
            try:
                extra_gen = self.provider.generate(GenRequest(**{**req.__dict__, "n": cfg.confidence_n, "temperature": 0.7}))
                tok_in += extra_gen.tokens_in
                tok_out += extra_gen.tokens_out
                primary_sig = signature(res)
                groups: dict[str, dict] = {primary_sig: {"sql": answer.sql, "explanation": answer.explanation, "votes": 1}}
                agree = 0
                for cand in extra_gen.answers:
                    sig = self._quiet_signature(ctx, cand.sql, cfg) if cand.sql.strip() else None
                    if sig == primary_sig:
                        agree += 1
                        groups[primary_sig]["votes"] += 1
                    elif sig:
                        g = groups.setdefault(sig, {"sql": cand.sql, "explanation": cand.explanation, "votes": 0})
                        g["votes"] += 1
                n = max(1, len(extra_gen.answers))
                agreement = agree / n
                tau = load_threshold()
                confidence = {"agreement": round(agreement, 3), "nonconformity": round(1 - agreement, 3), "threshold": tau, "samples": n}
                if (1 - agreement) > tau:
                    status = "low_confidence"
                    alternatives = sorted(groups.values(), key=lambda g: -g["votes"])
                yield self._stage(trace, "confidence", "ok" if status == "ok" else "warn",
                                  f"{agree}/{n} sampled candidates agree (nonconformity {1 - agreement:.2f} vs threshold {tau:.2f})",
                                  int((time.monotonic() - t) * 1000))
            except Exception as e:
                yield self._stage(trace, "confidence", "skipped", f"{type(e).__name__}: {str(e)[:120]}")

        yield self._finish(ctx, question, trace, started, status=status, sql=answer.sql, answer=answer, res=res,
                           warnings=warnings, tables=tables, rounds=rounds, correction=correction, confidence=confidence,
                           alternatives=alternatives, tokens=(tok_in, tok_out), agent=agent_info, review=review_info)

    # ------------------------------------------------------------------------------------------
    def run_sql(self, ctx: SessionCtx, question: str, sql: str, cfg: PipelineConfig | None = None) -> Iterator[dict]:
        """Edited-SQL path: same guard stack, no LLM, no correction."""
        cfg = cfg or PipelineConfig()
        started = time.monotonic()
        trace: list[dict] = []
        cfg = PipelineConfig(**{**cfg.__dict__, "validate": True})
        yield self._stage(trace, "ground", "skipped", "user-edited SQL; no model call")
        res, err, ftype, warnings, tables = yield from self._attempt(ctx, sql, cfg, trace)
        if res is None:
            yield self._finish(ctx, f"(edited) {question}", trace, started, status="error", sql=sql, error=err,
                               failure_type=classify_error(err, ftype))
            return
        yield self._finish(ctx, f"(edited) {question}", trace, started, status="ok", sql=sql, res=res, warnings=warnings,
                           tables=tables, explanation="Your edited query, run through the same safety checks.")

    # ------------------------------------------------------------------------------------------
    def _finish(self, ctx: SessionCtx, question: str, trace: list, started: float, *, status: str, sql: str,
                answer: SQLAnswer | None = None, res: ExecResult | None = None, error: str = "",
                failure_type: str | None = None, rounds: int = 0, correction: dict | None = None,
                confidence: dict | None = None, alternatives: list | None = None, clarification: dict | None = None,
                warnings: list | None = None, tables: list | None = None, tokens: tuple[int, int] = (0, 0),
                explanation: str | None = None, agent: dict | None = None, review: dict | None = None) -> dict:
        latency = int((time.monotonic() - started) * 1000)
        if status in ("ok", "low_confidence") and res is not None and not res.rows and failure_type is None:
            failure_type = "empty"
        hid = ctx.store.add_history(ctx.session_id, question, sql, status, rounds, latency, tokens[0], tokens[1], failure_type)
        obs.log("pipeline_result", "ERROR" if status == "error" else "INFO", status=status, failure_type=failure_type,
                rounds=rounds, latency_ms=latency, tokens_in=tokens[0], tokens_out=tokens[1],
                rows=len(res.rows) if res is not None else 0, dialect=ctx.dialect, session_kind=ctx.kind,
                agent_steps=(agent or {}).get("steps"), question_hash=obs.short_hash(question), question_chars=len(question))
        out: dict[str, Any] = {
            "type": "result", "history_id": hid, "status": status, "question": question, "sql": sql,
            "explanation": explanation or (answer.explanation if answer else ""),
            "assumptions": answer.assumptions if answer else [],
            "tables_used": tables or (answer.tables_used if answer else []),
            "warnings": warnings or [], "error": error, "failure_type": failure_type, "rounds": rounds,
            "correction": correction, "confidence": confidence, "alternatives": alternatives or [],
            "clarification": clarification, "trace": trace, "latency_ms": latency,
            "tokens": {"in": tokens[0], "out": tokens[1]},
            "columns": [], "rows": [], "truncated": False, "chart": None, "agent": agent, "review": review,
        }
        if res is not None:
            out.update(columns=res.columns, rows=res.rows, truncated=res.truncated, executed_sql=res.executed_sql,
                       chart=finalize_chart(answer.chart if answer else None, res))
        self._stage(trace, "reply", "ok" if status in ("ok", "low_confidence", "clarify") else "fail", status, latency)
        return out

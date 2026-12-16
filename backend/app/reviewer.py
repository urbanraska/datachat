"""Phase 2: the reviewer. A second set of agents, built with Google ADK, that reads a finished answer
(question + SQL + a small summary of the result) and says whether the SQL really answers the question.

Why this exists: the guards in validate.py catch mistakes we thought of (fan-out, SUM(DISTINCT), hidden
columns). The reviewer is for the rest: a wrong status filter, a glossary definition ignored, the wrong
time window, the wrong grain. It is a second opinion from a model, so it is NOT a proof. See
docs/adr/0002-reviewer-agent.md for what it does and does not do.

Shape (ADK 2 graph Workflow):  START -> auditor -> judge
  auditor  LlmAgent  writes a short checklist of findings          (state key: "audit")
  judge    LlmAgent  reads {audit}, returns a structured verdict   (state key: "verdict")

Everything is opt-in (DATACHAT_REVIEWER=on) and fails open: if the reviewer errors or times out, the
answer is shown as before and the stage says "skipped".
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from . import config, obs

APP_NAME = "datachat_reviewer"
MAX_PREVIEW_ROWS = 5
CATEGORICAL_MAX = 12          # a text column shows its values only if it has this few distinct values


class Verdict(BaseModel):
    """What the judge returns. `revise` asks the pipeline for one corrected attempt."""
    verdict: Literal["approve", "revise"]
    issues: list[str] = Field(default_factory=list, description="Short, concrete problems. Empty when approving.")
    suggestion: str = Field(default="", description="One sentence telling the SQL writer what to change.")


@dataclass
class ReviewInput:
    question: str
    sql: str
    dialect: str
    schema_text: str
    glossary: dict[str, str]
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False


@dataclass
class ReviewOutput:
    verdict: Verdict
    ms: int = 0
    audit: str = ""


class Reviewer(Protocol):
    def review(self, inp: ReviewInput) -> ReviewOutput: ...


# ---------------------------------------------------------------------------------------------
# What the reviewer is allowed to see of the result (privacy rule: no free-text values)
# ---------------------------------------------------------------------------------------------
def summarize_result(columns: list[str], rows: list[list[Any]], truncated: bool, masker=None) -> str:
    """Numbers are shown. Text is shown only for small categorical columns (<= 12 distinct values), and
    then through the masker. A column of names or emails has many distinct values, so it is hidden."""
    n = len(rows)
    lines = [f"rows: {n}{'+ (truncated)' if truncated else ''}; columns: {', '.join(columns) or '(none)'}"]
    visible: list[list[str]] = []
    hide: dict[int, str] = {}
    for j, _ in enumerate(columns):
        col = [r[j] for r in rows if j < len(r)]
        texts = [v for v in col if isinstance(v, str)]
        if texts and len(set(texts)) > CATEGORICAL_MAX:
            hide[j] = f"<text, {len(set(texts))} distinct values hidden>"
    for r in rows[:MAX_PREVIEW_ROWS]:
        cells: list[str] = []
        for j, v in enumerate(r):
            if j in hide:
                cells.append(hide[j])
            elif isinstance(v, str):
                cells.append(masker.mask_many([v])[0] if masker else v)
            else:
                cells.append(str(v))
        visible.append(cells)
    for cells in visible:
        lines.append(" | ".join(cells))
    num_cols = [j for j in range(len(columns)) if rows and all(isinstance(r[j], (int, float)) and not isinstance(r[j], bool)
                                                                 for r in rows if j < len(r) and r[j] is not None)]
    for j in num_cols:
        vals = [r[j] for r in rows if r[j] is not None]
        if vals and n > 1:
            lines.append(f"column {columns[j]}: min {min(vals)}, max {max(vals)}, sum {round(sum(vals), 4)}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# The ADK agents
# ---------------------------------------------------------------------------------------------
AUDITOR_INSTRUCTION = """You audit a SQL answer written by another model. You do not write SQL.
Dialect: {dialect}.

QUESTION
{question}

SQL
{sql}

RESULT SUMMARY (values are limited on purpose)
{result_summary}

BUSINESS DEFINITIONS THAT APPLY (the SQL must follow these exactly)
{glossary_text}

SCHEMA THE WRITER SAW
{schema}

Facts already proven by code, so never report them as problems: the SQL parses, it is read-only, and every table and
column in it exists in the schema above. Do not say a table or column is missing or invented.

Check each item and answer in at most 6 short bullet lines. Name the item, then say OK or the problem.
1. Definition: does the SQL use the business definition above for every defined term in the question?
2. Filter: does a status or date filter match what the question asks (for example paid versus all orders)?
3. Grain: does one result row mean what the question asks (per customer, per day, per segment)?
4. Double counting: could a join repeat rows so a SUM or COUNT is too big?
5. Result: do the numbers look possible for the question (empty, negative, far too large)?
6. Anything else that makes the answer wrong or misleading.
Be concrete. Do not complain about style. Do not invent columns."""

JUDGE_INSTRUCTION = """You decide whether a SQL answer can be shown to a business owner.
Here is an audit of the answer:

{audit}

Return verdict "approve" if the audit found no real problem. Return "revise" only if the audit found a concrete
problem that changes the numbers or their meaning. When in doubt about a style point, approve.
For "revise", list the problems in `issues` (short) and give one sentence in `suggestion` telling the SQL writer what to change."""


def build_reviewer_agent(model: Any):
    """The ADK workflow. `model` is a model name (string) or an ADK BaseLlm (tests pass a fake)."""
    from google.adk.agents import LlmAgent
    from google.adk.workflow import START, Workflow

    auditor = LlmAgent(
        name="auditor", model=model, instruction=AUDITOR_INSTRUCTION, output_key="audit",
        description="Checks the SQL against the question, definitions and result summary.",
    )
    judge = LlmAgent(
        name="judge", model=model, instruction=JUDGE_INSTRUCTION, output_schema=Verdict, output_key="verdict",
        description="Turns the audit into approve or revise.",
    )
    return Workflow(name="reviewer", edges=[(START, auditor, judge)],
                    description="Second opinion on a SQL answer before it is shown.")


def _parse_verdict(raw: Any) -> Verdict:
    if isinstance(raw, Verdict):
        return raw
    if isinstance(raw, str):
        raw = json.loads(raw)
    return Verdict.model_validate(raw)


class AdkReviewer:
    def __init__(self, model: Any = None, timeout_s: float | None = None, retries: int = 1, backoff_s: float = 4.0):
        self.model = model or config.REVIEWER_MODEL or config.GEMINI_MODEL
        self.timeout_s = timeout_s if timeout_s is not None else config.REVIEWER_TIMEOUT_S
        self.retries = retries          # extra tries when Gemini says "busy" (503) or "slow down" (429)
        self.backoff_s = backoff_s
        self._agent = None
        # ADK logs a full stack trace for every failed model call. We handle the failure ourselves.
        logging.getLogger("google_adk").setLevel(logging.CRITICAL)

    @property
    def agent(self):
        if self._agent is None:
            self._agent = build_reviewer_agent(self.model)
        return self._agent

    def review(self, inp: ReviewInput) -> ReviewOutput:
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                return _run_sync(self._review_async(inp), self.timeout_s)
            except (Exception, asyncio.CancelledError) as e:      # noqa: BLE001
                last = e if isinstance(e, Exception) else RuntimeError("reviewer call was cancelled")
                if attempt < self.retries and _is_transient(last):
                    time.sleep(self.backoff_s * (attempt + 1))
                    continue
                raise last
        raise last  # pragma: no cover

    async def _review_async(self, inp: ReviewInput) -> ReviewOutput:
        from google.adk.runners import Runner
        from google.adk.sessions import InMemorySessionService
        from google.genai import types

        from .masking import get_masker

        t = time.monotonic()
        svc = InMemorySessionService()
        runner = Runner(app_name=APP_NAME, agent=self.agent, session_service=svc)
        try:
            masker = get_masker()
        except Exception:
            masker = None
        glossary_text = "\n".join(f"- {k}: {v}" for k, v in inp.glossary.items()) or "(none apply)"
        state = {
            "question": inp.question, "sql": inp.sql, "dialect": inp.dialect, "schema": inp.schema_text,
            "glossary_text": glossary_text,
            "result_summary": summarize_result(inp.columns, inp.rows, inp.truncated, masker),
        }
        sid = uuid.uuid4().hex
        await svc.create_session(app_name=APP_NAME, user_id="owner", session_id=sid, state=state)
        msg = types.Content(role="user", parts=[types.Part(text="Review this answer.")])
        async for _ in runner.run_async(user_id="owner", session_id=sid, new_message=msg):
            pass
        final = await svc.get_session(app_name=APP_NAME, user_id="owner", session_id=sid)
        st = final.state if final else {}
        if "verdict" not in st:
            raise RuntimeError("reviewer returned no verdict")
        return ReviewOutput(verdict=_parse_verdict(st["verdict"]), ms=int((time.monotonic() - t) * 1000),
                            audit=str(st.get("audit", ""))[:1500])


def _is_transient(e: Exception) -> bool:
    text = f"{type(e).__name__} {e}"
    return any(k in text for k in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "TimeoutError"))


def _run_sync(coro, timeout_s: float):
    """Run a coroutine from sync code. The pipeline runs in a worker thread without an event loop, so
    asyncio.run is normally enough; if a loop is already running here, use a helper thread instead."""
    async def with_timeout():
        return await asyncio.wait_for(coro, timeout=timeout_s)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(with_timeout())
    box: dict[str, Any] = {}

    def target():
        try:
            box["v"] = asyncio.run(with_timeout())
        except BaseException as e:   # noqa: BLE001 - re-raised in the caller
            box["e"] = e
    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join()
    if "e" in box:
        raise box["e"]
    return box["v"]


_singleton: Reviewer | None = None


def get_reviewer() -> Reviewer | None:
    """The configured reviewer, or None when it is off. ADK is imported only when the reviewer is used,
    so an install without google-adk keeps working."""
    global _singleton
    if config.REVIEWER != "on":
        return None
    if _singleton is None:
        _singleton = AdkReviewer(retries=0)   # in the app a busy model should cost seconds, not a minute
    return _singleton

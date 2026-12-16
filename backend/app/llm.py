"""LLM providers. Both return the same structured `SQLAnswer`.

* GeminiProvider - google-genai SDK with Pydantic structured output.
* MockProvider   - deterministic, offline. Lets you develop, test and demo with no API key; it can
                   deliberately produce a wrong first answer so the correction round is visible.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from . import config
from .prompts import AGENT_SYSTEM_PROMPT, SYSTEM_PROMPT, agent_system_prompt, build_agent_prompt, build_user_prompt, system_prompt
from .schema import tokens
from .tools import TOOL_SPECS


class ChartSpec(BaseModel):
    type: Literal["bar", "line", "pie"] = Field(description="Chart type that suits the result")
    x: str = Field(description="Output column name for the x axis / category")
    y: str = Field(description="Output column name for the numeric value")


class Clarification(BaseModel):
    question: str = Field(description="One short clarifying question")
    options: list[str] = Field(description="2-3 possible interpretations")


class SQLAnswer(BaseModel):
    sql: str = Field(description="A single read-only SQLite SELECT statement (empty only if clarification is set)")
    explanation: str = Field(description="1-3 plain-English sentences describing exactly what this SQL does")
    tables_used: list[str] = Field(description="Table names the SQL reads")
    assumptions: list[str] = Field(description="Assumptions made (date ranges, status filters, glossary terms applied)")
    chart: ChartSpec | None = Field(description="Chart suggestion or null")
    clarification: Clarification | None = Field(description="Only when the question cannot be answered without more info")


@dataclass
class GenRequest:
    question: str
    schema_text: str
    today: str
    glossary: dict[str, str] = field(default_factory=dict)
    examples: list[tuple[str, str]] = field(default_factory=list)
    context: list[tuple[str, str]] = field(default_factory=list)
    feedback: tuple[str, str] | None = None   # (previous sql, error message) for the single correction round
    n: int = 1
    temperature: float = 0.0
    dialect: str = "sqlite"


@dataclass
class GenResponse:
    answers: list[SQLAnswer]
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)


@dataclass
class ToolTurn:
    """One completed tool call: what the agent asked and what it got back."""
    call: ToolCall
    result: str
    raw: Any = None          # provider-specific original model message (Gemini needs it replayed verbatim)


@dataclass
class AgentStep:
    """What the agent wants to do next. tool_call None (or `finish`) means it has enough context."""
    tool_call: ToolCall | None = None
    thought: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    raw: Any = None


class LLMProvider(Protocol):
    name: str
    def generate(self, req: GenRequest) -> GenResponse: ...
    def agent_step(self, req: GenRequest, turns: list[ToolTurn]) -> AgentStep: ...


def _strip_fences(sql: str) -> str:
    s = sql.strip()
    s = re.sub(r"^```(?:sql|sqlite)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    return s.strip()


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str | None = None, model: str | None = None):
        from google import genai  # imported lazily so the mock path has no SDK requirement
        self._genai = genai
        from google.genai import types
        self.client = genai.Client(api_key=api_key or config.GEMINI_API_KEY,
                                   http_options=types.HttpOptions(timeout=int(config.LLM_TIMEOUT_S * 1000)))
        self.model = model or config.GEMINI_MODEL

    def _call(self, contents, cfg):
        import time
        last: Exception | None = None
        for attempt in range(6):          # transient quota / overload errors: back off (1,2,4,8,16 s) and retry
            try:
                return self.client.models.generate_content(model=self.model, contents=contents, config=cfg)
            except Exception as e:
                last = e
                if not any(k in str(e) for k in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE")) or attempt == 5:
                    raise
                import sys
                print(f"  [gemini] busy or rate-limited, retrying in {2 ** attempt}s (attempt {attempt + 1}/6)", file=sys.stderr, flush=True)
                time.sleep(2 ** attempt)
        raise last  # type: ignore[misc]  # pragma: no cover

    def generate(self, req: GenRequest) -> GenResponse:
        from google.genai import types
        cfg = types.GenerateContentConfig(
            system_instruction=system_prompt(req.dialect),
            response_mime_type="application/json",
            response_schema=SQLAnswer,
            temperature=req.temperature,
            candidate_count=max(1, req.n),
        )
        resp = self._call(build_user_prompt(req), cfg)
        answers: list[SQLAnswer] = []
        for cand in resp.candidates or []:
            text = "".join(p.text or "" for p in (cand.content.parts if cand.content else []))
            try:
                a = SQLAnswer.model_validate_json(text)
                a.sql = _strip_fences(a.sql)
                answers.append(a)
            except Exception:
                continue
        if not answers:
            raise RuntimeError("The model returned no parseable structured answer.")
        usage = getattr(resp, "usage_metadata", None)
        return GenResponse(answers, getattr(usage, "prompt_token_count", 0) or 0, getattr(usage, "candidates_token_count", 0) or 0)


    def agent_step(self, req: GenRequest, turns: list[ToolTurn]) -> AgentStep:
        """One turn of the research loop, using Gemini function calling (automatic calling disabled: we run the tools)."""
        from google.genai import types
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters=t["parameters"] if t["parameters"].get("properties") else None)
                 for t in TOOL_SPECS]
        contents = [types.Content(role="user", parts=[types.Part(text=build_agent_prompt(req))])]
        for t in turns:
            contents.append(t.raw if t.raw is not None else types.Content(
                role="model", parts=[types.Part(function_call=types.FunctionCall(name=t.call.name, args=t.call.args))]))
            contents.append(types.Content(role="user", parts=[types.Part.from_function_response(name=t.call.name, response={"result": t.result})]))
        cfg = types.GenerateContentConfig(
            system_instruction=agent_system_prompt(req.dialect), temperature=0.0,
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        resp = self._call(contents, cfg)
        usage = getattr(resp, "usage_metadata", None)
        ti, to = getattr(usage, "prompt_token_count", 0) or 0, getattr(usage, "candidates_token_count", 0) or 0
        cand = (resp.candidates or [None])[0]
        parts = list(cand.content.parts) if cand and cand.content and cand.content.parts else []
        calls = [p.function_call for p in parts if getattr(p, "function_call", None)]
        text = " ".join((p.text or "").strip() for p in parts if getattr(p, "text", None))[:200]
        if not calls:
            return AgentStep(None, text, ti, to)
        fc = calls[0]
        # several parallel calls cannot be answered one by one; replay a single-call message instead of the raw one
        raw = cand.content if len(calls) == 1 else None
        return AgentStep(ToolCall(fc.name or "", dict(fc.args or {})), text, ti, to, raw)


# ---------------------------------------------------------------------------
# Mock provider
# ---------------------------------------------------------------------------
def _norm(q: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", q.lower()).strip()


class MockProvider:
    """Offline stand-in. Answers come from the gold set (so every demo question 'works') plus a few
    scripted behaviours that exercise the interesting product paths."""
    name = "mock"

    ACTIVE_VARIANTS = [
        ("SELECT COUNT(DISTINCT customer_id) AS active_customers FROM orders WHERE created_at >= date('2026-11-30','-90 days')",
         "Counts customers who placed at least one order in the last 90 days.", ["orders"], ["'Active' = ordered within 90 days of 2026-11-30"]),
        ("SELECT COUNT(*) AS active_customers FROM customers WHERE segment = 'subscriber'",
         "Counts customers on a coffee subscription.", ["customers"], ["'Active' = is a subscriber"]),
        ("SELECT COUNT(*) AS active_customers FROM customers WHERE signup_date >= date('2026-11-30','-30 days')",
         "Counts customers who signed up in the last 30 days.", ["customers"], ["'Active' = signed up within 30 days"]),
    ]

    def __init__(self, golden_path: Path | None = None):
        self.golden: dict[str, dict] = {}
        self.golden_pg: dict[str, dict] = {}        # Postgres coffee-shop gold set (eval/golden_coffee.jsonl)
        path = golden_path or (config.BASE_DIR / "eval" / "golden.jsonl")
        if Path(path).exists():
            for line in Path(path).read_text().splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.golden[_norm(row["question"])] = row
        pg_path = config.BASE_DIR / "eval" / "golden_coffee.jsonl"
        if golden_path is None and pg_path.exists():
            for line in pg_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.golden_pg[_norm(row["question"])] = row
                    if row.get("owner_words"):
                        self.golden_pg[_norm(row["owner_words"])] = row

    def _answer(self, sql: str, expl: str, tables: list[str], assumptions: list[str], chart=None) -> SQLAnswer:
        return SQLAnswer(sql=sql, explanation=expl, tables_used=tables, assumptions=assumptions, chart=chart, clarification=None)

    # ---- offline research policy -----------------------------------------------------------------
    # A fixed, deterministic policy (not a language model): it exercises the same tool loop the real model uses,
    # so the whole agentic path can be developed, demoed and tested with no key.
    def agent_step(self, req: GenRequest, turns: list[ToolTurn]) -> AgentStep:
        called = [t.call.name for t in turns]
        ti, to = 120 + sum(len(t.result) for t in turns) // 4, 25

        def go(name: str, thought: str, **args) -> AgentStep:
            return AgentStep(ToolCall(name, args), thought, ti, to)

        if "search_schema" not in called:
            return go("search_schema", "find the tables this question needs", query=req.question)
        if "lookup_term" not in called:
            return go("lookup_term", "check whether the shop defines any word in the question", term=req.question)
        if "sample_values" not in called:
            pick = self._pick_categorical(req.question, next(t.result for t in turns if t.call.name == "search_schema"))
            if pick:
                return go("sample_values", "see how the categories are spelled", table=pick[0], column=pick[1])
            called.append("sample_values")      # nothing categorical is mentioned: skip this tool
        if "find_similar_questions" not in called:
            return go("find_similar_questions", "see how similar questions were answered", question=req.question)
        return AgentStep(None, "", ti, to)

    @staticmethod
    def _pick_categorical(question: str, schema_result: str) -> tuple[str, str] | None:
        qt = set(tokens(question))
        table, cats = "", []
        for line in schema_result.splitlines():
            if line.startswith("TABLE "):
                table = line.split()[1]
            elif "(categorical)" in line and table:
                cats.append((table, line.split()[0]))
        for t, c in cats:
            if qt & set(tokens(c.replace("_", " "))):
                return t, c
        return None

    def generate(self, req: GenRequest) -> GenResponse:
        q = _norm(req.question)
        ti, to = 400 + len(req.schema_text) // 4, 60
        # 1) scripted: deliberately wrong first attempt -> correction round recovers
        if req.dialect == "sqlite" and q == "what is the average order value":
            if req.feedback is None:
                a = self._answer("SELECT AVG(total_amount) AS avg_order_value FROM orders",
                                 "Averages the order amount.", ["orders"], [])
            else:
                a = self._answer("SELECT ROUND(AVG(total), 2) AS avg_order_value FROM orders",
                                 "Averages the `total` of every order.", ["orders"], ["All order statuses included"])
            return GenResponse([a] * req.n, ti, to)
        # 2) scripted: ambiguous term -> candidates disagree when sampled
        if req.dialect == "sqlite" and "active customer" in q and q not in self.golden:
            variants = self.ACTIVE_VARIANTS
            if req.n == 1 and req.temperature == 0:
                v = variants[0]
                return GenResponse([self._answer(v[0], v[1], v[2], v[3])], ti, to)
            return GenResponse([self._answer(*variants[(i + 1) % 3]) for i in range(req.n)], ti, to)
        # 3) scripted follow-up using conversation context
        if req.dialect == "sqlite" and req.context and "subscribers and wholesale" in q and "segment" in req.context[-1][1].lower():
            sql = "SELECT segment, COUNT(*) AS customers FROM customers WHERE segment IN ('subscriber','wholesale') GROUP BY segment ORDER BY customers DESC"
            a = self._answer(sql, "Same breakdown as before, restricted to subscribers and wholesale accounts.", ["customers"],
                             ["Only the subscriber and wholesale segments"], ChartSpec(type="bar", x="segment", y="customers"))
            return GenResponse([a] * req.n, ti, to)
        # 4) anything in the gold set for this dialect
        row = (self.golden_pg if req.dialect == "postgres" else self.golden).get(q)
        if row:
            chart = ChartSpec(**row["chart"]) if row.get("chart") else None
            a = self._answer(row["sql"], row.get("explanation") or "Answers the question with the reference query (mock provider).",
                             row.get("tables", []), row.get("assumptions", []), chart)
            return GenResponse([a] * req.n, ti, to)
        # 5) unknown question
        a = SQLAnswer(sql="", explanation="", tables_used=[], assumptions=[], chart=None,
                      clarification=Clarification(
                          question="The offline mock provider only knows the demo questions. Set GEMINI_API_KEY to ask anything.",
                          options=["How many customers are in each segment?", "What is the average order value?",
                                   "Who are our active customers?"]))
        return GenResponse([a] * req.n, ti, to)


def get_provider() -> LLMProvider:
    choice = config.PROVIDER.lower()
    if choice == "gemini" or (choice == "auto" and config.GEMINI_API_KEY):
        return GeminiProvider()
    return MockProvider()
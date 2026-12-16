"""Phase 2 tests: the ADK reviewer and its place in the pipeline. No network: a fake ADK model stands in for Gemini."""
import json

import pytest

adk = pytest.importorskip("google.adk")

from google.adk.models import BaseLlm, LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402

from app import reviewer as rv  # noqa: E402
from app.llm import GenResponse, SQLAnswer  # noqa: E402
from app.pipeline import Pipeline, PipelineConfig  # noqa: E402


class FakeLlm(BaseLlm):
    """Answers like two agents would: free text for the auditor, JSON for the judge. Records every prompt."""
    model: str = "fake-reviewer"
    verdict: dict = {"verdict": "approve", "issues": [], "suggestion": ""}
    seen: list = []

    @classmethod
    def supported_models(cls):
        return [r"fake-.*"]

    async def generate_content_async(self, llm_request, stream=False):
        prompt = " ".join(p.text or "" for c in llm_request.contents for p in (c.parts or [])) + " " + \
                 str(getattr(llm_request.config, "system_instruction", ""))
        self.seen.append(prompt)
        if "decide whether a SQL answer" in prompt:
            text = json.dumps(self.verdict)
        else:
            text = "1. Definition: OK\n2. Filter: status filter missing for paid orders"
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))


def make_input(**kw):
    base = dict(question="What is our revenue?", sql="SELECT SUM(total) FROM orders", dialect="sqlite",
                schema_text="orders(id, total, status)", glossary={"revenue": "paid orders only"},
                columns=["revenue"], rows=[[100.5]])
    base.update(kw)
    return rv.ReviewInput(**base)


# ---- what the reviewer may see --------------------------------------------------------------
def test_summary_hides_free_text_columns_and_shows_small_categories():
    names = [[f"Customer {i}", "gold" if i % 2 else "basic", i * 10] for i in range(30)]
    text = rv.summarize_result(["name", "segment", "revenue"], names, False)
    assert "Customer 3" not in text and "hidden" in text      # 30 distinct names: hidden
    assert "gold" in text and "basic" in text                  # 2 segments: shown
    assert "sum" in text                                       # numbers are summarised


def test_summary_limits_rows():
    text = rv.summarize_result(["n"], [[i] for i in range(100)], True)
    assert text.count("\n") <= rv.MAX_PREVIEW_ROWS + 2 and "truncated" in text


# ---- the ADK workflow itself ----------------------------------------------------------------
def test_workflow_passes_the_audit_from_auditor_to_judge():
    llm = FakeLlm(verdict={"verdict": "revise", "issues": ["no paid filter"], "suggestion": "add status filter"}, seen=[])
    out = rv.AdkReviewer(model=llm, timeout_s=30).review(make_input())
    assert out.verdict.verdict == "revise" and out.verdict.issues == ["no paid filter"]
    assert len(llm.seen) == 2
    auditor_prompt, judge_prompt = llm.seen
    assert "SELECT SUM(total) FROM orders" in auditor_prompt and "paid orders only" in auditor_prompt
    assert "status filter missing for paid orders" in judge_prompt      # state flowed through output_key -> {audit}
    assert "status filter missing" in out.audit


def test_workflow_builds():
    agent = rv.build_reviewer_agent(FakeLlm(seen=[]))
    assert agent.name == "reviewer"


def test_timeout_raises_so_the_pipeline_can_fail_open():
    class Slow(FakeLlm):
        async def generate_content_async(self, llm_request, stream=False):
            import asyncio
            await asyncio.sleep(5)
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="x")]))
    with pytest.raises(Exception):
        rv.AdkReviewer(model=Slow(seen=[]), timeout_s=0.2).review(make_input())


# ---- the pipeline ---------------------------------------------------------------------------
class StubReviewer:
    def __init__(self, verdict=None, boom=False):
        self.verdict, self.boom, self.calls = verdict, boom, []

    def review(self, inp):
        self.calls.append(inp)
        if self.boom:
            raise RuntimeError("reviewer down")
        return rv.ReviewOutput(verdict=self.verdict or rv.Verdict(verdict="approve"), ms=5)


class Rewriter:
    """Wraps a provider: the first answer is as the mock gives it; with feedback it returns `fixed_sql`."""
    def __init__(self, inner, fixed_sql):
        self.inner, self.fixed_sql, self.name, self.feedbacks = inner, fixed_sql, inner.name, []

    def generate(self, req):
        if req.feedback:
            self.feedbacks.append(req.feedback)
            a = SQLAnswer(sql=self.fixed_sql, explanation="fixed", tables_used=["customers"], assumptions=[], chart=None, clarification=None)
            return GenResponse([a])
        return self.inner.generate(req)

    def agent_step(self, req, turns):
        return self.inner.agent_step(req, turns)


def run(pl, ctx, q, **cfg):
    events = list(pl.run(ctx, q, PipelineConfig(**cfg)))
    return [e for e in events if e["type"] == "stage"], events[-1]


def test_review_off_changes_nothing(ctx):
    from app.llm import MockProvider
    stages, res = run(Pipeline(MockProvider()), ctx, "How many customers are in each segment?")
    assert "review" not in [s["name"] for s in stages] and res["review"] is None


def test_approve_keeps_the_answer(ctx):
    from app.llm import MockProvider
    stub = StubReviewer()
    stages, res = run(Pipeline(MockProvider(), reviewer=stub), ctx, "How many customers are in each segment?", review=True)
    review = [s for s in stages if s["name"] == "review"][0]
    assert review["status"] == "ok" and res["status"] == "ok" and res["review"]["verdict"] == "approve"
    assert len(stub.calls) == 1 and stub.calls[0].rows      # the reviewer got the finished result


def test_revise_triggers_one_revision_and_the_guards_still_apply(ctx):
    from app.llm import MockProvider
    fixed = "SELECT COUNT(*) AS customers FROM customers"
    prov = Rewriter(MockProvider(), fixed)
    stub = StubReviewer(rv.Verdict(verdict="revise", issues=["wrong grain"], suggestion="count all customers"))
    stages, res = run(Pipeline(prov, reviewer=stub), ctx, "How many customers are in each segment?", review=True)
    assert len(prov.feedbacks) == 1 and "wrong grain" in prov.feedbacks[0][1]
    assert res["sql"] == fixed and res["status"] == "ok" and res["review"]["revised"] is True
    assert len(stub.calls) == 1                               # no second review: never a loop
    assert any("not reviewed again" in w for w in res["warnings"])


def test_revision_that_fails_the_guards_keeps_the_first_answer_with_a_warning(ctx):
    from app.llm import MockProvider
    prov = Rewriter(MockProvider(), "DELETE FROM customers")
    stub = StubReviewer(rv.Verdict(verdict="revise", issues=["wrong grain"], suggestion="x"))
    stages, res = run(Pipeline(prov, reviewer=stub), ctx, "How many customers are in each segment?", review=True)
    assert res["status"] == "ok" and "DELETE" not in res["sql"].upper()
    assert any("Reviewer doubts" in w for w in res["warnings"])
    assert [s for s in stages if s["name"] == "review"][0]["status"] == "warn"


def test_reviewer_failure_fails_open(ctx):
    from app.llm import MockProvider
    stages, res = run(Pipeline(MockProvider(), reviewer=StubReviewer(boom=True)), ctx,
                      "How many customers are in each segment?", review=True)
    assert res["status"] == "ok" and res["rows"]
    assert [s for s in stages if s["name"] == "review"][0]["status"] == "skipped"


def test_real_adk_reviewer_without_a_key_fails_open(ctx, monkeypatch):
    """The real AdkReviewer with no API key: the call errors, and the answer is still shown, unreviewed."""
    from app import config
    from app.llm import MockProvider
    for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    stages, res = run(Pipeline(MockProvider(), reviewer=rv.AdkReviewer(model="gemini-3.5-flash-lite", timeout_s=20)), ctx,
                      "How many customers are in each segment?", review=True)
    assert res["status"] == "ok" and res["rows"]
    assert [s for s in stages if s["name"] == "review"][0]["status"] == "skipped"


def test_app_imports_without_loading_adk():
    import subprocess, sys
    code = "import sys, app.main; print('google.adk' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=".")
    assert out.stdout.strip().endswith("False"), out.stdout + out.stderr


def test_a_busy_model_is_retried_then_succeeds():
    class Flaky(FakeLlm):
        calls: int = 0

        async def generate_content_async(self, llm_request, stream=False):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand.")
            async for r in super().generate_content_async(llm_request, stream):
                yield r
    Flaky.calls = 0
    out = rv.AdkReviewer(model=Flaky(seen=[]), timeout_s=30, retries=2, backoff_s=0.01).review(make_input())
    assert out.verdict.verdict == "approve" and Flaky.calls >= 2


def test_a_real_error_is_not_retried():
    class Broken(FakeLlm):
        calls: int = 0

        async def generate_content_async(self, llm_request, stream=False):
            Broken.calls += 1
            raise RuntimeError("400 INVALID_ARGUMENT bad request")
            yield  # pragma: no cover
    Broken.calls = 0
    with pytest.raises(Exception):
        rv.AdkReviewer(model=Broken(seen=[]), timeout_s=30, retries=2, backoff_s=0.01).review(make_input())
    assert Broken.calls == 1

import json

from app.pipeline import PipelineConfig


def run(pipeline, ctx, q, cfg=None):
    events = list(pipeline.run(ctx, q, cfg))
    return [e for e in events if e["type"] == "stage"], events[-1]


def test_happy_path_streams_stages_in_order(pipeline, ctx):
    stages, res = run(pipeline, ctx, "How many customers are in each segment?")
    assert [s["name"] for s in stages] == ["ground", "generate", "validate", "plan", "execute"]
    assert res["status"] == "ok" and res["rows"] and res["chart"]["type"] == "bar"
    assert res["columns"] == ["segment", "customers"]


def test_invented_column_is_corrected_in_one_round(pipeline, ctx):
    stages, res = run(pipeline, ctx, "What is the average order value?")
    names = [s["name"] for s in stages]
    assert "correct" in names and res["status"] == "ok" and res["rounds"] == 1
    assert res["correction"]["first_sql"].count("total_amount") == 1
    assert "total_amount" in res["correction"]["first_error"]
    assert res["rows"][0][0] > 0


def test_without_correction_the_error_is_surfaced_not_retried(pipeline, ctx):
    _, res = run(pipeline, ctx, "What is the average order value?", PipelineConfig(correct=False))
    assert res["status"] == "error" and res["failure_type"] == "unknown_column" and res["rounds"] == 0
    assert res["sql"]   # the user can still edit it


def test_validation_off_still_cannot_write(pipeline, ctx):
    # the mock's invented-column query reaches the engine; the engine says no such column - no crash, no write
    _, res = run(pipeline, ctx, "What is the average order value?", PipelineConfig(validate=False, correct=False))
    assert res["status"] == "error" and res["failure_type"] in ("unknown_name", "sql_error", "other")


def test_glossary_term_is_reported_in_ground_stage(pipeline, ctx):
    stages, res = run(pipeline, ctx, "What is our total revenue?")
    assert "glossary applied: revenue" in stages[0]["detail"]
    assert res["rows"][0][0] > 0


def test_ambiguity_triggers_low_confidence_with_alternatives(pipeline, ctx):
    _, res = run(pipeline, ctx, "Who are our active customers?", PipelineConfig(confidence_n=3))
    assert res["status"] == "low_confidence"
    assert res["confidence"]["nonconformity"] > res["confidence"]["threshold"]
    assert len(res["alternatives"]) >= 2


def test_unambiguous_question_passes_confidence_check(pipeline, ctx):
    _, res = run(pipeline, ctx, "How many customers are there?", PipelineConfig(confidence_n=3))
    assert res["status"] == "ok" and res["confidence"]["agreement"] == 1.0


def test_unknown_question_asks_for_clarification(pipeline, ctx):
    _, res = run(pipeline, ctx, "Predict next quarter's churn by zodiac sign")
    assert res["status"] == "clarify" and res["clarification"]["options"]


def test_follow_up_uses_conversation_context(pipeline, ctx):
    run(pipeline, ctx, "How many customers are in each segment?")
    _, res = run(pipeline, ctx, "now just subscribers and wholesale")
    assert res["status"] == "ok" and {r[0] for r in res["rows"]} == {"subscriber", "wholesale"}


def test_history_is_logged_with_failure_types(pipeline, ctx, store):
    run(pipeline, ctx, "What is the average order value?", PipelineConfig(correct=False))
    run(pipeline, ctx, "How many customers are there?")
    st = store.stats(ctx.session_id)
    assert st["n"] == 2 and st["failure_types"].get("unknown_column") == 1


def test_run_sql_edited_path_uses_same_guards(pipeline, ctx):
    ev = list(pipeline.run_sql(ctx, "q", "SELECT COUNT(*) AS n FROM customers"))[-1]
    assert ev["status"] == "ok" and ev["rows"][0][0] == 260
    ev = list(pipeline.run_sql(ctx, "q", "DELETE FROM customers"))[-1]
    assert ev["status"] == "error" and ev["failure_type"] == "not_select"


def test_hidden_column_never_reaches_prompt_or_results(pipeline, ctx):
    ctx.schema.apply_hidden(set(), {("products", "stock")})
    from app.schema import render
    text = render(ctx.schema)
    assert "stock INTEGER" not in text                                   # not offered as a usable column
    assert "PRIVATE (exists, but never available to you): stock" in text  # only its NAME is shown, flagged private (never values)
    ev = list(pipeline.run_sql(ctx, "q", "SELECT stock FROM products"))[-1]
    assert ev["status"] == "error"


def test_verified_examples_are_retrieved_by_similarity(store, ctx):
    store.add_verified(ctx.session_id, "How many customers are in each segment?", "SELECT 1", ctx.schema.fingerprint())
    got = store.search_verified(ctx.session_id, "customers per segment count", ctx.schema.fingerprint())
    assert got and got[0][1] == "SELECT 1"
    assert not store.search_verified(ctx.session_id, "unrelated payments chargebacks", ctx.schema.fingerprint())


def test_conformal_threshold_math_and_coverage():
    import random
    from app.conformal import conformal_threshold
    rng = random.Random(1)
    # synthetic exchangeable scores: check the >= 1-alpha recall guarantee empirically over many trials
    alpha, hits, trials = 0.1, 0, 2000
    for _ in range(trials):
        cal = [rng.random() for _ in range(50)]
        tau = conformal_threshold(cal, alpha)
        hits += rng.random() <= tau
    assert hits / trials >= 1 - alpha - 0.03
    assert conformal_threshold([0.0, 0.0, 0.33], 0.5) == 0.0
    assert conformal_threshold([0.1] * 3, 0.01) == 1.0       # too few points for this alpha
    assert conformal_threshold([], 0.1) == 1.0

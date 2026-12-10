from eval.rescore import lenient_equal

GOLD = [("a", 1), ("b", 2)]


def test_extra_columns_allowed():
    assert lenient_equal([("a", 1, "x"), ("b", 2, "y")], GOLD)


def test_row_order_ignored():
    assert lenient_equal([("b", 2), ("a", 1)], GOLD)


def test_wrong_values_rejected():
    assert not lenient_equal([("a", 1, 9), ("c", 2, 9)], GOLD)


def test_wrong_row_count_rejected():
    assert not lenient_equal([("a", 1)], GOLD)


def test_too_few_columns_rejected():
    assert not lenient_equal([("a",), ("b",)], GOLD)


def test_partial_rerun_merge(tmp_path, monkeypatch):
    import json
    import subprocess
    import sys

    def mk(name, qs):
        (tmp_path / name).write_text(json.dumps({"model": "m", "results": {"F": {"label": "x", "questions": qs}}}))
        return str(tmp_path / name)

    q = lambda i, ok, ft=None, sql="SELECT 1": {"id": i, "difficulty": "easy", "correct": ok, "status": "error" if ft else "ok", "failure_type": ft, "sql": sql}  # noqa: E731
    a = mk("a.json", [q("q01", True), q("q02", False, "llm_error", "")])
    b = mk("b.json", [q("q02", True), q("q01", False, "llm_error", "")])
    out = subprocess.run([sys.executable, "-m", "eval.rescore", "--file", a, "--file", b], capture_output=True, text=True, cwd=".")
    assert out.returncode == 0, out.stderr
    assert "| F |" in out.stdout and "| 0 | 2 |" in out.stdout  # no llm errors left after merge, n=2

from eval.run_eval import rows_equal


def test_unordered_any_order():
    assert rows_equal([("a", 1), ("b", 2)], [("b", 2), ("a", 1)], ordered=False)


def test_ordered_exact():
    assert rows_equal([("a", 2), ("b", 1)], [("a", 2), ("b", 1)], ordered=True)


def test_ordered_wrong_sort_is_wrong():
    assert not rows_equal([("a", 2), ("b", 1)], [("b", 1), ("a", 2)], ordered=True)


def test_ordered_tie_swap_is_ok():
    gold = [("x", 5), ("a", 4), ("b", 4), ("c", 3)]
    got = [("x", 5), ("b", 4), ("a", 4), ("c", 3)]
    assert rows_equal(got, gold, ordered=True)


def test_ordered_different_rows_still_wrong():
    assert not rows_equal([("x", 5), ("a", 4)], [("x", 5), ("z", 4)], ordered=True)


def test_ordered_no_numeric_is_strict():
    assert not rows_equal([("b",), ("a",)], [("a",), ("b",)], ordered=True)

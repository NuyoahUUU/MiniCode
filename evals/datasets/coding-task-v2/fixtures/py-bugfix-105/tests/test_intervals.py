from src.intervals import merge_intervals


def test_merge_intervals_merges_touching_ranges():
    assert merge_intervals([(1, 3), (3, 5)]) == [(1, 5)]


def test_merge_intervals_keeps_disjoint_ranges():
    assert merge_intervals([(1, 2), (5, 6)]) == [(1, 2), (5, 6)]


def test_merge_intervals_extends_contained_range():
    assert merge_intervals([(1, 10), (3, 4)]) == [(1, 10)]

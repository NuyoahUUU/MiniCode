from src.dedupe import unique_ordered


def test_unique_ordered_keeps_first_seen_order():
    assert unique_ordered([3, 1, 2, 1]) == [3, 1, 2]


def test_unique_ordered_preserves_single_items():
    assert unique_ordered([7]) == [7]


def test_unique_ordered_handles_empty_input():
    assert unique_ordered([]) == []

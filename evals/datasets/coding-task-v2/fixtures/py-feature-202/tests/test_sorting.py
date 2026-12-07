from src.sorting import DEFAULT_PRIORITY, sort_by_priority


def test_sort_by_priority_orders_descending():
    items = [{"id": "a", "priority": 1}, {"id": "b", "priority": 9}]
    assert [item["id"] for item in sort_by_priority(items)] == ["b", "a"]


def test_sort_by_priority_is_stable_for_equal_priorities():
    items = [
        {"id": "first", "priority": 4},
        {"id": "second", "priority": 4},
        {"id": "third", "priority": 4},
    ]
    assert [item["id"] for item in sort_by_priority(items)] == [
        "first",
        "second",
        "third",
    ]


def test_sort_by_priority_defaults_missing_priority():
    items = [{"id": "explicit", "priority": 9}, {"id": "implicit"}]
    assert [item["id"] for item in sort_by_priority(items)] == [
        "explicit",
        "implicit",
    ]
    assert DEFAULT_PRIORITY == 5

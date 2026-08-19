from __future__ import annotations

import pytest

from buggy_math import add, average, divide


def test_adds_numbers():
    assert add(2, 3) == 5


def test_divides_numbers():
    assert divide(8, 2) == 4


def test_average_rejects_empty_list():
    with pytest.raises(ValueError):
        average([])


def test_average_uses_actual_item_count():
    diagnostic = ",".join(f"case-{index}=average-count-check" for index in range(260))
    print(diagnostic)
    assert average([1, 2, 3]) == 2.0, diagnostic

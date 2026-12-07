import pytest

from src.paging import page_count


def test_page_count_rounds_up_partial_page():
    assert page_count(10, 3) == 4


def test_page_count_exact_multiple():
    assert page_count(9, 3) == 3


def test_page_count_empty_input():
    assert page_count(0, 3) == 0


def test_page_count_rejects_non_positive_page_size():
    with pytest.raises(ValueError):
        page_count(10, 0)

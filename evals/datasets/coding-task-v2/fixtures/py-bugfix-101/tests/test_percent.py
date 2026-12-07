import pytest

from src.percent import share


def test_share_returns_two_decimal_percentage():
    assert share(1, 4) == 25.0


def test_share_handles_thirds():
    assert share(1, 3) == 33.33


def test_share_rejects_zero_whole():
    with pytest.raises(ValueError):
        share(1, 0)

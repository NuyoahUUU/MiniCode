from __future__ import annotations

from pricing import discount_price


def test_discount_price_applies_rate():
    assert discount_price(100.0, 0.2) == 80.0

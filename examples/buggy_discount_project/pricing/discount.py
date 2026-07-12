from __future__ import annotations


def discount_price(price: float, discount_rate: float) -> float:
    """Return a price after applying a fractional discount rate."""
    return price * (1 + discount_rate)

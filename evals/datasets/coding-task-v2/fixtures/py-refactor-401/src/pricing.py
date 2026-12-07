"""Invoice pricing helpers.

Both call sites below need the same "round half away from zero" behaviour that
the finance team documents for currency amounts.
"""

import math


def unit_price(quantity, unit_cents):
    """Return the invoice line total in cents."""
    raw = quantity * unit_cents
    return math.floor(raw + 0.5)


def discount_amount(amount_cents, rate):
    """Return the discount in cents for ``rate`` applied to ``amount_cents``."""
    raw = amount_cents * rate
    return int(raw)

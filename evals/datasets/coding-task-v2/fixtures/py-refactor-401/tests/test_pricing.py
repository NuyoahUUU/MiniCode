from src.pricing import discount_amount, unit_price


def test_unit_price_rounds_half_up():
    assert unit_price(2, 125) == 250


def test_unit_price_rounds_half_away_from_zero():
    assert unit_price(1, 105) == 105


def test_discount_amount_rounds_half_up():
    assert discount_amount(999, 0.5) == 500


def test_discount_amount_handles_zero_rate():
    assert discount_amount(999, 0.0) == 0

from testsupport.tolerance import approx_equal


def test_approx_equal_matches_close_small_values():
    assert approx_equal(1.0000001, 1.0) is True


def test_approx_equal_matches_close_large_values():
    assert approx_equal(1_000_000_000.5, 1_000_000_000.0) is True


def test_approx_equal_rejects_clearly_different_values():
    assert approx_equal(1.5, 1.0) is False

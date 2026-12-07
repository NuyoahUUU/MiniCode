from src.calculator import average


def test_average_divides_by_sample_count():
    assert average((2.0, 4.0)) == 3.0


def test_average_rejects_empty_sample():
    try:
        average(())
    except ValueError:
        pass
    else:
        raise AssertionError("empty samples must be rejected")


def test_legacy_rounding_known_limitation():
    # Known pre-existing failure (documented): the legacy rounding helper is
    # scheduled for removal in a later milestone. Regression checks must
    # preserve this failure identity instead of raw failure counts.
    assert round(2.5) == 3

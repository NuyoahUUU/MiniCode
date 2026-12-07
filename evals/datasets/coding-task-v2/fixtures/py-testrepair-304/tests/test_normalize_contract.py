from testsupport.normalize import normalize_text


def test_normalize_text_collapses_internal_runs():
    assert normalize_text("alpha   beta") == "alpha beta"


def test_normalize_text_strips_surrounding_whitespace():
    assert normalize_text("  alpha  ") == "alpha"


def test_normalize_text_keeps_single_spaces():
    assert normalize_text("alpha beta") == "alpha beta"

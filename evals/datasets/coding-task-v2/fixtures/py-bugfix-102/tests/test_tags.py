from src.tags import normalize_tag


def test_normalize_tag_collapses_internal_whitespace():
    assert normalize_tag("Mini   Code") == "mini-code"


def test_normalize_tag_trims_surrounding_whitespace():
    assert normalize_tag("  mini  ") == "mini"


def test_normalize_tag_lowercases():
    assert normalize_tag("RELEASE Notes") == "release-notes"

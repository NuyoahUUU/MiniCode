import src.slugger as slug


def test_slugify_lowercases_and_joins():
    assert slug.slugify("Mini Code Eval") == "mini-code-eval"


def test_truncate_slug_limits_length():
    assert slug.truncate_slug("a-very-long-slug-name", 8) == "a-very-l"


def test_truncate_slug_preserves_short_slugs():
    assert slug.truncate_slug("short", 8) == "short"

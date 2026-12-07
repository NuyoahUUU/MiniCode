from src.loader import describe_case


def test_describe_case_normalizes_name():
    assert describe_case("  Alpha  ") == "case:alpha"

from testsupport.paths import case_path


def test_case_path_keeps_relative_parts():
    assert case_path("data", "raw", "a.json") == "data/raw/a.json"


def test_case_path_normalizes_absolute_parts():
    assert case_path("data", "/raw", "/a.json") == "data/raw/a.json"


def test_case_path_preserves_nested_segments():
    assert case_path("data", "raw/nested", "b.json") == "data/raw/nested/b.json"

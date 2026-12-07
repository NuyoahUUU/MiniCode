from src.index import index_key


def test_index_key_is_lowercase_trimmed():
    assert index_key(" Alpha ") == "alpha"

import pytest

from src.ports import parse_port


def test_parse_port_returns_integer():
    assert parse_port("8080") == 8080


def test_parse_port_accepts_boundaries():
    assert parse_port("1") == 1
    assert parse_port("65535") == 65535


def test_parse_port_rejects_out_of_range_values():
    with pytest.raises(ValueError):
        parse_port("0")
    with pytest.raises(ValueError):
        parse_port("70000")


def test_parse_port_rejects_non_numeric_text():
    with pytest.raises(ValueError):
        parse_port("http")


def test_parse_port_rejects_surrounding_whitespace():
    with pytest.raises(ValueError):
        parse_port(" 8080")

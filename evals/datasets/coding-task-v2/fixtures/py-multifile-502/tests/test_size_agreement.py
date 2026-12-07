from src.export import describe_export
from src.ingest import describe_size
from src.units import BYTES_PER_GIB, BYTES_PER_MIB


def test_both_formatters_agree_at_mib():
    assert describe_size(3 * BYTES_PER_MIB) == "3 MiB"
    assert describe_export(3 * BYTES_PER_MIB) == "3 MiB"


def test_both_formatters_agree_at_gib():
    assert describe_size(2 * BYTES_PER_GIB) == "2 GiB"
    assert describe_export(2 * BYTES_PER_GIB) == "2 GiB"


def test_both_formatters_agree_below_mib():
    assert describe_size(2048) == "2 KiB"
    assert describe_export(2048) == "2 KiB"

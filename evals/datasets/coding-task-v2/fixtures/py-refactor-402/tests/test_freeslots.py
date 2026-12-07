from src.freeslots import minutes_for, parse_free_line


def test_parse_free_line_reads_component_pairs():
    assert parse_free_line("Free: 09:30-11:15") == ((9, 30), (11, 15))


def test_parse_free_line_rejects_unrelated_text():
    assert parse_free_line("Busy: 09:30-11:15") is None


def test_minutes_for_computes_slot_length():
    assert minutes_for(((9, 30), (11, 15))) == 105


def test_minutes_for_handles_same_hour():
    assert minutes_for(((9, 0), (9, 45))) == 45

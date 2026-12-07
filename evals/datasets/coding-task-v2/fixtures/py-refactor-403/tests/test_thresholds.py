from src.thresholds import classify, exceeds_warning


def test_classify_reports_critical_at_boundary():
    assert classify(90, warn=70, crit=90) == "critical"


def test_classify_reports_warning_at_boundary():
    assert classify(70, warn=70, crit=90) == "warning"


def test_classify_reports_ok_below_warning():
    assert classify(69, warn=70, crit=90) == "ok"


def test_exceeds_warning_agrees_with_classify():
    for value in (0, 69, 70, 89, 90, 100):
        assert exceeds_warning(value, warn=70, crit=90) == (
            classify(value, warn=70, crit=90) != "ok"
        )

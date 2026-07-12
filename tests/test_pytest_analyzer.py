from __future__ import annotations

from minicode.repair.pytest_analyzer import PytestFailureAnalyzer


PYTEST_FAILURE_OUTPUT = """
...F                                                                     [100%]
=================================== FAILURES ===================================
_____________________ test_average_uses_actual_item_count ______________________

    def test_average_uses_actual_item_count():
        diagnostic = ",".join(f"case-{index}=average-count-check" for index in range(260))
        print(diagnostic)
>       assert average([1, 2, 3]) == 2.0, diagnostic
E       AssertionError: case-0=average-count-check,case-1=average-count-check
E       assert 1.5 == 2.0
E        +  where 1.5 = average([1, 2, 3])

tests/test_calculator.py:24: AssertionError
=========================== short test summary info ============================
FAILED tests/test_calculator.py::test_average_uses_actual_item_count - Assert...
""".strip()


def test_pytest_failure_analyzer_extracts_demo_failure_report():
    reports = PytestFailureAnalyzer().analyze(PYTEST_FAILURE_OUTPUT)

    assert len(reports) == 1
    report = reports[0]
    assert report.test_name == "test_average_uses_actual_item_count"
    assert report.file_path == "tests/test_calculator.py"
    assert report.line_number == 24
    assert report.error_type == "AssertionError"
    assert report.assertion_summary == "assert 1.5 == 2.0"


def test_pytest_failure_analyzer_returns_empty_list_when_no_failures():
    output = "....                                                                     [100%]\n4 passed in 0.01s"

    assert PytestFailureAnalyzer().analyze(output) == []


def test_pytest_failure_analyzer_normalizes_absolute_test_path():
    output = PYTEST_FAILURE_OUTPUT.replace(
        "tests/test_calculator.py:24: AssertionError",
        "/tmp/original-project/tests/test_calculator.py:24: AssertionError",
    )

    reports = PytestFailureAnalyzer().analyze(output)

    assert reports[0].file_path == "tests/test_calculator.py"

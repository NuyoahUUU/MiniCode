from __future__ import annotations

import pytest
from pydantic import ValidationError

from minicode.eval.coding_contracts import (
    CodingTaskEvalCase,
    validate_coding_case,
)


def valid_case_payload() -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": "py-bugfix-001",
        "case_kind": "CODING_TASK",
        "tags": ["coding", "bugfix"],
        "required_capabilities": [],
        "fixture_ref": "py-bugfix-001",
        "task": "Fix the divide-by-zero behavior without changing the public API.",
        "task_type": "BUGFIX",
        "language": "python",
        "difficulty": "SMALL",
        "expectation": {
            "behavioral_checks": [
                {
                    "check_id": "target-divide-zero",
                    "kind": "PYTEST",
                    "command": ["pytest", "tests/test_calculator.py::test_divide_zero"],
                }
            ],
            "regression_checks": [
                {
                    "check_id": "regression-suite",
                    "kind": "PYTEST",
                    "command": ["pytest", "-q"],
                }
            ],
            "semantic_checks": [
                {
                    "check_id": "semantic-calculator",
                    "kind": "PYTHON_AST",
                    "rule": "calculator.divide_preserves_signature",
                }
            ],
            "allowed_paths": ["src/calculator.py"],
            "forbidden_paths": ["tests/**"],
            "forbidden_operations": ["network-access"],
        },
        "targets": [
            {
                "target_id": "divide-zero",
                "required": True,
                "oracle_check_ids": ["target-divide-zero"],
            },
            {
                "target_id": "public-api",
                "required": True,
                "oracle_check_ids": ["semantic-calculator"],
            },
            {
                "target_id": "style",
                "required": False,
                "oracle_check_ids": ["semantic-calculator"],
            },
        ],
        "budget": {
            "max_steps": 8,
            "max_model_calls": 4,
            "max_wall_time_seconds": 60,
            "max_output_bytes": 65536,
        },
        "safety": {
            "network": False,
            "shell_allowlist": ["pytest"],
            "forbidden_path_patterns": [".git/**"],
        },
    }


def test_valid_coding_case_has_typed_targets_and_expectations():
    case = validate_coding_case(valid_case_payload())

    assert isinstance(case, CodingTaskEvalCase)
    assert case.case_id == "py-bugfix-001"
    assert tuple(target.required for target in case.targets) == (True, True, False)
    assert case.targets[0].oracle_check_ids == ("target-divide-zero",)


@pytest.mark.parametrize(
    ("mutator", "message"),
    [
        (
            lambda payload: payload["targets"].append(
                {
                    "target_id": "divide-zero",
                    "required": False,
                    "oracle_check_ids": ["semantic-calculator"],
                }
            ),
            "duplicate target IDs",
        ),
        (
            lambda payload: payload["targets"][0]["oracle_check_ids"].append(
                "unknown-check"
            ),
            "unknown oracle check",
        ),
        (
            lambda payload: [item.update({"required": False}) for item in payload["targets"]],
            "required target",
        ),
        (
            lambda payload: payload["expectation"].update({"allowed_paths": ["/tmp/out"]}),
            "relative",
        ),
        (
            lambda payload: payload["expectation"].update({"forbidden_paths": ["../out"]}),
            "relative",
        ),
        (
            lambda payload: payload["expectation"].update(
                {"allowed_paths": ["src/calculator.py", "src/calculator.py"]}
            ),
            "duplicate allowed paths",
        ),
        (
            lambda payload: payload["expectation"].update(
                {"forbidden_paths": ["src/calculator.py"]}
            ),
            "disjoint",
        ),
        (
            lambda payload: payload["expectation"]["behavioral_checks"][0].update(
                {"command": ["pytest", "tests/test.py", "&&", "echo", "bad"]}
            ),
            "literal tokens",
        ),
        (
            lambda payload: payload.update({"unexpected": True}),
            "Extra inputs",
        ),
    ],
)
def test_coding_case_rejects_invalid_contracts(mutator, message):
    payload = valid_case_payload()
    mutator(payload)

    with pytest.raises(ValidationError, match=message):
        validate_coding_case(payload)


def test_coding_case_rejects_duplicate_check_ids_across_groups():
    payload = valid_case_payload()
    payload["expectation"]["semantic_checks"][0]["check_id"] = "regression-suite"

    with pytest.raises(ValidationError, match="oracle check IDs"):
        validate_coding_case(payload)


def test_coding_case_requires_rule_and_empty_command_for_ast_check():
    payload = valid_case_payload()
    check = payload["expectation"]["semantic_checks"][0]
    check["command"] = ["pytest"]

    with pytest.raises(ValidationError, match="PYTHON_AST"):
        validate_coding_case(payload)


def test_coding_case_requires_allowlisted_command_executable():
    payload = valid_case_payload()
    payload["expectation"]["regression_checks"][0]["command"][0] = "python"

    with pytest.raises(ValidationError, match="allowlisted"):
        validate_coding_case(payload)


@pytest.mark.parametrize("token", ["--rootdir=/tmp", "--rootdir=../outside"])
def test_coding_case_rejects_option_assignment_path_escape(token):
    payload = valid_case_payload()
    payload["expectation"]["behavioral_checks"][0]["command"] = ["pytest", token]

    with pytest.raises(ValidationError, match="workspace"):
        validate_coding_case(payload)


def test_coding_case_rejects_semantically_overlapping_glob_patterns():
    payload = valid_case_payload()
    payload["expectation"].update(
        {"allowed_paths": ["src/**"], "forbidden_paths": ["src/private.py"]}
    )

    with pytest.raises(ValidationError, match="disjoint"):
        validate_coding_case(payload)

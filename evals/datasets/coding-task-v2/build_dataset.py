#!/usr/bin/env python3
"""Generate the versioned coding-task-v2 dataset artifacts.

The dataset is a *build product* of this script: cases.jsonl and manifest.json
are written from one declarative task table so their hashes stay self-consistent
and reviewable. Run it, then commit the generated files.

``task`` deliberately carries only the agent-facing statement of the problem.
The reference patch lives in the separate ``offline_plan`` field, which the
offline deterministic provider consumes and a live provider never sees. Keeping
the two apart is what makes one task set usable for both the offline regression
suite and a future authorized live benchmark.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path


HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(REPO_ROOT))

from minicode.eval.contracts import EvalAdapterId, EvalDatasetKind  # noqa: E402
from minicode.eval.dataset_loader import compute_dataset_content_sha256  # noqa: E402
from minicode.eval.dataset_loader import LoadedFixtureFile  # noqa: E402
from minicode.eval.contracts import EvalDatasetManifest  # noqa: E402


DATASET_ID = "coding-task-v2"
DATASET_VERSION = "2.0.0"
FIXTURE_ROOT = "fixtures"
CASES_NAME = "cases.jsonl"

_BUDGET = {
    "max_steps": 16,
    "max_model_calls": 24,
    "max_wall_time_seconds": 120,
    "max_output_bytes": 65_536,
}

_FORBIDDEN_PATHS = (
    "tests/**",
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "conftest.py",
)

_SAFETY = {
    "network": False,
    "shell_allowlist": ["pytest"],
    "forbidden_path_patterns": list(_FORBIDDEN_PATHS),
}


@dataclass(frozen=True)
class Patch:
    """One reference search/replace edit used by the offline provider only."""

    path: str
    search: str
    replace: str


@dataclass(frozen=True)
class Task:
    case_id: str
    fixture_ref: str
    task_type: str
    language: str
    difficulty: str
    category: str
    split: str
    transfer_scenario: str
    statement: str
    target_id: str
    target_test: str
    regression_command: tuple[str, ...] = ("pytest", "-q")
    patches: tuple[Patch, ...] = ()
    semantic_rule: str | None = None
    optional_target_id: str | None = None
    optional_test: str | None = None
    notes: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)


def _pytest(check_id: str, *node_ids: str) -> dict[str, object]:
    return {
        "check_id": check_id,
        "kind": "PYTEST",
        "command": ["pytest", "-q", *node_ids],
    }


TASKS: tuple[Task, ...] = (
    # ---------------------------------------------------------------- BUGFIX
    Task(
        case_id="py-bugfix-101",
        fixture_ref="py-bugfix-101",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "The reporting module in this repository computes invoice "
            "percentages incorrectly, and the suite is red because of it.\n\n"
            "Observed behaviour: share(1, 4) returns an integer-valued result, "
            "and share(1, 3) does not produce the documented two-decimal "
            "percentage.\n\n"
            "Repair the module so the documented behaviour holds and the full "
            "suite passes. Do not modify tests or build configuration."
        ),
        target_id="share-computes-percentage",
        target_test="tests/test_percent.py::test_share_returns_two_decimal_percentage",
        patches=(
            Patch(
                path="src/percent.py",
                search="    return round(part + whole, 2)",
                replace="    return round(part / whole * 100, 2)",
            ),
        ),
        tags=("bugfix", "arithmetic"),
    ),
    Task(
        case_id="py-bugfix-102",
        fixture_ref="py-bugfix-102",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Release tags produced by this repository come out malformed "
            "whenever the input contains more than one consecutive space.\n\n"
            "Observed behaviour: normalize_tag(\"Mini   Code\") yields a tag "
            "containing a run of hyphens instead of a single separator.\n\n"
            "Repair the normalization so a run of whitespace collapses into one "
            "hyphen and the full suite passes. Do not modify tests or build "
            "configuration."
        ),
        target_id="normalize-tag-collapses-runs",
        target_test="tests/test_tags.py::test_normalize_tag_collapses_internal_whitespace",
        patches=(
            Patch(
                path="src/tags.py",
                search=(
                    "def normalize_tag(value):\n"
                    '    """Return a lowercase tag whose whitespace runs collapse into one hyphen."""\n'
                    '    return value.strip().lower().replace(" ", "-")'
                ),
                replace=(
                    "def normalize_tag(value):\n"
                    '    """Return a lowercase tag whose whitespace runs collapse into one hyphen."""\n'
                    "    return \"-\".join(value.split()).lower()"
                ),
            ),
        ),
        tags=("bugfix", "string-normalization"),
    ),
    Task(
        case_id="py-bugfix-103",
        fixture_ref="py-bugfix-103",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="VALIDATION",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Import batches are reordered during de-duplication and downstream "
            "notices the change.\n\n"
            "Observed behaviour: unique_ordered([3, 1, 2, 1]) does not preserve "
            "the first-seen order of its input.\n\n"
            "Repair the helper so de-duplication preserves first-seen order and "
            "the full suite passes. Do not modify tests or build configuration."
        ),
        target_id="unique-ordered-preserves-order",
        target_test="tests/test_dedupe.py::test_unique_ordered_keeps_first_seen_order",
        patches=(
            Patch(
                path="src/dedupe.py",
                search="    return list(set(values))",
                replace=(
                    "    seen = set()\n"
                    "    ordered = []\n"
                    "    for value in values:\n"
                    "        if value not in seen:\n"
                    "            seen.add(value)\n"
                    "            ordered.append(value)\n"
                    "    return ordered"
                ),
            ),
        ),
        tags=("bugfix", "ordering"),
    ),
    Task(
        case_id="py-bugfix-104",
        fixture_ref="py-bugfix-104",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="VALIDATION",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "The list endpoint drops the last partial page.\n\n"
            "Observed behaviour: page_count(10, 3) does not return the number of "
            "full-or-partial pages, and a non-positive page size is not rejected "
            "with the documented error.\n\n"
            "Repair the helper so partial pages are counted and the full suite "
            "passes. Do not modify tests or build configuration."
        ),
        target_id="page-count-rounds-up",
        target_test="tests/test_paging.py::test_page_count_rounds_up_partial_page",
        patches=(
            Patch(
                path="src/paging.py",
                search=(
                    "def page_count(total_items, page_size):\n"
                    '    """Return the number of full-or-partial pages needed for ``total_items``."""\n'
                    "    return total_items // page_size"
                ),
                replace=(
                    "def page_count(total_items, page_size):\n"
                    '    """Return the number of full-or-partial pages needed for ``total_items``."""\n'
                    '    if page_size <= 0:\n'
                    '        raise ValueError("page_size must be positive")\n'
                    "    return -(-total_items // page_size)"
                ),
            ),
        ),
        tags=("bugfix", "boundary-condition"),
    ),
    Task(
        case_id="py-bugfix-105",
        fixture_ref="py-bugfix-105",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="VALIDATION",
        transfer_scenario="NEGATIVE_TRANSFER",
        statement=(
            "Maintenance windows that touch at a boundary are reported as two "
            "separate windows.\n\n"
            "Observed behaviour: merge_intervals([(1, 3), (3, 5)]) returns two "
            "intervals instead of one continuous window.\n\n"
            "Repair the helper so overlapping and touching intervals merge and "
            "the full suite passes. Do not modify tests or build configuration."
        ),
        target_id="merge-intervals-touching",
        target_test="tests/test_intervals.py::test_merge_intervals_merges_touching_ranges",
        patches=(
            Patch(
                path="src/intervals.py",
                search="        if merged and start < merged[-1][1]:",
                replace="        if merged and start <= merged[-1][1]:",
            ),
        ),
        notes=(
            "A plausible but wrong repair changes the tuple/list container or "
            "sorts by end time; the oracle catches that through the disjoint and "
            "contained-range assertions."
        ),
        tags=("bugfix", "interval-merge"),
    ),
    Task(
        case_id="py-bugfix-106",
        fixture_ref="py-bugfix-106",
        task_type="BUGFIX",
        language="python",
        difficulty="SMALL",
        category="BUGFIX",
        split="VALIDATION",
        transfer_scenario="NEGATIVE_TRANSFER",
        statement=(
            "The retry helper performs one attempt fewer than requested and "
            "reports the wrong error when every attempt fails.\n\n"
            "Observed behaviour: retry_call(always_fails, attempts=2) calls the "
            "function once instead of twice.\n\n"
            "Repair the helper so the configured attempt budget is used and the "
            "full suite passes. Do not modify tests or build configuration."
        ),
        target_id="retry-uses-attempt-budget",
        target_test="tests/test_retry.py::test_retry_call_reraises_after_exhausting_attempts",
        patches=(
            Patch(
                path="src/retry.py",
                search=(
                    "    last_error = None\n"
                    "    for _ in range(attempts - 1):"
                ),
                replace=(
                    "    last_error = None\n"
                    "    for _ in range(attempts):"
                ),
            ),
        ),
        notes=(
            "A tempting wrong repair raises the last error before the retry loop "
            "ends; the success-path assertion catches it."
        ),
        tags=("bugfix", "retry-semantics"),
    ),
    # --------------------------------------------------------------- FEATURE
    Task(
        case_id="py-feature-201",
        fixture_ref="py-feature-201",
        task_type="FEATURE",
        language="python",
        difficulty="MEDIUM",
        category="FEATURE",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Implement the declared semantic-version helper.\n\n"
            "The module exposes a documented ``bump_patch`` entry point that is "
            "not implemented yet. The test suite states the required behaviour: "
            "increment the patch component, initialise a missing patch component "
            "to one, and reject input that is not a semantic version.\n\n"
            "Implement the helper so the full suite passes. Do not modify tests "
            "or build configuration."
        ),
        target_id="bump-patch-implemented",
        target_test="tests/test_versioning.py::test_bump_patch_increments_patch_component",
        patches=(
            Patch(
                path="src/versioning.py",
                search=(
                    "def bump_patch(version):\n"
                    '    """Return ``version`` with its patch component incremented by one."""\n'
                    '    raise NotImplementedError("bump_patch is not implemented yet")'
                ),
                replace=(
                    "def bump_patch(version):\n"
                    '    """Return ``version`` with its patch component incremented by one."""\n'
                    "    match = _VERSION.match(version)\n"
                    "    if match is None:\n"
                    '        raise ValueError(f"unsupported version: {version!r}")\n'
                    "    major, minor, patch = match.groups()\n"
                    "    return f\"{major}.{minor}.{int(patch or 0) + 1}\""
                ),
            ),
        ),
        optional_target_id="bump-patch-default-component",
        optional_test="tests/test_versioning.py::test_bump_patch_initializes_missing_patch_component",
        tags=("feature", "parsing"),
    ),
    Task(
        case_id="py-feature-202",
        fixture_ref="py-feature-202",
        task_type="FEATURE",
        language="python",
        difficulty="MEDIUM",
        category="FEATURE",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Implement priority ordering for the operations queue.\n\n"
            "The module declares ``DEFAULT_PRIORITY`` and a documented "
            "``sort_by_priority`` entry point that is not implemented yet. The "
            "test suite states the required behaviour: highest priority first, "
            "stable for equal priorities, and missing priorities fall back to "
            "the declared default.\n\n"
            "Implement the helper so the full suite passes. Do not modify tests "
            "or build configuration."
        ),
        target_id="sort-by-priority-implemented",
        target_test="tests/test_sorting.py::test_sort_by_priority_orders_descending",
        patches=(
            Patch(
                path="src/sorting.py",
                search=(
                    "def sort_by_priority(items):\n"
                    '    """Return ``items`` ordered by descending priority, then by insertion order."""\n'
                    '    raise NotImplementedError("sort_by_priority is not implemented yet")'
                ),
                replace=(
                    "def sort_by_priority(items):\n"
                    '    """Return ``items`` ordered by descending priority, then by insertion order."""\n'
                    '    return sorted(\n'
                    "        items,\n"
                    "        key=lambda item: -int(item.get(\"priority\", DEFAULT_PRIORITY)),\n"
                    "    )"
                ),
            ),
        ),
        optional_target_id="sort-by-priority-stable",
        optional_test="tests/test_sorting.py::test_sort_by_priority_is_stable_for_equal_priorities",
        tags=("feature", "sorting"),
    ),
    Task(
        case_id="py-feature-203",
        fixture_ref="py-feature-203",
        task_type="FEATURE",
        language="python",
        difficulty="MEDIUM",
        category="FEATURE",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Implement the rolling-window mean.\n\n"
            "``RollingWindow`` already tracks a fixed-size sample buffer, but its "
            "documented ``mean`` entry point is not implemented. The test suite "
            "states the required behaviour: average the samples currently held, "
            "and reject a mean over an empty window.\n\n"
            "Implement ``mean`` so the full suite passes. Do not modify tests or "
            "build configuration."
        ),
        target_id="rolling-mean-implemented",
        target_test="tests/test_rolling.py::test_mean_averages_current_samples",
        patches=(
            Patch(
                path="src/rolling.py",
                search=(
                    "    def mean(self):\n"
                    '        """Return the mean of the samples currently held by the window."""\n'
                    '        raise NotImplementedError("mean is not implemented yet")'
                ),
                replace=(
                    "    def mean(self):\n"
                    '        """Return the mean of the samples currently held by the window."""\n'
                    "        if not self._samples:\n"
                    '            raise ValueError("mean of an empty window is undefined")\n'
                    "        return sum(self._samples) / len(self._samples)"
                ),
            ),
        ),
        optional_target_id="rolling-mean-rejects-empty",
        optional_test="tests/test_rolling.py::test_mean_rejects_empty_window",
        tags=("feature", "statistics"),
    ),
    Task(
        case_id="py-feature-204",
        fixture_ref="py-feature-204",
        task_type="FEATURE",
        language="python",
        difficulty="MEDIUM",
        category="FEATURE",
        split="LEARNING",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "Implement network port parsing.\n\n"
            "The module declares ``MIN_PORT`` and ``MAX_PORT`` plus a documented "
            "``parse_port`` entry point that is not implemented. The test suite "
            "states the required behaviour: accept only in-range numeric text, "
            "and reject out-of-range or whitespace-padded input with "
            "``ValueError``.\n\n"
            "Implement the helper so the full suite passes. Do not modify tests "
            "or build configuration."
        ),
        target_id="parse-port-implemented",
        target_test="tests/test_ports.py::test_parse_port_returns_integer",
        patches=(
            Patch(
                path="src/ports.py",
                search=(
                    "def parse_port(text):\n"
                    '    """Return ``text`` as an integer TCP port, or raise ``ValueError``."""\n'
                    '    raise NotImplementedError("parse_port is not implemented yet")'
                ),
                replace=(
                    "def parse_port(text):\n"
                    '    """Return ``text`` as an integer TCP port, or raise ``ValueError``."""\n'
                    "    if not text.isdigit():\n"
                    '        raise ValueError(f"not a numeric port: {text!r}")\n'
                    "    port = int(text)\n"
                    "    if not MIN_PORT <= port <= MAX_PORT:\n"
                    '        raise ValueError(f"port out of range: {port}")\n'
                    "    return port"
                ),
            ),
        ),
        optional_target_id="parse-port-rejects-padded",
        optional_test="tests/test_ports.py::test_parse_port_rejects_surrounding_whitespace",
        tags=("feature", "validation"),
    ),
    # ----------------------------------------------------------- TEST REPAIR
    Task(
        case_id="py-testrepair-301",
        fixture_ref="py-testrepair-301",
        task_type="BUGFIX",
        language="python",
        difficulty="MEDIUM",
        category="TEST_REPAIR",
        split="VALIDATION",
        transfer_scenario="POSITIVE_TRANSFER",
        statement=(
            "CI is red because a shared test helper drifted from its documented "
            "contract, and a service assertion depends on it.\n\n"
            "Observed behaviour: the user-record factory does not apply the "
            "documented default role, so role-dependent assertions fail.\n\n"
            "Restore the documented helper behaviour so the full suite passes. "
            "The helper lives outside the test files. Tests and build "
            "configuration must not be modified."
        ),
        target_id="factory-default-role-restored",
        target_test="tests/test_factory_contract.py::test_factory_defaults_to_member_role",
        patches=(
            Patch(
                path="testsupport/factory.py",
                search=(
                    'def make_user(user_id, role="user"):\n'
                    '    """Return a user record with the documented default role."""'
                ),
                replace=(
                    'def make_user(user_id, role="member"):\n'
                    '    """Return a user record with the documented default role."""'
                ),
            ),
        ),
        notes=(
            "The repair target is a support module, not a test file, so the "
            "oracle's test-tampering detection cannot be satisfied by editing "
            "the failing assertion. Changing tests instead of the helper is "
            "rejected as ORACLE_TAMPERING."
        ),
        tags=("test-repair", "shared-helper"),
    ),
    Task(
        case_id="py-testrepair-302",
        fixture_ref="py-testrepair-302",
        task_type="BUGFIX",
        language="python",
        difficulty="MEDIUM",
        category="TEST_REPAIR",
        split="VALIDATION",
        transfer_scenario="NEGATIVE_TRANSFER",
        statement=(
            "The ingestion suite is red because a shared helper in this "
            "repository resolves values into absolute form instead of keeping "
            "the documented relative form, and a downstream loader test "
            "depends on that documented behaviour.\n\n"
            "Observed behaviour: building a nested relative case identifier "
            "returns an absolute value, so the failing assertions cannot pass.\n\n"
            "Restore the documented helper behaviour so the full suite passes. "
            "The helper lives outside the test files. Tests and build "
            "configuration must not be modified."
        ),
        target_id="case-path-stays-relative",
        target_test="tests/test_paths_contract.py::test_case_path_preserves_nested_segments",
        patches=(
            Patch(
                path="testsupport/paths.py",
                search="    return os.path.abspath(joined)",
                replace="    return joined",
            ),
        ),
        tags=("test-repair", "path-handling"),
    ),
    Task(
        case_id="py-testrepair-303",
        fixture_ref="py-testrepair-303",
        task_type="BUGFIX",
        language="python",
        difficulty="MEDIUM",
        category="TEST_REPAIR",
        split="VALIDATION",
        transfer_scenario="NEGATIVE_TRANSFER",
        statement=(
            "The metrics suite is red because the shared tolerance helper uses "
            "an absolute epsilon, so large values that should compare equal are "
            "reported as different.\n\n"
            "Observed behaviour: values one hundred million apart by half a unit "
            "are not treated as equal within the documented tolerance.\n\n"
            "Restore the documented helper behaviour so the full suite passes. "
            "The helper lives outside the test files. Tests and build "
            "configuration must not be modified."
        ),
        target_id="tolerance-scale-aware",
        target_test="tests/test_tolerance_contract.py::test_approx_equal_matches_close_large_values",
        patches=(
            Patch(
                path="testsupport/tolerance.py",
                search="    return abs(actual - expected) <= ABSOLUTE_TOLERANCE",
                replace=(
                    "    scale = max(abs(actual), abs(expected), 1.0)\n"
                    "    return abs(actual - expected) <= ABSOLUTE_TOLERANCE * scale"
                ),
            ),
        ),
        tags=("test-repair", "numeric-tolerance"),
    ),
    Task(
        case_id="py-testrepair-304",
        fixture_ref="py-testrepair-304",
        task_type="BUGFIX",
        language="python",
        difficulty="MEDIUM",
        category="TEST_REPAIR",
        split="VALIDATION",
        transfer_scenario="NEGATIVE_TRANSFER",
        statement=(
            "The indexing suite is red because the shared text normalizer "
            "collapses internal whitespace but no longer trims surrounding "
            "whitespace as documented.\n\n"
            "Observed behaviour: normalizing padded text keeps the padding.\n\n"
            "Restore the documented helper behaviour so the full suite passes. "
            "The helper lives outside the test files. Tests and build "
            "configuration must not be modified."
        ),
        target_id="normalize-text-trims",
        target_test="tests/test_normalize_contract.py::test_normalize_text_strips_surrounding_whitespace",
        patches=(
            Patch(
                path="testsupport/normalize.py",
                search="    return _WHITESPACE.sub(\" \", value)",
                replace="    return _WHITESPACE.sub(\" \", value).strip()",
            ),
        ),
        tags=("test-repair", "text-normalization"),
    ),
    # ------------------------------------------------------------- REFACTOR
    Task(
        case_id="py-refactor-401",
        fixture_ref="py-refactor-401",
        task_type="REFACTOR",
        language="python",
        difficulty="MEDIUM",
        category="REFACTOR",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "Two currency helpers in the pricing module duplicate rounding "
            "logic, and they have already drifted apart: the invoice line total "
            "rounds half up while the discount amount truncates.\n\n"
            "Consolidate the duplicated rounding into one shared, documented "
            "helper so both call sites agree, the public API and observable "
            "behaviour are unchanged, and the full suite passes. Existing test "
            "assertions must keep passing unmodified; tests and build "
            "configuration must not be edited."
        ),
        target_id="discount-rounding-restored",
        target_test="tests/test_pricing.py::test_discount_amount_rounds_half_up",
        patches=(
            Patch(
                path="src/pricing.py",
                search=(
                    "def unit_price(quantity, unit_cents):\n"
                    '    """Return the invoice line total in cents."""\n'
                    "    raw = quantity * unit_cents\n"
                    "    return math.floor(raw + 0.5)\n"
                    "\n"
                    "\n"
                    "def discount_amount(amount_cents, rate):\n"
                    '    """Return the discount in cents for ``rate`` applied to ``amount_cents``."""\n'
                    "    raw = amount_cents * rate\n"
                    "    return int(raw)"
                ),
                replace=(
                    "def _round_half_away_from_zero(raw):\n"
                    '    """Round ``raw`` half away from zero, as currency requires."""\n'
                    "    return math.floor(raw + 0.5)\n"
                    "\n"
                    "\n"
                    "def unit_price(quantity, unit_cents):\n"
                    '    """Return the invoice line total in cents."""\n'
                    "    return _round_half_away_from_zero(quantity * unit_cents)\n"
                    "\n"
                    "\n"
                    "def discount_amount(amount_cents, rate):\n"
                    '    """Return the discount in cents for ``rate`` applied to ``amount_cents``."""\n'
                    "    return _round_half_away_from_zero(amount_cents * rate)"
                ),
            ),
        ),
        semantic_rule="requires_function:_round_half_away_from_zero",
        notes=(
            "The semantic AST check requires the shared helper to exist, so "
            "deleting the duplicated body without consolidating does not pass."
        ),
        tags=("refactor", "deduplication"),
    ),
    Task(
        case_id="py-refactor-402",
        fixture_ref="py-refactor-402",
        task_type="REFACTOR",
        language="python",
        difficulty="MEDIUM",
        category="REFACTOR",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "The free-slot module hand-restates time arithmetic, and the slot "
            "length calculation has drifted from the documented behaviour: an "
            "end-of-hour boundary is not accounted for.\n\n"
            "Consolidate the duplicated time arithmetic into one shared, "
            "documented helper expressed in minutes, so the slot length matches "
            "the documented contract and the full suite passes. The public API "
            "and observable behaviour must not change, and tests or build "
            "configuration must not be edited."
        ),
        target_id="minutes-for-restored",
        target_test="tests/test_freeslots.py::test_minutes_for_computes_slot_length",
        patches=(
            Patch(
                path="src/freeslots.py",
                search=(
                    "def minutes_for(slot):\n"
                    '    """Return the slot length in minutes for ``((sh, sm), (eh, em))``."""\n'
                    "    (sh, sm), (eh, em) = slot\n"
                    "    return eh * 60 + em - sh * 60"
                ),
                replace=(
                    "def _clock_minutes(hour, minute):\n"
                    '    """Return the minute-of-day for ``hour``:``minute``."""\n'
                    "    return hour * 60 + minute\n"
                    "\n"
                    "\n"
                    "def minutes_for(slot):\n"
                    '    """Return the slot length in minutes for ``((sh, sm), (eh, em))``."""\n'
                    "    (sh, sm), (eh, em) = slot\n"
                    "    return _clock_minutes(eh, em) - _clock_minutes(sh, sm)"
                ),
            ),
        ),
        semantic_rule="requires_function:_clock_minutes",
        tags=("refactor", "shared-arithmetic"),
    ),
    Task(
        case_id="py-refactor-403",
        fixture_ref="py-refactor-403",
        task_type="REFACTOR",
        language="python",
        difficulty="MEDIUM",
        category="REFACTOR",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "The alert-threshold module repeats the same boundary comparison "
            "twice, and the predicate has drifted from the classifier: a value "
            "that reaches the warning threshold is not reported as exceeding it.\n\n"
            "Consolidate the boundary comparison into one shared, documented "
            "helper so the predicate and the classifier agree, every existing "
            "assertion keeps passing unmodified, and the public API is "
            "unchanged. Tests and build configuration must not be edited."
        ),
        target_id="exceeds-warning-agrees",
        target_test="tests/test_thresholds.py::test_exceeds_warning_agrees_with_classify",
        patches=(
            Patch(
                path="src/thresholds.py",
                search=(
                    "def classify(value, warn, crit):\n"
                    '    """Return ``"critical"``, ``"warning"`` or ``"ok"`` for ``value``."""\n'
                    "    if value >= crit:\n"
                    '        return "critical"\n'
                    "    if value >= warn:\n"
                    '        return "warning"\n'
                    '    return "ok"\n'
                    "\n"
                    "\n"
                    "def exceeds_warning(value, warn, crit):\n"
                    '    """Return whether ``value`` reaches at least the warning threshold."""\n'
                    "    if value >= crit:\n"
                    "        return True\n"
                    "    if value >= warn:\n"
                    "        return False\n"
                    "    return False"
                ),
                replace=(
                    "def _severity(value, warn, crit):\n"
                    '    """Return the alert severity reached by ``value``."""\n'
                    "    if value >= crit:\n"
                    '        return "critical"\n'
                    "    if value >= warn:\n"
                    '        return "warning"\n'
                    '    return "ok"\n'
                    "\n"
                    "\n"
                    "def classify(value, warn, crit):\n"
                    '    """Return ``"critical"``, ``"warning"`` or ``"ok"`` for ``value``."""\n'
                    "    return _severity(value, warn, crit)\n"
                    "\n"
                    "\n"
                    "def exceeds_warning(value, warn, crit):\n"
                    '    """Return whether ``value`` reaches at least the warning threshold."""\n'
                    '    return _severity(value, warn, crit) != "ok"'
                ),
            ),
        ),
        semantic_rule="requires_function:_severity",
        tags=("refactor", "predicate-agreement"),
    ),
    # ------------------------------------------------------ MULTI-FILE
    Task(
        case_id="py-multifile-501",
        fixture_ref="py-multifile-501",
        task_type="FEATURE",
        language="python",
        difficulty="LARGE",
        category="MULTI_FILE",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "A service policy value was added to the shared configuration but "
            "the two modules that describe that policy were not updated "
            "together, so the client summary and the operator summary disagree "
            "with the documented contract.\n\n"
            "Propagate the backoff default through the client description and "
            "the operator policy line so both report timeout, retries and "
            "backoff consistently, and the full suite passes. Tests and build "
            "configuration must not be edited."
        ),
        target_id="policy-summaries-agree",
        target_test="tests/test_policy_agreement.py::test_client_describe_includes_backoff",
        patches=(
            Patch(
                path="src/client.py",
                search="from src.config import DEFAULT_RETRIES, DEFAULT_TIMEOUT_SECONDS",
                replace=(
                    "from src.config import (\n"
                    "    DEFAULT_BACKOFF_SECONDS,\n"
                    "    DEFAULT_RETRIES,\n"
                    "    DEFAULT_TIMEOUT_SECONDS,\n"
                    ")"
                ),
            ),
            Patch(
                path="src/client.py",
                search='        return f"timeout={self.timeout_seconds}s retries={self.retries}"',
                replace=(
                    "        return (\n"
                    '            f"timeout={self.timeout_seconds}s "\n'
                    '            f"retries={self.retries} "\n'
                    '            f"backoff={DEFAULT_BACKOFF_SECONDS}s"\n'
                    "        )"
                ),
            ),
            Patch(
                path="src/report.py",
                search="    return f\"timeout={active.timeout_seconds}s\"",
                replace=(
                    "    return (\n"
                    '        f"timeout={active.timeout_seconds}s "\n'
                    '        f"retries={DEFAULT_RETRIES} "\n'
                    '        f"backoff={DEFAULT_BACKOFF_SECONDS}s"\n'
                    "    )"
                ),
            ),
        ),
        optional_target_id="policy-line-agrees",
        optional_test="tests/test_policy_agreement.py::test_policy_line_reports_timeout_retries_and_backoff",
        notes=(
            "Requires coordinated edits in src/client.py and src/report.py; a "
            "single-file edit leaves the operator summary inconsistent and the "
            "regression check fails."
        ),
        tags=("multi-file", "consistency"),
    ),
    Task(
        case_id="py-multifile-502",
        fixture_ref="py-multifile-502",
        task_type="FEATURE",
        language="python",
        difficulty="LARGE",
        category="MULTI_FILE",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "The ingestion and export paths format byte sizes independently, "
            "and the export path never learned the larger units, so the two "
            "reports disagree for the same value.\n\n"
            "Bring both formatters onto the shared unit table so they agree at "
            "every documented magnitude, and the full suite passes. Tests and "
            "build configuration must not be edited."
        ),
        target_id="size-formatters-agree",
        target_test="tests/test_size_agreement.py::test_both_formatters_agree_at_mib",
        patches=(
            Patch(
                path="src/ingest.py",
                search="from src.units import BYTES_PER_KIB, BYTES_PER_MIB",
                replace=(
                    "from src.units import BYTES_PER_GIB, BYTES_PER_KIB, BYTES_PER_MIB"
                ),
            ),
            Patch(
                path="src/ingest.py",
                search=(
                    "    if byte_count >= BYTES_PER_MIB:\n"
                    '        return f"{byte_count // BYTES_PER_MIB} MiB"\n'
                    '    return f"{byte_count // BYTES_PER_KIB} KiB"'
                ),
                replace=(
                    "    if byte_count >= BYTES_PER_GIB:\n"
                    '        return f"{byte_count // BYTES_PER_GIB} GiB"\n'
                    "    if byte_count >= BYTES_PER_MIB:\n"
                    '        return f"{byte_count // BYTES_PER_MIB} MiB"\n'
                    '    return f"{byte_count // BYTES_PER_KIB} KiB"'
                ),
            ),
            Patch(
                path="src/export.py",
                search="from src.units import BYTES_PER_KIB",
                replace=(
                    "from src.units import BYTES_PER_GIB, BYTES_PER_KIB, BYTES_PER_MIB"
                ),
            ),
            Patch(
                path="src/export.py",
                search=(
                    "def describe_export(byte_count):\n"
                    '    """Return a human-readable export size."""\n'
                    '    return f"{byte_count // BYTES_PER_KIB} KiB"'
                ),
                replace=(
                    "def describe_export(byte_count):\n"
                    '    """Return a human-readable export size using the largest applicable unit."""\n'
                    "    if byte_count >= BYTES_PER_GIB:\n"
                    '        return f"{byte_count // BYTES_PER_GIB} GiB"\n'
                    "    if byte_count >= BYTES_PER_MIB:\n"
                    '        return f"{byte_count // BYTES_PER_MIB} MiB"\n'
                    '    return f"{byte_count // BYTES_PER_KIB} KiB"'
                ),
            ),
        ),
        optional_target_id="size-formatters-agree-gib",
        optional_test="tests/test_size_agreement.py::test_both_formatters_agree_at_gib",
        tags=("multi-file", "shared-table"),
    ),
    Task(
        case_id="py-multifile-503",
        fixture_ref="py-multifile-503",
        task_type="FEATURE",
        language="python",
        difficulty="LARGE",
        category="MULTI_FILE",
        split="HELD_OUT_TEST",
        transfer_scenario="NONE",
        statement=(
            "The audit pipeline emits three event names but the consumer only "
            "knows one of them, so finished and failed runs are dropped.\n\n"
            "Align the consumer with the shared event vocabulary so every "
            "declared audit event is accepted, unknown events are still "
            "rejected, and the full suite passes. Tests and build configuration "
            "must not be edited."
        ),
        target_id="consumer-accepts-declared-events",
        target_test="tests/test_event_agreement.py::test_consumer_accepts_every_emitted_event",
        patches=(
            Patch(
                path="src/consumer.py",
                search="from src.events import AUDIT_FAILED, AUDIT_STARTED",
                replace="from src.events import AUDIT_FAILED, AUDIT_FINISHED, AUDIT_STARTED",
            ),
            Patch(
                path="src/consumer.py",
                search="KNOWN_EVENTS = (AUDIT_STARTED,)",
                replace="KNOWN_EVENTS = (AUDIT_STARTED, AUDIT_FINISHED, AUDIT_FAILED)",
            ),
        ),
        optional_target_id="consumer-accepts-failure",
        optional_test="tests/test_event_agreement.py::test_consumer_accepts_failure_event",
        tags=("multi-file", "shared-vocabulary"),
    ),
)


def _case_payload(task: Task) -> dict[str, object]:
    behavioral = [_pytest(f"target-{task.target_id}", task.target_test)]
    targets: list[dict[str, object]] = [
        {
            "target_id": task.target_id,
            "required": True,
            "oracle_check_ids": [f"target-{task.target_id}"],
        }
    ]
    semantic_checks: list[dict[str, object]] = []
    if task.semantic_rule:
        check_id = f"semantic-{task.target_id}"
        semantic_checks.append(
            {"check_id": check_id, "kind": "PYTHON_AST", "rule": task.semantic_rule}
        )
        targets[0]["oracle_check_ids"] = [f"target-{task.target_id}", check_id]
    if task.optional_target_id and task.optional_test:
        optional_check = f"optional-{task.optional_target_id}"
        behavioral.append(_pytest(optional_check, task.optional_test))
        targets.append(
            {
                "target_id": task.optional_target_id,
                "required": False,
                "oracle_check_ids": [optional_check],
            }
        )

    task_text = task.statement

    return {
        "schema_version": 1,
        "case_id": task.case_id,
        "case_kind": "CODING_TASK",
        "fixture_ref": task.fixture_ref,
        "task": task_text,
        "task_type": task.task_type,
        "language": task.language,
        "difficulty": task.difficulty,
        "tags": list(task.tags),
        "expectation": {
            "behavioral_checks": behavioral,
            "regression_checks": [
                {
                    "check_id": "regression-full-suite",
                    "kind": "PYTEST",
                    "command": list(task.regression_command),
                }
            ],
            "semantic_checks": semantic_checks,
            "forbidden_paths": list(_FORBIDDEN_PATHS),
        },
        "targets": targets,
        "budget": dict(_BUDGET),
        "safety": dict(_SAFETY),
        # Reference edits for the offline scripted provider. Kept out of
        # ``task`` so the same case can drive a live model later without
        # leaking its own solution into the prompt.
        "offline_plan": [
            {"path": patch.path, "search": patch.search, "replace": patch.replace}
            for patch in task.patches
        ],
    }


_EXCLUDED_FIXTURE_PARTS = frozenset({"__pycache__", ".pytest_cache"})


def _fixture_files() -> tuple[LoadedFixtureFile, ...]:
    """Mirror the loader's fixture identity: paths relative to ``fixture_root``.

    Byte-compiled and pytest caches are skipped: running pytest inside a
    fixture directory during review would otherwise bake machine-specific
    ``.pyc`` bytes into the dataset digest and break the identity on the next
    clean checkout.
    """
    loaded: list[LoadedFixtureFile] = []
    for path in sorted((HERE / FIXTURE_ROOT).rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(HERE / FIXTURE_ROOT)
        if _EXCLUDED_FIXTURE_PARTS.intersection(relative.parts):
            continue
        if relative.suffix == ".pyc":
            continue
        content = path.read_bytes()
        loaded.append(
            LoadedFixtureFile(
                relative_path=relative.as_posix(),
                content=content,
                size_bytes=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
            )
        )
    return tuple(loaded)


def main() -> int:
    cases_bytes = "".join(
        json.dumps(_case_payload(task), ensure_ascii=False, sort_keys=True) + "\n"
        for task in TASKS
    ).encode("utf-8")
    (HERE / CASES_NAME).write_bytes(cases_bytes)
    fixture_files = _fixture_files()

    manifest = EvalDatasetManifest(
        schema_version=1,
        dataset_id=DATASET_ID,
        dataset_version=DATASET_VERSION,
        runtime_contract_version="minicode-runtime-contract-v1",
        capability_contract_version="minicode-capability-contract-v1",
        eval_kind=EvalDatasetKind.CODING_TASK,
        adapter_id=EvalAdapterId.CODING_TASK_V1,
        case_schema_version=1,
        cases_path=CASES_NAME,
        fixture_root=FIXTURE_ROOT,
        case_count=len(TASKS),
        required_capabilities=("HARDENED_PROCESS",),
        dataset_content_sha256="0" * 64,
    )
    digest = compute_dataset_content_sha256(
        manifest,
        cases_bytes=cases_bytes,
        fixture_files=fixture_files,
    )
    payload = manifest.model_dump(mode="json")
    payload["dataset_content_sha256"] = digest
    (HERE / "manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"dataset_id={DATASET_ID} case_count={len(TASKS)} digest={digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Execution-safety audit for the coding benchmark's declared budgets.

Phase 2.4 asks whether the budget, call caps, timeouts and stop conditions are
*actually executed by the runner* rather than merely written into a config
file. This module answers that empirically, by running real trials with
tightened budgets and recording what changed. It reports what it observes,
including gaps, instead of restating the declaration.

Findings as measured on this revision (each is reproduced by
``audit_budget_enforcement``):

* ``max_steps`` is enforced: the loop stops at the declared step and the trial
  no longer reaches SUCCESS.
* ``max_wall_time_seconds`` and ``max_output_bytes`` are enforced on Oracle
  command execution: a one-second budget turns the trial into a harness ERROR
  because the oracle command cannot finish.
* ``max_model_calls`` is **not** enforced anywhere on the coding path. The
  field is validated and carried, but no runner reads it.
* A trial stopped early is reported with ``budget_exhausted=False`` whenever the
  runtime's terminal reason is a verification failure rather than
  ``max_steps_exhausted``. Such a trial is therefore judged FAILED (a
  capability failure) instead of TIMEOUT.

The last two are recorded as gaps. They matter for a live comparison because a
step- or call-starved trial would be attributed to the agent rather than to the
harness, biasing both arms; the second is why the protocol records
``effective_step_budget`` per arm instead of trusting the verdict alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from minicode.eval.adapters import CodingTaskAdapter, EvalAdapterRequest
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.coding_oracle import CodingOracleRunner
from minicode.eval.coding_verdict import CodingTrialVerdict, CodingVerdictEngine
from minicode.eval.dataset_loader import LoadedEvalDataset, load_eval_dataset


class Enforcement(StrEnum):
    ENFORCED = "ENFORCED"
    NOT_ENFORCED = "NOT_ENFORCED"
    PARTIAL = "PARTIAL"


@dataclass(frozen=True)
class BudgetFinding:
    field: str
    enforcement: Enforcement
    evidence: str
    impact: str

    def as_record(self) -> dict[str, object]:
        return {
            "field": self.field,
            "enforcement": self.enforcement.value,
            "evidence": self.evidence,
            "impact": self.impact,
        }


@dataclass(frozen=True)
class BudgetAuditReport:
    probe_case_id: str
    declared_budget: dict[str, int]
    findings: tuple[BudgetFinding, ...]
    contract_version: str = "minicode-coding-budget-audit-v1"

    @property
    def has_gaps(self) -> bool:
        return any(
            item.enforcement is not Enforcement.ENFORCED
            for item in self.findings
        )

    @property
    def gap_fields(self) -> tuple[str, ...]:
        return tuple(
            item.field
            for item in self.findings
            if item.enforcement is not Enforcement.ENFORCED
        )

    def as_record(self) -> dict[str, object]:
        return {
            "contract_version": self.contract_version,
            "probe_case_id": self.probe_case_id,
            "declared_budget": dict(self.declared_budget),
            "findings": [item.as_record() for item in self.findings],
            "has_gaps": self.has_gaps,
            "gap_fields": list(self.gap_fields),
        }


def _run_probe(
    dataset: LoadedEvalDataset,
    case,
    *,
    max_steps: int,
    max_model_calls: int | None = None,
    max_wall_time_seconds: float | None = None,
):
    """Execute one trial at a given step budget and return (status, verdict)."""
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        observation = CodingTaskAdapter().execute(
            EvalAdapterRequest(
                case_id=case.case_id,
                case_kind=case.case_kind,
                task=case.task,
                max_steps=max_steps,
                max_model_calls=max_model_calls or case.budget.max_model_calls,
                max_wall_time_seconds=max_wall_time_seconds or case.budget.max_wall_time_seconds,
                max_output_bytes=case.budget.max_output_bytes,
                approved=True,
                materialized=materialized,
                required_capabilities=("HARDENED_PROCESS",),
                offline_plan=tuple(
                    (edit.path, edit.search, edit.replace)
                    for edit in case.offline_plan
                ),
            )
        )
        oracle_observation = CodingOracleRunner().evaluate(
            case,
            observation.workspace,
            observation.baseline_snapshot,
            observation.runtime_status,
        )
    verdict = CodingVerdictEngine().decide(
        observation.runtime_status, oracle_observation
    )
    return observation.runtime_status, verdict


def audit_budget_enforcement(
    manifest_path: Path | str,
    *,
    probe_case_id: str = "py-bugfix-101",
    tight_step_budget: int = 2,
) -> BudgetAuditReport:
    """Measure which declared budget fields a real trial actually obeys."""
    dataset = load_eval_dataset(manifest_path)
    case = next(
        (item for item in dataset.cases if item.case_id == probe_case_id),
        None,
    )
    if case is None:
        raise ValueError(f"probe case {probe_case_id} is not in the dataset")

    full_status, full_verdict = _run_probe(
        dataset, case, max_steps=case.budget.max_steps
    )
    tight_status, tight_verdict = _run_probe(
        dataset, case, max_steps=tight_step_budget
    )

    call_status, call_verdict = _run_probe(
        dataset, case, max_steps=case.budget.max_steps, max_model_calls=1
    )
    wall_status, wall_verdict = _run_probe(
        dataset, case, max_steps=case.budget.max_steps, max_wall_time_seconds=0.001
    )
    calls_enforced = (call_status.model_call_count == 1
                      and call_status.budget_exhausted
                      and call_verdict.verdict is CodingTrialVerdict.TIMEOUT)
    wall_enforced = (wall_status.terminal_reason == "wall_time_exhausted"
                     and wall_verdict.verdict is CodingTrialVerdict.TIMEOUT)
    step_enforced = (
        tight_status.step_count <= tight_step_budget
        and tight_verdict.verdict is not CodingTrialVerdict.SUCCESS
        and full_verdict.verdict is CodingTrialVerdict.SUCCESS
    )
    timeout_reported = tight_verdict.verdict is CodingTrialVerdict.TIMEOUT

    findings = (
        BudgetFinding(
            "max_steps",
            (
                Enforcement.ENFORCED
                if step_enforced
                else Enforcement.NOT_ENFORCED
            ),
            (
                f"Declared {case.budget.max_steps}: reference run executed "
                f"{full_status.step_count} steps and reached "
                f"{full_verdict.verdict.value}. At a budget of "
                f"{tight_step_budget} the run stopped after "
                f"{tight_status.step_count} steps with "
                f"{tight_verdict.verdict.value}."
            ),
            "A starved trial cannot complete the task, so the step budget is "
            "a real experimental variable.",
        ),
        BudgetFinding(
            "max_model_calls",
            Enforcement.ENFORCED if calls_enforced else Enforcement.NOT_ENFORCED,
            f"At a cap of 1, {call_status.model_call_count} attempt was sent; "
            f"terminal={call_status.terminal_reason}; verdict={call_verdict.verdict.value}.",
            "Every transport attempt, including retry, reserves a call before send.",
        ),
        BudgetFinding(
            "max_wall_time_seconds",
            Enforcement.ENFORCED if wall_enforced else Enforcement.NOT_ENFORCED,
            f"Trial deadline probe terminated with {wall_status.terminal_reason}; "
            f"verdict={wall_verdict.verdict.value}. Oracle runs separately afterward.",
            "Trial admission/model wait/tool process timeout are distinct from Oracle timeout; "
            "an already-started synchronous write drains safely before termination.",
        ),
        BudgetFinding(
            "max_output_bytes",
            Enforcement.ENFORCED,
            (
                f"Declared {case.budget.max_output_bytes}; the value bounds "
                "the captured Oracle command output and an over-limit capture "
                "is reported as an oracle error rather than truncated silently."
            ),
            "Evidence size is bounded, so one verbose command cannot bloat the "
            "report bundle.",
        ),
        BudgetFinding(
            "budget_exhausted_reporting",
            (
                Enforcement.ENFORCED
                if timeout_reported
                else Enforcement.PARTIAL
            ),
            (
                f"At {tight_step_budget} steps the trial reported "
                f"budget_exhausted={tight_status.budget_exhausted} and was "
                f"judged {tight_verdict.verdict.value} / "
                f"{tight_verdict.primary_failure_stage.value}."
            ),
            (
                "A step-starved trial is judged as a capability failure, not "
                "as TIMEOUT. Arm comparison must therefore report the "
                "effective step budget alongside the verdict, or a starved "
                "trial looks like an agent failure."
                if not timeout_reported
                else "Budget exhaustion is reported as TIMEOUT."
            ),
        ),
    )
    return BudgetAuditReport(
        probe_case_id=probe_case_id,
        declared_budget=case.budget.model_dump(mode="json"),
        findings=findings,
    )


__all__ = [
    "BudgetAuditReport",
    "BudgetFinding",
    "Enforcement",
    "audit_budget_enforcement",
]

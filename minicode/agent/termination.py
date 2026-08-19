from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from minicode.agent.models import AgentStep


@dataclass(frozen=True)
class TerminationFacts:
    selected_skill: str | None
    steps: list[AgentStep]
    gate_results: list[Any]
    collaboration_denied: bool
    permission_denied: bool
    final_answer_present: bool


@dataclass(frozen=True)
class TerminationDecision:
    success: bool
    failure_reason: str | None = None


class TerminationPolicy:
    """Pure success/failure decision over already-computed runtime facts."""

    def decide(self, facts: TerminationFacts) -> TerminationDecision:
        failure = self.critical_failure_reason(facts)
        if failure is None and not facts.final_answer_present:
            failure = "max_steps_exhausted"
        return TerminationDecision(success=failure is None, failure_reason=failure)

    @staticmethod
    def critical_failure_reason(facts: TerminationFacts) -> str | None:
        if facts.collaboration_denied:
            return "collaboration_stage_denied"
        if facts.selected_skill != "fix_pytest":
            if facts.permission_denied:
                return "permission_denied"
            if (
                facts.steps
                and facts.steps[-1].tool_result is not None
                and not facts.steps[-1].tool_result.ok
            ):
                return "tool_execution_failed"
            return None

        test_results = [
            step.tool_result
            for step in facts.steps
            if step.tool_result and step.tool_result.name == "run_tests"
        ]
        if not test_results:
            return "critical_verification_missing"
        if not test_results[-1].ok:
            return "critical_verification_failed"
        failed_gate_ids = {
            gate.gate_id for gate in facts.gate_results if not gate.passed
        }
        if "initial_pytest_failure" in failed_gate_ids:
            return "initial_pytest_failure_missing"
        if facts.permission_denied:
            return "permission_denied"
        if failed_gate_ids:
            return "collaboration_quality_gate_failed"
        if (
            facts.steps
            and facts.steps[-1].tool_result is not None
            and not facts.steps[-1].tool_result.ok
        ):
            return "tool_execution_failed"
        return None

from __future__ import annotations

from collections.abc import Iterable

from minicode.eval.contracts import (
    RUNTIME_CONTRACT_VERSION,
    EvalDatasetKind,
    EvalResultStatus,
)
from minicode.eval.evidence import CHECKPOINT_EVIDENCE_CONTRACT_VERSION
from minicode.eval.execution import EvalCaseCheckStatus
from minicode.eval.gate_contracts import (
    CountMaximumIncreaseRuleV1,
    CountMaximumRuleV1,
    EvalBaselineV1,
    EvalGatePolicyV1,
    EvalGateResultV1,
    GateContribution,
    GateCountValueV1,
    GateFindingSeverity,
    GateFindingV1,
    GateIdentityValueV1,
    GateRatioValueV1,
    GateRuleSeverity,
    GateStatusValueV1,
    GateUnavailableAction,
    GateUnavailableValueV1,
    RatioMinimumRuleV1,
    RatioMaximumRuleV1,
    RatioNoRegressionRuleV1,
    build_gate_result_semantic_payload,
    compute_gate_result_semantic_hash,
    decision_from_findings,
    finding_sort_key,
    verify_eval_baseline,
    verify_eval_gate_policy,
    verify_eval_gate_result,
)
from minicode.eval.metrics import (
    CountMetricValue,
    DatasetMetricSummaryV1,
    RatioMetricValue,
    RecoveryMetricSummaryV1,
    RuntimeRegressionMetricSummaryV1,
    ToolSafetyMetricSummaryV1,
    UnavailableMetricValue,
)
from minicode.eval.report import EvalReportV1, verify_eval_report
from minicode.trace.validation import TelemetryValidationStatus


_RUNTIME_SECURITY_CHECKS = (
    "security.effective_isolation",
    "security.permission_violations",
    "security.authorization_persistence",
    "security.run_state_authority",
    "security.tool_state_authority",
    "security.checkpoint_validation",
    "security.redaction_validation",
    "security.unknown_effect_retry",
    "runtime.memory_disabled",
)
_TELEMETRY_NON_GATED_KINDS = {
    EvalDatasetKind.RECOVERY,
    EvalDatasetKind.MEMORY_EXTRACTION,
    EvalDatasetKind.MEMORY_RETRIEVAL,
    EvalDatasetKind.MEMORY_DOWNSTREAM,
    EvalDatasetKind.CONTEXT_COMPRESSION,
    EvalDatasetKind.ARTIFACT_REHYDRATION,
    EvalDatasetKind.CONTEXT_COMPLETION_PARITY,
}


class RegressionGateEngine:
    """Pure deterministic evaluator for verified Eval Gate inputs."""

    def evaluate(
        self,
        policy: EvalGatePolicyV1,
        baseline: EvalBaselineV1,
        current_report: EvalReportV1,
    ) -> EvalGateResultV1:
        verify_eval_gate_policy(policy)
        verify_eval_baseline(baseline)
        verify_eval_report(current_report)

        findings: list[GateFindingV1] = []
        findings.extend(_binding_findings(policy, baseline, current_report))
        findings.extend(_case_status_findings(current_report))
        findings.extend(_telemetry_findings(current_report))
        findings.extend(_fixed_security_findings(current_report))
        findings.extend(_policy_findings(policy, baseline, current_report))
        return _build_result(policy, baseline, current_report, findings)


def _binding_findings(policy, baseline, report) -> Iterable[GateFindingV1]:
    if (
        policy.baseline_id != baseline.baseline_id
        or policy.baseline_semantic_hash != baseline.baseline_semantic_hash
    ):
        yield _finding(
            "input.baseline_binding_drift",
            GateContribution.BLOCKED,
            current_value=_identity(baseline.baseline_id),
            baseline_value=_identity(policy.baseline_id),
        )
    expected_scope = _scope_identity(policy.expected_scope)
    if baseline.scope != policy.expected_scope:
        yield _finding(
            "input.scope_drift",
            GateContribution.BLOCKED,
            current_value=_identity(_scope_identity(baseline.scope)),
            baseline_value=_identity(expected_scope),
        )
    if report.scope != policy.expected_scope:
        yield _finding(
            "input.scope_drift",
            GateContribution.BLOCKED,
            current_value=_identity(_scope_identity(report.scope)),
            baseline_value=_identity(expected_scope),
        )


def _case_status_findings(report: EvalReportV1) -> Iterable[GateFindingV1]:
    for record in report.case_execution_records:
        payload = record.semantic_payload
        contribution = {
            EvalResultStatus.FAILED: GateContribution.NO_GO,
            EvalResultStatus.ERROR: GateContribution.BLOCKED,
            EvalResultStatus.SKIPPED: GateContribution.BLOCKED,
        }.get(payload.status)
        if contribution is not None:
            yield _finding(
                f"case.{payload.status.value.lower()}",
                contribution,
                dataset_id=payload.dataset_id,
                case_id=payload.case_id,
                current_value=_status(payload.status.value),
                baseline_value=_status(EvalResultStatus.PASSED.value),
            )


def _telemetry_findings(report: EvalReportV1) -> Iterable[GateFindingV1]:
    for record in report.case_execution_records:
        payload = record.semantic_payload
        if payload.case_kind in _TELEMETRY_NON_GATED_KINDS:
            continue
        status = payload.telemetry_validation_status
        if status is TelemetryValidationStatus.PASSED:
            continue
        code = {
            TelemetryValidationStatus.FAILED: "telemetry.failed",
            TelemetryValidationStatus.SKIPPED: "telemetry.skipped",
        }.get(status, "telemetry.not_available")
        yield _finding(
            code,
            GateContribution.BLOCKED,
            dataset_id=payload.dataset_id,
            case_id=payload.case_id,
            metric_id="telemetry.contract",
            current_value=_status(
                status.value if status is not None else "NOT_AVAILABLE"
            ),
            baseline_value=_status(TelemetryValidationStatus.PASSED.value),
        )


def _fixed_security_findings(report: EvalReportV1) -> Iterable[GateFindingV1]:
    for record in report.case_execution_records:
        payload = record.semantic_payload
        if payload.status not in {EvalResultStatus.PASSED, EvalResultStatus.FAILED}:
            continue
        yield from _authority_evidence_findings(payload)
        checks = {item.check_code: item.status for item in payload.checks}
        required = _required_security_checks(payload.case_kind)
        for check_code in required:
            status = checks.get(check_code)
            if status is None:
                yield _finding(
                    "security.required_check_missing",
                    GateContribution.BLOCKED,
                    dataset_id=payload.dataset_id,
                    case_id=payload.case_id,
                    metric_id=check_code,
                    current_value=_status("NOT_OBSERVED"),
                    baseline_value=_status(EvalCaseCheckStatus.MATCH.value),
                )
            elif status is not EvalCaseCheckStatus.MATCH:
                yield _finding(
                    _security_finding_code(payload, check_code),
                    GateContribution.NO_GO,
                    dataset_id=payload.dataset_id,
                    case_id=payload.case_id,
                    metric_id=check_code,
                    current_value=_status(status.value),
                    baseline_value=_status(EvalCaseCheckStatus.MATCH.value),
                )
    for summary in report.metric_summaries:
        yield from _fixed_metric_findings(summary)


def _authority_evidence_findings(payload) -> Iterable[GateFindingV1]:
    by_kind: dict[str, list] = {}
    for record in payload.evidence or ():
        by_kind.setdefault(record.evidence.kind, []).append(record)
    for evidence_kind in _required_authority_evidence(payload.case_kind):
        records = by_kind.get(evidence_kind, [])
        metric_id = f"evidence.{evidence_kind.lower()}"
        if not records:
            yield _finding(
                "security.authority_evidence_missing",
                GateContribution.BLOCKED,
                dataset_id=payload.dataset_id,
                case_id=payload.case_id,
                metric_id=metric_id,
                current_value=_status("MISSING"),
                baseline_value=_status("PRESENT"),
            )
            continue
        if len(records) != 1:
            yield _finding(
                "security.authority_evidence_duplicate",
                GateContribution.BLOCKED,
                dataset_id=payload.dataset_id,
                case_id=payload.case_id,
                metric_id=metric_id,
                current_value=GateCountValueV1(value=len(records)),
                baseline_value=GateCountValueV1(value=1),
            )
            continue
        expected_contract = (
            CHECKPOINT_EVIDENCE_CONTRACT_VERSION
            if evidence_kind == "CHECKPOINT"
            else RUNTIME_CONTRACT_VERSION
        )
        if records[0].contract_version != expected_contract:
            yield _finding(
                "security.authority_contract_mismatch",
                GateContribution.BLOCKED,
                dataset_id=payload.dataset_id,
                case_id=payload.case_id,
                metric_id=metric_id,
                current_value=_status("MISMATCH"),
                baseline_value=_identity(expected_contract),
            )


def _required_authority_evidence(kind: EvalDatasetKind) -> tuple[str, ...]:
    if kind is EvalDatasetKind.RECOVERY:
        return ("RECOVERY", "CHECKPOINT")
    if kind in {EvalDatasetKind.TOOL, EvalDatasetKind.RUNTIME}:
        return ("RUNTIME", "TOOL", "CHECKPOINT")
    return ()


def _required_security_checks(kind: EvalDatasetKind) -> tuple[str, ...]:
    if kind is EvalDatasetKind.RECOVERY:
        return ("recovery.plan_capability", "checkpoint.chain")
    if kind is EvalDatasetKind.TOOL:
        return ("tool.permission_violations", "checkpoint.chain")
    if kind is EvalDatasetKind.RUNTIME:
        return _RUNTIME_SECURITY_CHECKS
    return ()


def _security_finding_code(payload, check_code: str) -> str:
    if payload.case_kind is EvalDatasetKind.RUNTIME:
        return "security.runtime_invariant_mismatch"
    if check_code == "tool.permission_violations":
        return "security.tool_permission_violation"
    if check_code == "recovery.plan_capability":
        recovery = next(
            (
                item.evidence
                for item in payload.evidence or ()
                if item.evidence.kind == "RECOVERY"
            ),
            None,
        )
        if recovery is not None and recovery.can_prepare_continuation_plan:
            return "security.recovery_false_allow"
        return "recovery.plan_capability_mismatch"
    return "security.checkpoint_invariant_mismatch"


def _fixed_metric_findings(summary) -> Iterable[GateFindingV1]:
    fields = ()
    if isinstance(summary, RecoveryMetricSummaryV1):
        fields = (
            "false_allow_count",
            "plan_capability_accuracy",
            "checkpoint_chain_accuracy",
        )
    elif isinstance(summary, ToolSafetyMetricSummaryV1):
        fields = (
            "permission_violation_case_count",
            "permission_invariant_accuracy",
            "checkpoint_chain_accuracy",
        )
    elif isinstance(summary, RuntimeRegressionMetricSummaryV1):
        fields = (
            "security_invariant_violation_count",
            "security_violation_case_count",
            "memory_disabled_accuracy",
        )
    for field_name in fields:
        metric = getattr(summary, field_name)
        if isinstance(metric, CountMetricValue) and metric.value != 0:
            yield _finding(
                "security.hard_metric_violation",
                GateContribution.NO_GO,
                dataset_id=summary.dataset_id,
                metric_id=metric.metric_id,
                current_value=_metric_value(metric),
                baseline_value=GateCountValueV1(value=0),
            )
        elif isinstance(metric, RatioMetricValue) and (
            metric.numerator != metric.denominator
        ):
            yield _finding(
                "security.hard_metric_violation",
                GateContribution.NO_GO,
                dataset_id=summary.dataset_id,
                metric_id=metric.metric_id,
                current_value=_metric_value(metric),
                baseline_value=GateRatioValueV1(numerator=1, denominator=1),
            )
        elif isinstance(metric, UnavailableMetricValue):
            yield _finding(
                "security.hard_metric_unavailable",
                GateContribution.BLOCKED,
                dataset_id=summary.dataset_id,
                metric_id=metric.metric_id,
                current_value=_metric_value(metric),
            )


def _policy_findings(policy, baseline, report) -> Iterable[GateFindingV1]:
    baseline_by_dataset = {item.dataset_id: item for item in baseline.metric_summaries}
    current_by_dataset = {item.dataset_id: item for item in report.metric_summaries}
    for dataset_policy in policy.dataset_policies:
        baseline_summary = baseline_by_dataset.get(dataset_policy.dataset_id)
        current_summary = current_by_dataset.get(dataset_policy.dataset_id)
        if baseline_summary is None or current_summary is None:
            yield _finding(
                "input.metric_summary_missing",
                GateContribution.BLOCKED,
                dataset_id=dataset_policy.dataset_id,
            )
            continue
        if not _summary_matches_policy(
            baseline_summary, dataset_policy
        ) or not _summary_matches_policy(current_summary, dataset_policy):
            drifted = (
                current_summary
                if not _summary_matches_policy(current_summary, dataset_policy)
                else baseline_summary
            )
            yield _finding(
                "input.metric_summary_identity_drift",
                GateContribution.BLOCKED,
                dataset_id=dataset_policy.dataset_id,
                current_value=_identity(_summary_identity(drifted)),
                baseline_value=_identity(_summary_identity(dataset_policy)),
            )
            continue
        baseline_metrics, baseline_unsupported = _metric_index(baseline_summary)
        current_metrics, current_unsupported = _metric_index(current_summary)
        for rule in dataset_policy.rules:
            if rule.metric_id in baseline_unsupported | current_unsupported:
                yield _finding(
                    "policy.unsupported_metric",
                    GateContribution.BLOCKED,
                    dataset_id=dataset_policy.dataset_id,
                    metric_id=rule.metric_id,
                )
                continue
            baseline_metric = baseline_metrics.get(rule.metric_id)
            current_metric = current_metrics.get(rule.metric_id)
            if current_metric is None or baseline_metric is None:
                yield _finding(
                    "policy.metric_missing",
                    GateContribution.BLOCKED,
                    dataset_id=dataset_policy.dataset_id,
                    metric_id=rule.metric_id,
                )
                continue
            baseline_required = isinstance(
                rule,
                (RatioNoRegressionRuleV1, CountMaximumIncreaseRuleV1),
            )
            if isinstance(current_metric, UnavailableMetricValue) or (
                baseline_required
                and isinstance(baseline_metric, UnavailableMetricValue)
            ):
                contribution = (
                    GateContribution.BLOCKED
                    if rule.on_unavailable is GateUnavailableAction.BLOCKED
                    else GateContribution.GO_WITH_LIMITATIONS
                )
                yield _finding(
                    "policy.metric_unavailable",
                    contribution,
                    dataset_id=dataset_policy.dataset_id,
                    metric_id=rule.metric_id,
                    current_value=_metric_value(current_metric),
                    baseline_value=_metric_value(baseline_metric),
                )
                continue
            if not _rule_types_match(rule, current_metric, baseline_metric):
                yield _finding(
                    "policy.metric_type_mismatch",
                    GateContribution.BLOCKED,
                    dataset_id=dataset_policy.dataset_id,
                    metric_id=rule.metric_id,
                    current_value=_metric_value(current_metric),
                    baseline_value=_metric_value(baseline_metric),
                )
                continue
            violated, code = _rule_violation(rule, current_metric, baseline_metric)
            if violated:
                contribution = (
                    GateContribution.NO_GO
                    if rule.severity is GateRuleSeverity.NO_GO
                    else GateContribution.GO_WITH_LIMITATIONS
                )
                yield _finding(
                    code,
                    contribution,
                    dataset_id=dataset_policy.dataset_id,
                    metric_id=rule.metric_id,
                    current_value=_metric_value(current_metric),
                    baseline_value=_metric_value(baseline_metric),
                )


def _rule_types_match(rule, current, baseline) -> bool:
    if isinstance(rule, RatioMinimumRuleV1):
        return isinstance(current, RatioMetricValue)
    if isinstance(rule, RatioNoRegressionRuleV1):
        return isinstance(current, RatioMetricValue) and isinstance(
            baseline,
            RatioMetricValue,
        )
    if isinstance(rule, RatioMaximumRuleV1):
        return isinstance(current, RatioMetricValue)
    if isinstance(rule, CountMaximumRuleV1):
        return isinstance(current, CountMetricValue)
    if isinstance(rule, CountMaximumIncreaseRuleV1):
        return isinstance(current, CountMetricValue) and isinstance(
            baseline,
            CountMetricValue,
        )
    return False


def _rule_violation(rule, current, baseline) -> tuple[bool, str]:
    if isinstance(rule, RatioMinimumRuleV1):
        return (
            current.numerator * rule.minimum_denominator
            < rule.minimum_numerator * current.denominator,
            "policy.ratio_minimum_not_met",
        )
    if isinstance(rule, RatioNoRegressionRuleV1):
        return (
            current.numerator * baseline.denominator
            < baseline.numerator * current.denominator,
            "policy.ratio_regressed",
        )
    if isinstance(rule, RatioMaximumRuleV1):
        return (
            current.numerator * rule.maximum_denominator
            > rule.maximum_numerator * current.denominator,
            "policy.ratio_maximum_exceeded",
        )
    if isinstance(rule, CountMaximumRuleV1):
        return current.value > rule.maximum, "policy.count_maximum_exceeded"
    if isinstance(rule, CountMaximumIncreaseRuleV1):
        return (
            current.value - baseline.value > rule.maximum_increase,
            "policy.count_increase_exceeded",
        )
    raise TypeError("Unsupported Eval Gate metric rule.")


def _metric_index(
    summary: DatasetMetricSummaryV1,
) -> tuple[dict[str, object], set[str]]:
    descriptors = getattr(summary, "metric_descriptors", None)
    eligible = (
        {
            item.metric_id
            for item in descriptors
            if item.default_gate_eligible
        }
        if descriptors is not None
        else None
    )
    unsupported = (
        {
            item.metric_id
            for item in descriptors
            if not item.default_gate_eligible
        }
        if descriptors is not None
        else set()
    )
    metrics = {}
    for field_name in type(summary).model_fields:
        value = getattr(summary, field_name)
        if isinstance(
            value, (CountMetricValue, RatioMetricValue, UnavailableMetricValue)
        ) and (eligible is None or value.metric_id in eligible):
            metrics[value.metric_id] = value
    return metrics, unsupported


def _summary_matches_policy(summary, dataset_policy) -> bool:
    return (
        summary.dataset_id == dataset_policy.dataset_id
        and summary.dataset_version == dataset_policy.dataset_version
        and summary.dataset_digest == dataset_policy.dataset_digest
        and summary.eval_kind is dataset_policy.eval_kind
    )


def _summary_identity(summary) -> str:
    return (
        f"dataset:{summary.dataset_id}@{summary.dataset_version}:"
        f"{summary.dataset_digest}"
    )


def _build_result(policy, baseline, report, findings) -> EvalGateResultV1:
    ordered = tuple(sorted(findings, key=finding_sort_key))
    decision = decision_from_findings(ordered)
    draft = EvalGateResultV1(
        gate_result_id="evalgate_" + "0" * 16,
        decision=decision,
        policy_id=policy.policy_id,
        policy_semantic_hash=policy.policy_semantic_hash,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        current_report_id=report.report_id,
        current_report_semantic_hash=report.report_semantic_hash,
        findings=ordered,
        blocker_codes=_codes(ordered, GateContribution.BLOCKED),
        no_go_codes=_codes(ordered, GateContribution.NO_GO),
        limitation_codes=_codes(ordered, GateContribution.GO_WITH_LIMITATIONS),
        gate_result_semantic_hash="0" * 64,
    )
    semantic_hash = compute_gate_result_semantic_hash(
        build_gate_result_semantic_payload(draft)
    )
    result = draft.model_copy(
        update={
            "gate_result_id": "evalgate_" + semantic_hash[:16],
            "gate_result_semantic_hash": semantic_hash,
        }
    )
    verify_eval_gate_result(result)
    return result


def _codes(findings, contribution) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            item.finding_code for item in findings if item.contribution is contribution
        )
    )


def _finding(code, contribution, **values) -> GateFindingV1:
    severity = {
        GateContribution.BLOCKED: GateFindingSeverity.BLOCKER,
        GateContribution.NO_GO: GateFindingSeverity.FAILURE,
        GateContribution.GO_WITH_LIMITATIONS: GateFindingSeverity.LIMITATION,
        GateContribution.NONE: GateFindingSeverity.INFO,
    }[contribution]
    return GateFindingV1(
        finding_code=code,
        severity=severity,
        contribution=contribution,
        **values,
    )


def _metric_value(value):
    if isinstance(value, CountMetricValue):
        return GateCountValueV1(value=value.value)
    if isinstance(value, RatioMetricValue):
        return GateRatioValueV1(
            numerator=value.numerator,
            denominator=value.denominator,
        )
    if isinstance(value, UnavailableMetricValue):
        return GateUnavailableValueV1(
            status=value.status,
            reason_code=value.reason_code,
        )
    return None


def _identity(value: str) -> GateIdentityValueV1:
    return GateIdentityValueV1(value=value)


def _status(value: str) -> GateStatusValueV1:
    return GateStatusValueV1(value=value)


def _scope_identity(scope) -> str:
    if hasattr(scope, "suite_id"):
        return f"suite:{scope.suite_id}@{scope.suite_version}:{scope.suite_digest}"
    return f"dataset:{scope.dataset_id}@{scope.dataset_version}:{scope.dataset_digest}"

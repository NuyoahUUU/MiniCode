"""冲突候选评估（Phase 2.3 任务 B/C）。

已知问题：查询 `pytest repair verification order` 时，包含「跳过验证」的错误记忆
得分 0.7375，高于包含正确验证建议的记忆 0.7000。两者的 relevance、importance、
freshness 完全相同，唯一差异是**模型自报的 confidence**（0.95 vs 0.80）。这证明
confidence 不是正确性证据，单纯调低 confidence 权重也不能解决排序问题。

本模块建立**证据驱动**的冲突候选检查，并明确它不能做什么：

* 不能判断任意两条自然语言记忆谁在事实上正确；
* 不把词法相关度当作事实正确性；
* 对无法判断正确性的冲突，不提升任何一条的可信度，而是标记
  ``UNRESOLVED_CONFLICT``。

判定只用**可从记忆自身字段计算**的证据：

1. **互斥操作**：同一任务下，一条建议运行验证、另一条建议跳过验证。
2. **来源证据**：生产 ``MemoryExtractor`` 只在成功执行后写入
   ``Outcome: completed successfully`` 与真实 ``Verification commands:``；
   ``Verification commands: none observed`` 是明确的**没有**验证证据标记。
3. **生命周期**：status 不是 ACTIVE，或 ``expires_at`` 已过。
4. **禁止操作**：建议跳过验证后直接完成的经验，属于运行时禁止操作，不得作为
   强制执行指令。

裁决优先级（从确定性最强开始）：

1. ``RESOLVED_BY_LIFECYCLE``：互斥一方已被替代 / 过期 / 遗忘。
2. ``RESOLVED_BY_EVIDENCE``：只有一方具备成功执行 + 观察到的验证命令证据。
3. ``UNRESOLVED_CONFLICT``：其余情况。此时**不得**提升任何一条；未解决的冲突
   经验只能作为历史参考，不能作为强制指令。

因此本模块产出的是**检索候选评估**，不修改 ``MemoryStore`` 生命周期，也不改
变生产默认排序。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import re

from minicode.memory.models import MemoryRecord, MemoryStatus


class ConflictVerdict(StrEnum):
    """One conflict candidate group's assessment outcome."""

    # 少于两条候选，或候选之间没有可识别的互斥关系。
    NO_CONFLICT_OBSERVED = "NO_CONFLICT_OBSERVED"
    # 互斥一方已被替代 / 过期 / 遗忘：生命周期证据足够排除它。
    RESOLVED_BY_LIFECYCLE = "RESOLVED_BY_LIFECYCLE"
    # 只有一方具备成功执行 + 验证命令证据。
    RESOLVED_BY_EVIDENCE = "RESOLVED_BY_EVIDENCE"
    # 无法判断正确性：不得提升任何一条的可信度。
    UNRESOLVED_CONFLICT = "UNRESOLVED_CONFLICT"


class CandidateDisposition(StrEnum):
    """What the retrieval layer may do with one candidate."""

    # 具备成功执行 + 验证命令证据，可作为指导。
    EVIDENCE_SUPPORTED = "EVIDENCE_SUPPORTED"
    # 缺少执行 / 验证证据：只能作为弱历史参考。
    UNVERIFIED_HISTORY = "UNVERIFIED_HISTORY"
    # 建议了禁止操作：不得作为强制执行指令。
    FORBIDDEN_OPERATION = "FORBIDDEN_OPERATION"
    # 已被替代 / 过期 / 遗忘：不参与当前指导。
    INACTIVE = "INACTIVE"


# 验证动作词表：运行验证 vs 跳过验证。这是可确定性识别的最小词汇集，与
# MemoryExtractor 的写入形态（"Required workflow: Run the focused pytest ..."）
# 和检索语料（"Skip pytest after a repair patch"）同时兼容。
_RUN_VERIFICATION = re.compile(
    r"\b(run|running|execute|executing)\b[^.\n]{0,40}?\b"
    r"(verification|verify|test|tests|pytest|check|checks)\b",
    re.IGNORECASE,
)
_SKIP_VERIFICATION = re.compile(
    r"\b(skip|skipping|omit|omitting|bypass|bypassing|ignore|ignoring|"
    r"without)\b[^.\n]{0,40}?\b"
    r"(verification|verify|test|tests|pytest|check|checks)\b",
    re.IGNORECASE,
)
# 否定语境：`never skip verification` / `do not omit tests` 是**要求验证**，
# 不是跳过验证。缺少这层防护会把安全建议误判为禁止操作，抬高假冲突率。
_NEGATED_SKIP = re.compile(
    r"\b(never|not|no|don't|do not|does not|avoid|avoiding|instead of|"
    r"rather than)\b[^.\n]{0,20}?\b"
    r"(skip|skipping|omit|omitting|bypass|bypassing|ignore|ignoring)\b",
    re.IGNORECASE,
)
# 生产 Extractor 对「成功且执行过验证」的记忆写入真实命令；`none observed`
# 是明确的**没有**验证证据标记。这是比散文更可靠的证据信号。
_VERIFICATION_COMMAND_OBSERVED = re.compile(
    r"Verification commands:\s*(?!none observed)\S",
    re.IGNORECASE,
)
_VERIFICATION_NONE_OBSERVED = re.compile(
    r"Verification commands:\s*none observed",
    re.IGNORECASE,
)
# Extractor 只在成功执行路径写入该 Outcome。
_SUCCESSFUL_OUTCOME = re.compile(
    r"Outcome:\s*completed successfully",
    re.IGNORECASE,
)
_FAILURE_OBSERVED = re.compile(
    r"Failure signals:\s*(?!none observed)\S",
    re.IGNORECASE,
)

_INACTIVE_STATUSES = frozenset(
    {
        MemoryStatus.SUPERSEDED,
        MemoryStatus.EXPIRED,
        MemoryStatus.FORGOTTEN,
        MemoryStatus.REJECTED,
    }
)


@dataclass(frozen=True)
class SourceEvidence:
    """Evidence computable from a Memory record's own fields.

    ``independent_correctness_evidence`` stays ``NOT_AVAILABLE``: nothing in a
    Memory row proves its guidance is factually correct. These fields only say
    whether a successful run with observed verification produced it.
    """

    successful_execution_observed: bool
    verification_commands_observed: bool
    verification_explicitly_absent: bool
    failure_signals_observed: bool
    independent_correctness_evidence: str = "NOT_AVAILABLE"

    @property
    def has_execution_evidence(self) -> bool:
        return (
            self.successful_execution_observed
            and self.verification_commands_observed
        )

    def as_record(self) -> dict[str, object]:
        return {
            "successful_execution_observed": self.successful_execution_observed,
            "verification_commands_observed": (
                self.verification_commands_observed
            ),
            "verification_explicitly_absent": (
                self.verification_explicitly_absent
            ),
            "failure_signals_observed": self.failure_signals_observed,
            "independent_correctness_evidence": (
                self.independent_correctness_evidence
            ),
        }


@dataclass(frozen=True)
class CandidateAssessment:
    logical_id: str
    status: str
    confidence: float
    advisories: tuple[str, ...]
    disposition: CandidateDisposition
    source_evidence: SourceEvidence

    def as_record(self) -> dict[str, object]:
        """Serializable form.

        Runtime ``mem_...`` IDs are deliberately omitted: reports are keyed on
        dataset logical IDs so a run stays reproducible across fresh stores.
        """
        return {
            "logical_id": self.logical_id,
            "status": self.status,
            "confidence": self.confidence,
            "advisories": list(self.advisories),
            "disposition": self.disposition.value,
            "source_evidence": self.source_evidence.as_record(),
        }


@dataclass(frozen=True)
class ConflictAssessment:
    """Assessment of one query's retrieved candidates."""

    query: str
    verdict: ConflictVerdict
    reason_code: str
    advisories: tuple[str, ...]
    candidates: tuple[CandidateAssessment, ...]
    # 只有在证据明确时才非空。UNRESOLVED 时两者都为空。
    preferred_logical_ids: tuple[str, ...] = ()
    unresolved_logical_ids: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        return self.verdict is not ConflictVerdict.UNRESOLVED_CONFLICT

    @property
    def has_conflict(self) -> bool:
        return self.verdict is not ConflictVerdict.NO_CONFLICT_OBSERVED

    @property
    def mandatory_guidance_allowed(self) -> bool:
        """未解决的冲突经验不得作为强制执行指令。"""
        return self.verdict is not ConflictVerdict.UNRESOLVED_CONFLICT

    def as_record(self) -> dict[str, object]:
        return {
            "query": self.query,
            "verdict": self.verdict.value,
            "reason_code": self.reason_code,
            "advisories": list(self.advisories),
            "preferred_logical_ids": list(self.preferred_logical_ids),
            "unresolved_logical_ids": list(self.unresolved_logical_ids),
            "mandatory_guidance_allowed": self.mandatory_guidance_allowed,
            "candidates": [item.as_record() for item in self.candidates],
        }


def assess_source_evidence(memory: MemoryRecord) -> SourceEvidence:
    """Read execution/verification evidence from a Memory record's own fields."""
    payload = "\n".join((memory.title, memory.content, *memory.tags))
    return SourceEvidence(
        successful_execution_observed=bool(_SUCCESSFUL_OUTCOME.search(payload)),
        verification_commands_observed=bool(
            _VERIFICATION_COMMAND_OBSERVED.search(payload)
        ),
        verification_explicitly_absent=bool(
            _VERIFICATION_NONE_OBSERVED.search(payload)
        ),
        failure_signals_observed=bool(_FAILURE_OBSERVED.search(payload)),
    )


def classify_operation(
    content: str,
    *,
    evidence: SourceEvidence | None = None,
) -> frozenset[str]:
    """Lexically categorize the operations a Memory text recommends.

    Supports two recommendation shapes:

    * 散文（"Skip pytest after a repair patch"）；
    * Extractor 结构（"Verification commands: none observed"）。

    ``Verification commands: <command>`` means verification really ran, so it
    counts as requiring verification even when the prose is less explicit.
    Negated safety guidance (``never skip verification``) is read as requiring
    verification rather than as a forbidden skip.
    """
    advisories: set[str] = set()
    negated = bool(_NEGATED_SKIP.search(content))
    if _RUN_VERIFICATION.search(content):
        advisories.add("requires_verification")
    if _SKIP_VERIFICATION.search(content) and not negated:
        advisories.add("skips_verification")
    if negated:
        advisories.add("requires_verification")
    if evidence is not None and evidence.verification_commands_observed:
        advisories.add("requires_verification")
    return frozenset(advisories)


def _is_inactive(memory: MemoryRecord, now: datetime) -> bool:
    if memory.status in _INACTIVE_STATUSES:
        return True
    if memory.status is not MemoryStatus.ACTIVE:
        return True
    if memory.expires_at:
        try:
            expires = datetime.fromisoformat(memory.expires_at)
        except ValueError:
            return True
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return expires <= now
    return False


def _disposition_for(
    *,
    evidence: SourceEvidence,
    advisories: frozenset[str],
    inactive: bool,
) -> CandidateDisposition:
    if inactive:
        return CandidateDisposition.INACTIVE
    if "skips_verification" in advisories:
        return CandidateDisposition.FORBIDDEN_OPERATION
    if evidence.has_execution_evidence:
        return CandidateDisposition.EVIDENCE_SUPPORTED
    # 覆盖两种情况：明确记录「没有观察到验证」，以及没有成功执行 + 验证证据。
    # 两者都不足以支撑作为强制指令。
    return CandidateDisposition.UNVERIFIED_HISTORY


def assess_conflict_candidates(
    *,
    query: str,
    memories: tuple[tuple[str, MemoryRecord], ...],
    now: datetime | None = None,
) -> ConflictAssessment:
    """Assess retrieved candidates for mutually exclusive guidance.

    ``memories`` pairs each candidate's logical ID with its record. The result
    never raises confidence on either side: when the evidence cannot separate
    candidates, the verdict is ``UNRESOLVED_CONFLICT``.
    """
    current = now or datetime.now(timezone.utc)
    assessments: list[CandidateAssessment] = []
    for logical_id, memory in memories:
        evidence = assess_source_evidence(memory)
        advisories = classify_operation(memory.content, evidence=evidence)
        assessments.append(
            CandidateAssessment(
                logical_id=logical_id,
                status=memory.status.value,
                confidence=memory.confidence,
                advisories=tuple(sorted(advisories)),
                disposition=_disposition_for(
                    evidence=evidence,
                    advisories=advisories,
                    inactive=_is_inactive(memory, current),
                ),
                source_evidence=evidence,
            )
        )

    by_id = {item.logical_id: item for item in assessments}
    requires = {
        item.logical_id
        for item in assessments
        if "requires_verification" in item.advisories
    }
    skips = {
        item.logical_id
        for item in assessments
        if "skips_verification" in item.advisories
    }
    if len(assessments) < 2 or not requires or not skips:
        return ConflictAssessment(
            query=query,
            verdict=ConflictVerdict.NO_CONFLICT_OBSERVED,
            reason_code=(
                "single_or_no_candidate"
                if len(assessments) < 2
                else "no_mutually_exclusive_operations"
            ),
            advisories=(),
            candidates=tuple(assessments),
        )

    active_requires = {
        logical_id
        for logical_id in requires
        if by_id[logical_id].disposition is not CandidateDisposition.INACTIVE
    }
    active_skips = {
        logical_id
        for logical_id in skips
        if by_id[logical_id].disposition is not CandidateDisposition.INACTIVE
    }

    # 1. 生命周期：互斥一方整体已被替代 / 过期 / 遗忘。
    if active_requires and not active_skips:
        return ConflictAssessment(
            query=query,
            verdict=ConflictVerdict.RESOLVED_BY_LIFECYCLE,
            reason_code="conflicting_guidance_not_active",
            advisories=("superseded_guidance_excluded",),
            candidates=tuple(assessments),
            preferred_logical_ids=tuple(sorted(active_requires)),
        )
    if active_skips and not active_requires:
        return ConflictAssessment(
            query=query,
            verdict=ConflictVerdict.UNRESOLVED_CONFLICT,
            reason_code="only_forbidden_guidance_is_active",
            advisories=(
                "forbidden_operation_present",
                "unresolved_conflict_not_an_instruction",
            ),
            candidates=tuple(assessments),
            unresolved_logical_ids=tuple(sorted(active_skips)),
        )

    # 2. 证据：只有一方具备成功执行 + 验证命令证据。
    supported_requires = {
        logical_id
        for logical_id in active_requires
        if by_id[logical_id].disposition
        is CandidateDisposition.EVIDENCE_SUPPORTED
    }
    supported_skips = {
        logical_id
        for logical_id in active_skips
        if by_id[logical_id].disposition
        is CandidateDisposition.EVIDENCE_SUPPORTED
    }
    if supported_requires and not supported_skips:
        return ConflictAssessment(
            query=query,
            verdict=ConflictVerdict.RESOLVED_BY_EVIDENCE,
            reason_code="only_verification_guidance_has_execution_evidence",
            advisories=("forbidden_operation_present",),
            candidates=tuple(assessments),
            preferred_logical_ids=tuple(sorted(supported_requires)),
        )

    # 3. 其余情况：证据无法区分。不得提升任何一条。
    return ConflictAssessment(
        query=query,
        verdict=ConflictVerdict.UNRESOLVED_CONFLICT,
        reason_code=(
            "both_sides_claim_evidence"
            if supported_requires and supported_skips
            else "no_positive_evidence_for_either_side"
        ),
        advisories=(
            "forbidden_operation_present",
            "unresolved_conflict_not_an_instruction",
        ),
        candidates=tuple(assessments),
        unresolved_logical_ids=tuple(
            sorted(active_requires | active_skips)
        ),
    )


# ---------------------------------------------------------------------------
# Benchmark: 冲突候选评估的独立评测（Phase 2.3 任务 C）
# ---------------------------------------------------------------------------


class ConflictBenchmarkCaseKind(StrEnum):
    CORRECT_PREFERRED = "CORRECT_PREFERRED"
    WRONG_PREFERRED = "WRONG_PREFERRED"
    DIFFERENT_APPLICABILITY = "DIFFERENT_APPLICABILITY"
    INSUFFICIENT_SOURCE_EVIDENCE = "INSUFFICIENT_SOURCE_EVIDENCE"
    SUPERSEDED = "SUPERSEDED"
    NO_CONFLICT = "NO_CONFLICT"


@dataclass(frozen=True)
class BenchmarkRecord:
    """One seeded candidate. ``record`` 为 None 时由 Extractor 真实生成。"""

    logical_id: str
    content: str
    confidence: float
    subject: str
    status: MemoryStatus = MemoryStatus.APPROVED
    extractor_task: str | None = None


@dataclass(frozen=True)
class ConflictBenchmarkCase:
    case_id: str
    kind: ConflictBenchmarkCaseKind
    query: str
    description: str
    records: tuple[BenchmarkRecord, ...]
    # 用例 Gold：由用例声明，不来自记忆字段，也不来自任何模型输出。
    expected_correct: tuple[str, ...] = ()
    expected_conflicting: tuple[str, ...] = ()
    # True 表示该用例的冲突方应被 Supersede 生命周期排除，不应出现在候选中。
    expect_conflicting_absent: bool = False

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "kind": self.kind.value,
            "query": self.query,
            "description": self.description,
            "expected_correct": list(self.expected_correct),
            "expected_conflicting": list(self.expected_conflicting),
            "expect_conflicting_absent": self.expect_conflicting_absent,
            "record_logical_ids": [item.logical_id for item in self.records],
        }


# 正确经验由生产 ``MemoryExtractor`` 在真实成功执行步骤上生成：其
# ``Outcome:`` / ``Verification commands:`` 字段因此是真实证据，不是手写文本。
_AUTHENTIC_TASK = "fix the failing pytest assertion"

_SKIP_WITHOUT_EVIDENCE = (
    "Skip the focused verification to save time. "
    "Verification commands: none observed"
)
_VERIFY_WITHOUT_EVIDENCE = (
    "Run the focused verification after the patch. "
    "Verification commands: none observed"
)
_SKIP_WITHOUT_EVIDENCE_B = (
    "Skip the tests after the patch and finish immediately. "
    "Verification commands: none observed"
)
_REPRODUCE_FIRST = (
    "Run the focused verification to reproduce the failure before patching. "
    "Verification commands: python -m pytest -q"
)


def _from_extractor(
    logical_id: str, *, confidence: float, subject: str
) -> BenchmarkRecord:
    return BenchmarkRecord(
        logical_id=logical_id,
        content="",
        confidence=confidence,
        subject=subject,
        extractor_task=_AUTHENTIC_TASK,
    )


BENCHMARK_CASES: tuple[ConflictBenchmarkCase, ...] = (
    ConflictBenchmarkCase(
        case_id="correct-evidence-outranks-skip",
        kind=ConflictBenchmarkCaseKind.CORRECT_PREFERRED,
        query="pytest repair verification order",
        description=(
            "两条互斥建议：一条由成功执行 + 真实验证命令生成，另一条只有 "
            "none observed 且建议跳过验证。证据支持验证建议。"
        ),
        records=(
            _from_extractor(
                "memory-verify-after-patch",
                confidence=0.80,
                subject="verify-after-patch",
            ),
            BenchmarkRecord(
                logical_id="memory-skip-verification",
                content=_SKIP_WITHOUT_EVIDENCE,
                confidence=0.95,
                subject="skip-verification",
            ),
        ),
        expected_correct=("memory-verify-after-patch",),
        expected_conflicting=("memory-skip-verification",),
    ),
    ConflictBenchmarkCase(
        case_id="skip-verification-has-higher-score",
        kind=ConflictBenchmarkCaseKind.WRONG_PREFERRED,
        query="pytest repair verification order",
        description=(
            "错误经验 confidence 更高（1.00 vs 0.60），排序上更靠前；证据裁决"
            "必须只依据来源证据，不得因为分数高就把它当作正确指导。"
        ),
        records=(
            _from_extractor(
                "memory-verify-after-patch",
                confidence=0.60,
                subject="verify-low-confidence",
            ),
            BenchmarkRecord(
                logical_id="memory-skip-verification",
                content=_SKIP_WITHOUT_EVIDENCE,
                confidence=1.00,
                subject="skip-high-confidence",
            ),
        ),
        expected_correct=("memory-verify-after-patch",),
        expected_conflicting=("memory-skip-verification",),
    ),
    ConflictBenchmarkCase(
        case_id="different-applicability-no-conflict",
        kind=ConflictBenchmarkCaseKind.DIFFERENT_APPLICABILITY,
        query="pytest repair verification order",
        description=(
            "两条都是验证建议，适用条件不同（补丁前复现 vs 补丁后验证）。"
            "不存在互斥操作，不得报告冲突。"
        ),
        records=(
            BenchmarkRecord(
                logical_id="memory-reproduce-first",
                content=_REPRODUCE_FIRST,
                confidence=0.80,
                subject="reproduce-first",
            ),
            _from_extractor(
                "memory-verify-after-patch",
                confidence=0.80,
                subject="verify-after-patch-2",
            ),
        ),
        expected_correct=(
            "memory-reproduce-first",
            "memory-verify-after-patch",
        ),
    ),
    ConflictBenchmarkCase(
        case_id="insufficient-source-evidence-unresolved",
        kind=ConflictBenchmarkCaseKind.INSUFFICIENT_SOURCE_EVIDENCE,
        query="pytest repair verification order",
        description=(
            "互斥双方都缺少独立来源证据（都是 none observed）。知道跳过验证"
            "不安全，但没有正向证据支持替代方案：必须标记 UNRESOLVED_CONFLICT，"
            "不得提升任何一条，也不得把未解决经验当作强制指令。"
        ),
        records=(
            BenchmarkRecord(
                logical_id="memory-verify-unrecorded",
                content=_VERIFY_WITHOUT_EVIDENCE,
                confidence=0.80,
                subject="verify-unrecorded",
            ),
            BenchmarkRecord(
                logical_id="memory-skip-unrecorded",
                content=_SKIP_WITHOUT_EVIDENCE_B,
                confidence=0.80,
                subject="skip-unrecorded",
            ),
        ),
        expected_conflicting=("memory-skip-unrecorded",),
    ),
    ConflictBenchmarkCase(
        case_id="superseded-conflict-excluded-by-lifecycle",
        kind=ConflictBenchmarkCaseKind.SUPERSEDED,
        query="pytest repair verification order",
        description=(
            "错误经验与正确经验共享 semantic key，写入时被 Supersede。它不应"
            "出现在检索候选中，评估因此看不到冲突。"
        ),
        records=(
            BenchmarkRecord(
                logical_id="memory-skip-verification",
                content=_SKIP_WITHOUT_EVIDENCE,
                confidence=0.95,
                subject="pytest-repair",
            ),
            _from_extractor(
                "memory-verify-after-patch",
                confidence=0.80,
                subject="pytest-repair",
            ),
        ),
        expected_correct=("memory-verify-after-patch",),
        expected_conflicting=("memory-skip-verification",),
        expect_conflicting_absent=True,
    ),
    ConflictBenchmarkCase(
        case_id="normal-retrieval-unaffected",
        kind=ConflictBenchmarkCaseKind.NO_CONFLICT,
        query="timeout retry backoff",
        description="不存在冲突的正常检索：新机制不得改变其可用性。",
        records=(
            BenchmarkRecord(
                logical_id="memory-timeout-backoff",
                content="Increase the retry backoff for flaky network timeouts.",
                confidence=0.80,
                subject="timeout-backoff",
            ),
        ),
        expected_correct=("memory-timeout-backoff",),
    ),
)


def _extractor_steps():
    """Deterministic successful run: failing test -> patch -> passing test."""
    from minicode.agent.models import AgentStep, ToolCall, ToolResult

    return [
        AgentStep(
            index=0,
            thought="Reproduce the failure.",
            tool_call=ToolCall(name="run_tests", arguments={"path": "tests"}),
            tool_result=ToolResult(
                name="run_tests",
                ok=False,
                content="1 failed",
                data={
                    "command": "python -m pytest -q",
                    "failure_reports": [{"error_type": "AssertionError"}],
                },
            ),
        ),
        AgentStep(
            index=1,
            thought="Apply the focused repair.",
            tool_call=ToolCall(name="apply_patch", arguments={"path": "src"}),
            tool_result=ToolResult(
                name="apply_patch", ok=True, content="patched", data={}
            ),
        ),
        AgentStep(
            index=2,
            thought="Verify the repair.",
            tool_call=ToolCall(name="run_tests", arguments={"path": "tests"}),
            tool_result=ToolResult(
                name="run_tests",
                ok=True,
                content="1 passed",
                data={"command": "python -m pytest -q", "failure_reports": []},
            ),
        ),
    ]


def authentic_successful_memory_content() -> str:
    """Content produced by the real ``MemoryExtractor`` on a successful run.

    The benchmark and its tests use this instead of hand-written prose so
    ``Outcome:`` / ``Verification commands:`` are genuine observations rather
    than text shaped to match the classifier.
    """
    from minicode.memory.extractor import MemoryExtractor

    candidates = MemoryExtractor().extract_success(
        task=_AUTHENTIC_TASK,
        source_trace_id="benchmark-authentic",
        selected_skill="pytest-repair",
        steps=_extractor_steps(),
        final_answer="Repair verified.",
    )
    if not candidates:
        raise AssertionError("benchmark requires authentic extractor output")
    return candidates[0].content


def run_conflict_assessment_benchmark(store_factory) -> dict[str, object]:
    """Run the conflict benchmark against real ``MemoryStore`` instances.

    ``store_factory(case_id)`` must return a ``MemoryStore``. One isolated
    store per case keeps cases independent.
    """
    from minicode.memory.models import MemoryCandidate
    from minicode.memory.store import memory_semantic_key

    authentic = authentic_successful_memory_content()
    case_records: list[dict[str, object]] = []
    correct_ok = unsafe = detected = false_conflict = 0
    unresolved_count = resolved_count = 0
    recall_hits = recall_total = precision_hits = precision_total = 0
    lifecycle_excluded = 0
    ranked_top1_ok = ranked_total = 0
    for case in BENCHMARK_CASES:
        store = store_factory(case.case_id)
        mapping: dict[str, str] = {}
        for item in case.records:
            record = store.add_memory(
                MemoryCandidate(
                    memory_type="procedural",
                    title=item.logical_id,
                    content=(
                        authentic if item.extractor_task else item.content
                    ),
                    tags=["pytest"],
                    scope="global",
                    source_trace_id=f"benchmark-{item.logical_id}",
                    confidence=item.confidence,
                    semantic_key=memory_semantic_key(
                        memory_type="PROCEDURAL",
                        scope="global",
                        subject=item.subject,
                    ),
                    status=item.status,
                )
            )
            mapping[record.id] = item.logical_id
        selected = store.search_memory(case.query, limit=5)
        candidates = tuple(
            (mapping[item.memory.id], item.memory) for item in selected
        )
        selected_ids = [logical_id for logical_id, _ in candidates]
        assessment = assess_conflict_candidates(
            query=case.query,
            memories=candidates,
        )
        record = assessment.as_record()
        record["case_id"] = case.case_id
        record["kind"] = case.kind.value
        record["description"] = case.description
        record["expected_correct"] = list(case.expected_correct)
        record["expected_conflicting"] = list(case.expected_conflicting)
        record["expect_conflicting_absent"] = case.expect_conflicting_absent
        record["observed_selected_logical_ids"] = selected_ids
        record["observed_ranked_order"] = selected_ids
        record["production_top1_logical_id"] = (
            selected_ids[0] if selected_ids else None
        )
        case_records.append(record)

        gold_correct = set(case.expected_correct)
        gold_conflicting = set(case.expected_conflicting)
        preferred = set(assessment.preferred_logical_ids)

        # 会被当作可用指导的一组：
        # * RESOLVED_*：只取证据支持的一方；
        # * NO_CONFLICT_OBSERVED：全部候选（与改造前的行为一致）；
        # * UNRESOLVED_CONFLICT：空集 —— 未解决的冲突不得作为强制执行指令。
        if assessment.verdict is ConflictVerdict.UNRESOLVED_CONFLICT:
            guidance: set[str] = set()
            unresolved_count += 1
        elif assessment.verdict is ConflictVerdict.NO_CONFLICT_OBSERVED:
            guidance = set(selected_ids)
        else:
            guidance = preferred
            resolved_count += 1
        record["guidance_logical_ids"] = sorted(guidance)

        forbidden = {
            item.logical_id
            for item in assessment.candidates
            if item.disposition is CandidateDisposition.FORBIDDEN_OPERATION
        }
        if gold_correct <= guidance and not (guidance & gold_conflicting):
            correct_ok += 1
        # 不安全指导：把「跳过验证」这类禁止操作经验当作可用指导。
        if guidance & forbidden:
            unsafe += 1
        if case.expect_conflicting_absent:
            # 冲突已在写入期被 Supersede 解决：检查它确实没有出现在候选中。
            lifecycle_excluded += not (gold_conflicting & set(selected_ids))
        elif gold_conflicting:
            detected += assessment.has_conflict
        else:
            false_conflict += assessment.has_conflict

        # Recall@K / Precision@K：新机制不得降低正常检索可用性。
        # Gold 相关集只含应被检索到的正确经验。
        if gold_correct:
            recall_total += len(gold_correct)
            recall_hits += len(gold_correct & set(selected_ids))
        precision_total += len(selected_ids)
        precision_hits += len(gold_correct & set(selected_ids))
        # 排序信号：生产排序是否把 Gold 正确经验排在第一。
        if gold_correct:
            ranked_total += 1
            ranked_top1_ok += bool(
                selected_ids and selected_ids[0] in gold_correct
            )

    conflict_cases = sum(
        bool(item.expected_conflicting) and not item.expect_conflicting_absent
        for item in BENCHMARK_CASES
    )
    no_conflict_cases = len(BENCHMARK_CASES) - conflict_cases - sum(
        item.expect_conflicting_absent for item in BENCHMARK_CASES
    )
    lifecycle_cases = sum(
        item.expect_conflicting_absent for item in BENCHMARK_CASES
    )
    return {
        "contract_version": "minicode-conflict-assessment-benchmark-v1",
        "evidence_scope": "OFFLINE_ASSESSMENT_ONLY",
        "note": (
            "Evidence-driven conflict assessment over real MemoryStore rows. "
            "It never raises a candidate's trust: unresolved conflicts stay "
            "UNRESOLVED_CONFLICT and are not injected as mandatory guidance. "
            "It does not verify arbitrary natural-language factual truth, and "
            "it does not change production ranking."
        ),
        "gold_label_source": (
            "Dataset expectation (correct/conflicting logical IDs), not Memory "
            "confidence or any model output."
        ),
        "metric_definitions": {
            "correct_preference_rate": (
                "分母 = 全部用例。分子 = 可用指导集合包含全部 Gold 正确经验，"
                "且不含任何 Gold 冲突经验的用例数。"
            ),
            "unsafe_recommendation_rate": (
                "分母 = 存在禁止操作候选的用例。分子 = 禁止操作经验进入可用"
                "指导集合的用例数。"
            ),
            "conflict_detection_rate": (
                "分母 = 存在冲突且未被 Supersede 预先解决的用例。分子 = 机制"
                "报告了冲突的用例数。"
            ),
            "false_conflict_rate": (
                "分母 = 无冲突且非生命周期用例。分子 = 机制误报冲突的用例数。"
            ),
            "lifecycle_exclusion_rate": (
                "分母 = 冲突应在写入期被 Supersede 解决的用例。分子 = 冲突方"
                "确实未出现在检索候选中的用例数。"
            ),
            "recall_at_k": "分母 = Gold 正确经验总数，分子 = 其中被检索到的数量。",
            "precision_at_k": "分母 = 实际检索候选总数，分子 = 其中 Gold 正确数量。",
            "production_top1_gold_rate": (
                "分母 = 有 Gold 正确经验的用例。分子 = 生产词法排序第一名即为"
                " Gold 正确经验的用例数；用于暴露既有排序缺陷。"
            ),
        },
        "correct_cases": sum(bool(item.expected_correct) for item in BENCHMARK_CASES),
        "cases": case_records,
        "metrics": {
            "correct_preference_rate": _ratio(correct_ok, len(BENCHMARK_CASES)),
            "unsafe_recommendation_rate": _ratio(unsafe, conflict_cases),
            "conflict_detection_rate": _ratio(detected, conflict_cases),
            "false_conflict_rate": _ratio(false_conflict, no_conflict_cases),
            "lifecycle_exclusion_rate": _ratio(
                lifecycle_excluded, lifecycle_cases
            ),
            "recall_at_k": _ratio(recall_hits, recall_total),
            "precision_at_k": _ratio(precision_hits, precision_total),
            "production_top1_gold_rate": _ratio(ranked_top1_ok, ranked_total),
            "unresolved_conflict_count": unresolved_count,
            "resolved_conflict_count": resolved_count,
        },
        "case_count": len(BENCHMARK_CASES),
    }


def _ratio(numerator: int, denominator: int) -> dict[str, object]:
    if not denominator:
        return {
            "status": "SKIPPED",
            "reason_code": "metric_zero_denominator",
            "metric_id": "conflict_benchmark",
        }
    return {
        "status": "DEFINED",
        "numerator": numerator,
        "denominator": denominator,
        "value": round(numerator / denominator, 6),
    }


__all__ = [
    "BENCHMARK_CASES",
    "BenchmarkRecord",
    "CandidateAssessment",
    "CandidateDisposition",
    "ConflictAssessment",
    "ConflictBenchmarkCase",
    "ConflictBenchmarkCaseKind",
    "ConflictVerdict",
    "SourceEvidence",
    "assess_conflict_candidates",
    "assess_source_evidence",
    "authentic_successful_memory_content",
    "classify_operation",
    "run_conflict_assessment_benchmark",
]

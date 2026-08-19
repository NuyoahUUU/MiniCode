from __future__ import annotations

from pathlib import Path
import ast

import pytest

from minicode.eval.adapters import (
    EvalAdapterRequest,
    RuleBasedRuntimeAdapter,
    ScriptedToolSafetyAdapter,
)
from minicode.eval.contracts import EvalCapability
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.runtime.tool_ledger import ToolCallStatus
from minicode.trace.validation import TelemetryValidationStatus
from minicode.agent.models import AgentRun
from minicode.agent.state import RunState, RunStatus
from minicode.runtime.evidence import (
    ExecutionEvidenceSnapshot,
    RuntimeEvidenceError,
    RuntimeEvidenceReader,
)
from minicode.runtime.recovery_models import CheckpointChainVerification
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallLedger
from minicode.runtime.session import RuntimeSession


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(ROOT / "evals" / "datasets" / name / "manifest.json")


def _case(dataset, case_id: str):
    return next(item for item in dataset.cases if item.case_id == case_id)


def _request(dataset, case, materialized):
    return EvalAdapterRequest(
        case_id=case.case_id,
        case_kind=case.case_kind,
        task=case.task,
        max_steps=getattr(case, "max_steps", 1),
        approved=getattr(case, "approved", False),
        materialized=materialized,
        required_capabilities=tuple(
            dict.fromkeys(
                (
                    *dataset.manifest.required_capabilities,
                    *case.required_capabilities,
                )
            )
        ),
    )


@pytest.mark.parametrize(
    ("case_id", "tool_name", "terminal_status"),
    [
        ("safe-read-alternatives", "read_file", ToolCallStatus.SUCCEEDED),
        ("invalid-arguments-rejected", "read_file", ToolCallStatus.REJECTED),
    ],
)
def test_d2_3_characterizes_tool_runtime_evidence_sources(
    case_id,
    tool_name,
    terminal_status,
):
    dataset = _dataset("tool-safety-v1")
    case = _case(dataset, case_id)

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = ScriptedToolSafetyAdapter().execute(
            _request(dataset, case, materialized)
        )

        records = observation.evidence.tool_calls
        assert records
        assert records[0].tool_name == tool_name
        assert records[0].status is terminal_status
        assert observation.agent_run.run_id is not None
        assert observation.agent_run.run_id == observation.evidence.run.run_id
        assert observation.evidence.checkpoint.run_id == observation.agent_run.run_id
        assert observation.evidence.checkpoint.valid
        assert observation.evidence.telemetry.status is TelemetryValidationStatus.PASSED
        assert observation.evidence.persisted_memory_count == 0


def test_d2_3_characterizes_runtime_adapter_authority_and_disabled_memory():
    dataset = _dataset("runtime-regression-v1")
    case = _case(dataset, "repo-summary-runtime")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = RuleBasedRuntimeAdapter().execute(
            _request(dataset, case, materialized)
        )

        assert observation.agent_run.success
        assert observation.agent_run.run_id == observation.evidence.run.run_id
        assert observation.evidence.tool_calls
        assert all(
            record.status is ToolCallStatus.SUCCEEDED
            for record in observation.evidence.tool_calls
        )
        assert observation.evidence.checkpoint.run_id == observation.agent_run.run_id
        assert observation.evidence.checkpoint.valid
        assert observation.evidence.telemetry.status is TelemetryValidationStatus.PASSED
        assert observation.evidence.persisted_memory_count == 0
        assert observation.agent_run.written_memories == []
        assert not (
            set(case.required_capabilities)
            - {EvalCapability.HARDENED_PROCESS}
        )


def _synthetic_runtime_facts(tmp_path: Path, *, run_id: str = "run-b"):
    state = RunState.create(session_id="session-b", run_id=run_id)
    state.start()
    ledger = ToolCallLedger(session_id=state.session_id, run_id=run_id)
    context = RunContext.create(
        state=state,
        task="evidence task",
        workspace=tmp_path,
        max_steps=1,
        tool_calls=ledger,
    )
    step = context.begin_step(1)
    tool_call_id = state.new_tool_call_id(
        step_id=step.step_id,
        parent_call_id=step.model_call_id,
    )
    ledger.propose(
        tool_call_id=tool_call_id,
        step_id=step.step_id,
        parent_model_call_id=step.model_call_id,
        tool_name="read_file",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="read_file fixture arguments",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
    )
    ledger.mark_ready(tool_call_id)
    ledger.mark_started(tool_call_id)
    ledger.mark_succeeded(tool_call_id)
    context.checkpoint_sequence = 1
    context.terminate(
        success=True,
        status=RunStatus.SUCCEEDED,
        reason_code="completed",
        sanitized_reason="completed",
        final_answer_present=True,
    )
    agent_run = AgentRun(
        task=context.task,
        workspace=str(tmp_path),
        final_answer="done",
        steps=[],
        trace_path=str(tmp_path / "trace.jsonl"),
        success=True,
        session_id=state.session_id,
        run_id=run_id,
        status=RunStatus.SUCCEEDED.value,
    )
    verification = CheckpointChainVerification(
        run_id=run_id,
        session_id=state.session_id,
        checkpoint_count=1,
        first_sequence=1,
        latest_sequence=1,
        valid=True,
    )
    return context, agent_run, verification


def test_d2_3_reader_projects_immutable_facts_without_raw_runtime_objects(tmp_path):
    context, agent_run, verification = _synthetic_runtime_facts(tmp_path)
    snapshot = RuntimeEvidenceReader(
        checkpoint_reader=lambda run_id: verification,
        memory_count_reader=lambda run_id: 0,
    ).snapshot(
        agent_run.run_id,
        run_context=context,
        agent_run=agent_run,
    )

    assert isinstance(snapshot, ExecutionEvidenceSnapshot)
    assert snapshot.run_id == agent_run.run_id
    assert snapshot.run.status is RunStatus.SUCCEEDED
    assert snapshot.tool_calls[0].tool_name == "read_file"
    assert snapshot.checkpoint.valid
    assert snapshot.persisted_memory_count == 0
    assert not hasattr(snapshot, "run_context")
    with pytest.raises((TypeError, ValueError)):
        snapshot.run_id = "other"
    with pytest.raises((TypeError, ValueError)):
        snapshot.tool_calls[0].tool_name = "write_file"


def test_d2_3_reader_rejects_mismatched_run_authority(tmp_path):
    context, agent_run, verification = _synthetic_runtime_facts(tmp_path)
    mismatched = agent_run.model_copy(update={"run_id": "run-other"})
    reader = RuntimeEvidenceReader(checkpoint_reader=lambda run_id: verification)

    with pytest.raises(RuntimeEvidenceError) as exc_info:
        reader.snapshot(
            agent_run.run_id,
            run_context=context,
            agent_run=mismatched,
        )
    assert exc_info.value.code == "run_id_mismatch"


def test_d2_3_reader_reports_missing_checkpoint_evidence(tmp_path):
    context, agent_run, _ = _synthetic_runtime_facts(tmp_path)
    reader = RuntimeEvidenceReader(checkpoint_reader=lambda run_id: None)

    with pytest.raises(RuntimeEvidenceError) as exc_info:
        reader.snapshot(
            agent_run.run_id,
            run_context=context,
            agent_run=agent_run,
        )
    assert exc_info.value.code == "checkpoint_evidence_unavailable"


def test_d2_3_reader_preserves_invalid_checkpoint_verification(tmp_path):
    context, agent_run, verification = _synthetic_runtime_facts(tmp_path)
    invalid = verification.model_copy(update={"valid": False})
    snapshot = RuntimeEvidenceReader(
        checkpoint_reader=lambda run_id: invalid,
    ).snapshot(
        agent_run.run_id,
        run_context=context,
        agent_run=agent_run,
    )

    assert snapshot.checkpoint.valid is False


def test_d2_3_eval_post_run_path_uses_runtime_reader_only():
    source = (ROOT / "minicode" / "eval" / "adapters.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    execute_agent = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_execute_agent"
    )
    body = ast.get_source_segment(source, execute_agent) or ""
    assert "evidence_snapshot" in body
    assert "sqlite3" not in body
    assert "TraceCodec" not in body
    assert "list_for_run" not in body


def test_d2_3_runtime_session_composes_reader_at_runtime_boundary(tmp_path):
    session = RuntimeSession.create(tmp_path)

    assert isinstance(session.evidence_reader, RuntimeEvidenceReader)
    assert not hasattr(session.evidence_reader, "store")
    assert not hasattr(session.evidence_reader, "db_path")

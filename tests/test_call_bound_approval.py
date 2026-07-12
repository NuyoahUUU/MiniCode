from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest

from minicode.security.approval import (
    ApprovalBroker,
    ApprovalRequest,
    canonical_arguments_hash,
)
from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM


class _RunTestsOnceLLM(BaseLLM):
    provider_name = "approval-run-tests"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if not steps:
            return LLMResponse(
                thought="run workspace tests",
                tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            )
        return LLMResponse(thought="done", final_answer="test attempt complete")


class _TwoWritesLLM(BaseLLM):
    provider_name = "approval-two-writes"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if len(steps) < 2:
            name = "first.txt" if not steps else "second.txt"
            return LLMResponse(
                thought=f"write {name}",
                tool_call=ToolCall(
                    name="run_command",
                    arguments={"command": f"touch {name}"},
                ),
            )
        return LLMResponse(thought="done", final_answer="writes complete")


class _SensitiveWriteLLM(BaseLLM):
    provider_name = "approval-sensitive-write"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, steps, tools, on_text_delta
        return LLMResponse(
            thought="request a write with a sensitive-looking argument",
            tool_call=ToolCall(
                name="run_command",
                arguments={
                    "command": (
                        "touch marker.txt "
                        "ghp_abcdefghijklmnopqrstuvwxyz1234567890"
                    )
                },
            ),
        )


def _request(
    *,
    now: datetime,
    session_id: str = "sess_one",
    run_id: str = "run_one",
    tool_call_id: str = "tool_one",
    tool_name: str = "run_tests",
    arguments_hash: str | None = None,
) -> ApprovalRequest:
    return ApprovalRequest(
        session_id=session_id,
        run_id=run_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        risk_level="CODE_EXECUTION",
        reason="Workspace pytest code execution requires approval.",
        arguments_summary="path='.'",
        canonical_arguments_hash=(
            arguments_hash
            or canonical_arguments_hash({"path": ".", "args": ["-q"]})
        ),
        requested_execution_policy={
            "isolation": "STRICT",
            "network": "DENY",
        },
        effective_execution_policy={
            "isolation": "HARDENED_PROCESS",
            "network": "INHERIT",
        },
        requested_isolation_level="STRICT",
        effective_isolation_level="HARDENED_PROCESS",
        unavailable_protections=["network_isolation"],
        degraded=True,
        created_at=now,
        expires_at=now + timedelta(minutes=5),
    )


def _consume(broker: ApprovalBroker, grant, request: ApprovalRequest):
    return broker.consume(
        grant,
        session_id=request.session_id,
        run_id=request.run_id,
        tool_call_id=request.tool_call_id,
        tool_name=request.tool_name,
        canonical_arguments_hash=request.canonical_arguments_hash,
        requested_execution_policy=request.requested_execution_policy,
        effective_execution_policy=request.effective_execution_policy,
    )


def test_canonical_arguments_hash_is_stable_across_dict_order():
    first = canonical_arguments_hash(
        {"path": ".", "args": ["-q"], "timeout_seconds": 30}
    )
    second = canonical_arguments_hash(
        {"timeout_seconds": 30, "args": ["-q"], "path": "."}
    )

    assert first == second
    assert len(first) == 64


def test_grant_is_bound_and_consumable_exactly_once():
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    broker = ApprovalBroker(clock=lambda: now)
    request = _request(now=now)
    grant = broker.issue(request)

    first = _consume(broker, grant, request)
    replay = _consume(broker, grant, request)

    assert first.allowed is True
    assert first.reason == "approval_grant_consumed"
    assert replay.allowed is False
    assert replay.reason == "approval_grant_already_consumed"


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("session_id", "sess_other", "approval_session_mismatch"),
        ("run_id", "run_other", "approval_run_mismatch"),
        ("tool_call_id", "tool_other", "approval_tool_call_mismatch"),
        ("tool_name", "run_command", "approval_tool_name_mismatch"),
        (
            "canonical_arguments_hash",
            "f" * 64,
            "approval_arguments_mismatch",
        ),
    ],
)
def test_grant_rejects_identity_and_argument_mismatch(field, value, reason):
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    broker = ApprovalBroker(clock=lambda: now)
    request = _request(now=now)
    grant = broker.issue(request)
    kwargs = {
        "session_id": request.session_id,
        "run_id": request.run_id,
        "tool_call_id": request.tool_call_id,
        "tool_name": request.tool_name,
        "canonical_arguments_hash": request.canonical_arguments_hash,
        "requested_execution_policy": request.requested_execution_policy,
        "effective_execution_policy": request.effective_execution_policy,
    }
    kwargs[field] = value

    result = broker.consume(grant, **kwargs)

    assert result.allowed is False
    assert result.reason == reason


def test_expired_grant_is_rejected():
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    current = [now]
    broker = ApprovalBroker(clock=lambda: current[0])
    request = _request(now=now)
    grant = broker.issue(request)
    current[0] = now + timedelta(minutes=6)

    result = _consume(broker, grant, request)

    assert result.allowed is False
    assert result.reason == "approval_grant_expired"


def test_grant_rejects_effective_policy_change():
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    broker = ApprovalBroker(clock=lambda: now)
    request = _request(now=now)
    grant = broker.issue(request)

    result = broker.consume(
        grant,
        session_id=request.session_id,
        run_id=request.run_id,
        tool_call_id=request.tool_call_id,
        tool_name=request.tool_name,
        canonical_arguments_hash=request.canonical_arguments_hash,
        requested_execution_policy=request.requested_execution_policy,
        effective_execution_policy={"isolation": "NONE", "network": "INHERIT"},
    )

    assert result.allowed is False
    assert result.reason == "approval_effective_policy_mismatch"


def test_each_auto_approved_call_gets_a_distinct_grant():
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    broker = ApprovalBroker(clock=lambda: now)

    first = broker.issue(_request(now=now, tool_call_id="tool_one"))
    second = broker.issue(_request(now=now, tool_call_id="tool_two"))

    assert first.grant_id != second.grant_id
    assert first.scope == second.scope == "single_call"


def test_run_tests_without_approval_never_executes_workspace_code(tmp_path):
    marker = tmp_path / "pytest-executed.txt"
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_side_effect.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('executed')\n"
        "def test_ok(): assert True\n",
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)
    agent.llm = _RunTestsOnceLLM()

    result = agent.run("fix failing pytest", persist_memory=False)

    assert not marker.exists()
    assert not result.success
    assert result.steps[0].tool_result is not None
    assert result.steps[0].tool_result.data["approval_granted"] is False


def test_approved_run_tests_uses_bound_grant_and_reports_degraded_isolation(
    tmp_path,
):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_ok.py").write_text(
        "def test_ok(): assert True\n",
        encoding="utf-8",
    )
    requests: list[ApprovalRequest] = []
    agent = Agent.create(tmp_path)
    agent.llm = _RunTestsOnceLLM()

    result = agent.run(
        "fix failing pytest",
        persist_memory=False,
        approval_callback=lambda request: requests.append(request) or True,
    )

    assert len(requests) == 1
    request = requests[0]
    assert request.session_id == result.session_id
    assert request.run_id == result.run_id
    assert request.tool_call_id == result.steps[0].tool_call_id
    assert request.tool_name == "run_tests"
    assert len(request.canonical_arguments_hash) == 64
    assert request.degraded is True
    tool_result = result.steps[0].tool_result
    assert tool_result is not None and tool_result.ok
    assert tool_result.data["approval_origin"] == "explicit_user"
    assert tool_result.data["isolation_level"] == "HARDENED_PROCESS"
    assert "network_isolation" in tool_result.data["unavailable_protections"]
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        approval_rows = conn.execute(
            """
            SELECT grant_id, session_id, run_id, tool_call_id, tool_name,
                   arguments_hash, outcome, isolation_level, degraded
            FROM approval_events
            ORDER BY created_at
            """
        ).fetchall()
    assert [row[6] for row in approval_rows] == ["granted", "consumed"]
    assert all(row[0] == tool_result.data["approval_grant_id"] for row in approval_rows)
    assert all(row[1] == result.session_id for row in approval_rows)
    assert all(row[2] == result.run_id for row in approval_rows)
    assert all(row[3] == result.steps[0].tool_call_id for row in approval_rows)
    assert all(row[4] == "run_tests" for row in approval_rows)
    assert all(len(row[5]) == 64 for row in approval_rows)
    assert all(row[7] == "HARDENED_PROCESS" for row in approval_rows)
    assert all(row[8] == 1 for row in approval_rows)


def test_auto_approval_issues_distinct_bound_grants_per_tool_call(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = _TwoWritesLLM()

    result = agent.run(
        "run command touch files",
        persist_memory=False,
        approved=True,
    )

    assert (tmp_path / "first.txt").exists()
    assert (tmp_path / "second.txt").exists()
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    grants = [event for event in events if event["event"] == "approval_granted"]
    permits = [
        event for event in events if event["event"] == "execution_permit_issued"
    ]
    assert len(grants) == 2
    assert len(permits) == 2
    assert len({event["payload"]["grant_id"] for event in grants}) == 2
    assert len({event["payload"]["permit_id"] for event in permits}) == 2
    assert {
        event["payload"]["approval_origin"] for event in grants
    } == {"cli_auto_yes"}
    assert {
        event["payload"]["approval_origin"] for event in permits
    } == {"cli_auto_yes"}
    assert {
        event["payload"]["tool_call_id"] for event in grants
    } == {step.tool_call_id for step in result.steps}
    assert {
        event["payload"]["tool_call_id"] for event in permits
    } == {step.tool_call_id for step in result.steps}


def test_approval_callback_receives_redacted_arguments_summary(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = _SensitiveWriteLLM()
    requests: list[ApprovalRequest] = []

    agent.run(
        "run command touch files",
        persist_memory=False,
        approval_callback=lambda request: requests.append(request) or False,
    )

    assert requests
    assert all(
        "ghp_abcdefghijklmnopqrstuvwxyz1234567890"
        not in request.arguments_summary
        for request in requests
    )
    assert all(
        "[REDACTED:github_token]" in request.arguments_summary
        for request in requests
    )
    assert not (tmp_path / "marker.txt").exists()

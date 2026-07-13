from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel

from minicode.context.artifact_store import ArtifactStore
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.security.policy import SecurityPolicy
from minicode.security.approval import (
    ApprovalOrigin,
    ApprovalRequest,
    canonical_arguments_hash,
)
from minicode.execution.models import policy_to_dict
from minicode.runtime.session import RuntimeSession
from minicode.security.redaction import Redactor
from minicode.tools.base import BaseTool, ToolContext
from minicode.agent.models import ToolCall
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.schema import RuntimeNoticePayload, TraceEventType


SENTINEL = "sentinel_secret_value"


class _EmptyArgs(BaseModel):
    pass


class _ExplodingTool(BaseTool):
    name = "exploding"
    description = "Raise a secret-bearing exception."
    args_schema = _EmptyArgs

    def run(self, context, args):
        del context, args
        raise RuntimeError(f"Authorization: Bearer {SENTINEL}")


def test_redactor_handles_nested_sensitive_keys_and_text_patterns():
    redactor = Redactor()
    payload = {
        "api_key": SENTINEL,
        "nested": [
            {"Password": SENTINEL},
            "Authorization: Bearer bearer-sentinel-token",
            "Basic dXNlcjpwYXNzd29yZA==",
            "postgresql://alice:supersecret@localhost/db",
            "AWS_SECRET_ACCESS_KEY=aws-secret-value",
            "ghp_abcdefghijklmnopqrstuvwxyz1234567890",
            "xoxb-1234567890-secret-value",
        ],
        "pem": (
            "-----BEGIN PRIVATE KEY-----\n"
            "private-key-body\n"
            "-----END PRIVATE KEY-----"
        ),
        "json_log": '{"token":"json-secret"}',
    }

    result = redactor.redact_value(payload)
    serialized = json.dumps(result.sanitized, ensure_ascii=False)

    for secret in (
        SENTINEL,
        "bearer-sentinel-token",
        "dXNlcjpwYXNzd29yZA==",
        "supersecret",
        "aws-secret-value",
        "private-key-body",
        "json-secret",
    ):
        assert secret not in serialized
    assert result.redaction_count >= 8
    assert "api_key" in result.categories
    assert "private_key" in result.categories
    assert all(SENTINEL not in category for category in result.categories)


def test_redactor_preserves_normal_hashes_artifact_ids_paths_and_errors():
    text = (
        "uuid 123e4567-e89b-12d3-a456-426614174000 "
        "tool_call_id tool_01JABCDEF1234567890 "
        "run_id run_01JABCDEF1234567890 "
        "commit 5149bcd30b8c1120535eafb52918bb2c316e0f95 "
        "arguments_hash " + "a" * 64 + " "
        "artifact_id art_1234567890abcdef "
        "path /Users/example/project/minicode/agent/loop.py "
        "AssertionError: expected 2"
    )

    result = Redactor().redact_text(text)

    assert result.sanitized == text
    assert result.redaction_count == 0
    assert result.categories == ()


def test_trace_artifact_sqlite_and_memory_persist_only_redacted_values(tmp_path):
    redactor = Redactor()
    store = SQLiteStore(tmp_path, redactor=redactor)
    store.initialize()
    trace = JSONLTraceLogger.create(
        tmp_path,
        session_id="sess_test",
        redactor=redactor,
    )
    trace.bind_run("run_test")
    trace.record(
        TraceEventType.RUNTIME_NOTICE,
        RuntimeNoticePayload(
            code="test.redaction",
            sanitized_summary=(
                f"Authorization: Bearer {SENTINEL}; password={SENTINEL}"
            ),
        ),
    )
    artifact_store = ArtifactStore(tmp_path, store, redactor=redactor)
    artifact = artifact_store.write_text(
        "secret_output",
        f"Authorization: Bearer {SENTINEL}",
        f"token={SENTINEL}",
        {"client_secret": SENTINEL},
    )
    store.create_permission_event(
        trace_id="run_test",
        tool_name="run_command",
        permission_level="DANGEROUS",
        allowed=False,
        approved=False,
        reason=f"Bearer {SENTINEL}",
        suggested_action="Refuse.",
        metadata_json=json.dumps({"password": SENTINEL}),
    )
    MemoryStore(store).add_memory(
        MemoryCandidate(
            memory_type="procedural",
            title=f"token={SENTINEL}",
            content=f"Authorization: Bearer {SENTINEL}",
            tags=[f"secret={SENTINEL}"],
            source_trace_id="run_test",
        )
    )

    persisted = trace.path.read_text(encoding="utf-8")
    persisted += artifact_store.read_text(artifact.id)
    with sqlite3.connect(store.db_path) as conn:
        for table in ("artifacts", "permission_events", "memories"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            persisted += repr(rows)

    assert SENTINEL not in persisted
    assert "[REDACTED:" in persisted
    if os.name == "posix":
        assert trace.path.stat().st_mode & 0o777 == 0o600
        assert (artifact_store.root / f"{artifact.id}.txt").stat().st_mode & 0o777 == 0o600
        assert store.db_path.stat().st_mode & 0o777 == 0o600


def test_tool_exception_is_redacted_before_becoming_observation(tmp_path):
    result = _ExplodingTool().invoke(
        ToolContext(
            workspace=tmp_path,
            policy=SecurityPolicy(tmp_path),
            redactor=Redactor(),
        ),
        {},
    )

    assert not result.ok
    assert SENTINEL not in result.content
    assert "[REDACTED:bearer_token]" in result.content


def test_approved_subprocess_tool_result_is_redacted_before_observation(
    tmp_path,
):
    session = RuntimeSession.create(tmp_path)
    call = session.registry.normalize_call(
        ToolCall(
            name="run_command",
            arguments={"command": f"echo Authorization: Bearer {SENTINEL}"},
        )
    )
    plan = session.execution_gateway.plan_for_tool(call.name)
    now = datetime.now(timezone.utc)
    grant = session.approval_broker.issue(
        ApprovalRequest(
            session_id=session.session_id,
            run_id="run_redaction",
            tool_call_id="tool_redaction",
            tool_name=call.name,
            risk_level="COMMAND_SAFE",
            reason="Safe command allowed by existing policy.",
            arguments_summary="redacted echo command",
            canonical_arguments_hash=canonical_arguments_hash(call.arguments),
            requested_execution_policy=policy_to_dict(plan.requested_policy),
            effective_execution_policy=policy_to_dict(plan.effective_policy),
            requested_isolation_level=plan.requested_policy.isolation.value,
            effective_isolation_level=plan.effective_policy.isolation.value,
            unavailable_protections=list(plan.unavailable_protections),
            degraded=plan.degraded,
            created_at=now,
            expires_at=now + timedelta(minutes=5),
        ),
        origin=ApprovalOrigin.POLICY_AUTO_APPROVED,
    )
    permit = session.approval_broker.issue_execution_permit(grant)

    result = session.registry.execute(
        call,
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_permit=permit,
        session_id=session.session_id,
        run_id="run_redaction",
        tool_call_id="tool_redaction",
    )

    assert result.ok
    assert SENTINEL not in result.content
    assert "[REDACTED:bearer_token]" in result.content
    assert result.data["redaction_count"] >= 1


def test_sqlite_skill_metadata_is_redacted(tmp_path):
    class Skill:
        name = "demo"
        description = f"Authorization: Bearer {SENTINEL}"

    store = SQLiteStore(tmp_path, redactor=Redactor())
    store.initialize()
    store.sync_skill_metadata([Skill()])

    with sqlite3.connect(store.db_path) as conn:
        row = conn.execute(
            "SELECT description FROM skill_metadata WHERE name = 'demo'"
        ).fetchone()
    assert row is not None
    assert SENTINEL not in row[0]
    assert "[REDACTED:bearer_token]" in row[0]

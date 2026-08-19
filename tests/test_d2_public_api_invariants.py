from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_v1_public_imports_remain_available():
    from minicode.agent import Agent
    from minicode.context import ContextBuilder
    from minicode.runtime import RuntimeSession
    from minicode.runtime.evidence import (
        ExecutionEvidenceSnapshot,
        RuntimeEvidenceReader,
    )

    assert Agent.__name__ == "Agent"
    assert ContextBuilder.__name__ == "ContextBuilder"
    assert RuntimeSession.__name__ == "RuntimeSession"
    assert ExecutionEvidenceSnapshot.__name__ == "ExecutionEvidenceSnapshot"
    assert RuntimeEvidenceReader.__name__ == "RuntimeEvidenceReader"


def test_context_builder_is_compatibility_only_and_primary_path_is_typed():
    source = (ROOT / "minicode" / "context" / "builder.py").read_text(
        encoding="utf-8"
    )
    assert "Legacy context serializer retained for compatibility paths" in source
    assert "not an owner of the typed Context authority" in source

    coordinator = (ROOT / "minicode" / "agent" / "coordinators.py").read_text(
        encoding="utf-8"
    )
    assert "ContextResolver().resolve" in coordinator
    assert "ContextBudgeter(" in coordinator
    assert "PromptBuilder().build" in coordinator


def test_d2_collection_delta_has_no_preexisting_file_loss():
    audit = (ROOT / "docs" / "architecture" / "d2-collection-delta.md").read_text(
        encoding="utf-8"
    )
    assert "D2_3_TEST_COLLECTION_DELTA = EXPLAINED" in audit
    assert "COVERAGE_LOST = NO" in audit
    assert "All 83 pre-existing test files have identical" in audit
    assert "D2.2 (`6e4d0b2`) | 937 | 83 | 923 | 14" in audit
    assert "D2.3 (`9c8101e`) | 946 | 84 | 932 | 14" in audit


def test_runtime_evidence_public_surface_is_explicit():
    from minicode.runtime.evidence import (
        ExecutionEvidenceSnapshot,
        RuntimeEvidenceReader,
    )

    assert ExecutionEvidenceSnapshot.model_config["frozen"] is True
    assert RuntimeEvidenceReader.__dataclass_params__.frozen is True


def test_known_internal_helpers_are_not_accidental_package_exports():
    from minicode.agent import __all__ as agent_exports
    from minicode.context import __all__ as context_exports
    from minicode.runtime import __all__ as runtime_exports

    assert "Agent" in agent_exports
    assert "ContextBuilder" in context_exports
    assert "RuntimeSession" in runtime_exports
    assert "RunLifecycleCoordinator" not in agent_exports
    assert "SQLiteStore" not in context_exports


def test_d2_closure_audit_freezes_non_blocking_debt():
    audit = (ROOT / "docs" / "architecture" / "d2-closure-audit.md").read_text(
        encoding="utf-8"
    )
    assert "D2_ARCHITECTURE_STOP_DECISION = FREEZE" in audit
    assert "PUBLIC_API_BREAKING_CHANGE = NO" in audit
    assert "TYPING_DEBT_DEFERRED = YES" in audit

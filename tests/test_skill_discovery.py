from __future__ import annotations

import pytest

from minicode.agent.models import LLMResponse
from minicode.llm.base import BaseLLM, SkillSelectionUnavailable
from minicode.skills.discovery import ProgressiveSkillDiscovery
from minicode.skills.registry import SkillRegistry
from minicode.skills.router import SkillRouter


class SelectingLLM(BaseLLM):
    provider_name = "kimi_code"

    def __init__(self, selected_skill: str | None) -> None:
        self.selected_skill = selected_skill
        self.catalog = None

    def select_skill(self, task, catalog):
        self.catalog = catalog
        return self.selected_skill

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        return LLMResponse(thought="unused", final_answer="unused")


class UnavailableSelectingLLM(SelectingLLM):
    def select_skill(self, task, catalog):
        raise SkillSelectionUnavailable(
            "provider unavailable: Bearer ghp_selection_secret "
            "token=supersecret sk-selection-secret"
        )


class OfflineLLM(SelectingLLM):
    provider_name = "rule_based"

    def select_skill(self, task, catalog):
        raise AssertionError("offline routing must not call model selection")


class LegacyDuckTypedLLM:
    def next_response(self, task, context, steps, tools):
        return LLMResponse(thought="legacy", final_answer="legacy")


class CountingSkillRegistry(SkillRegistry):
    def __init__(self, workspace):
        super().__init__(workspace)
        self.list_calls = 0

    def list_metadata(self):
        self.list_calls += 1
        return super().list_metadata()


class LazyCountingSkillRegistry(SkillRegistry):
    def __init__(self, workspace):
        super().__init__(workspace)
        self.definition_loads = []

    def load_definition(self, name):
        self.definition_loads.append(name)
        return super().load_definition(name)


def _discovery(tmp_path):
    registry = SkillRegistry(tmp_path)
    return ProgressiveSkillDiscovery(
        registry=registry,
        lexical_router=SkillRouter(registry),
    )


@pytest.mark.parametrize(
    "llm",
    [SelectingLLM("repo_summary"), UnavailableSelectingLLM(None)],
)
def test_discovery_uses_one_registry_snapshot_per_route(tmp_path, llm):
    registry = CountingSkillRegistry(tmp_path)
    discovery = ProgressiveSkillDiscovery(
        registry=registry,
        lexical_router=SkillRouter(registry),
    )

    result = discovery.discover("summarize this repo", llm)

    assert result.selected_skill is not None
    assert result.selected_skill.name == "repo_summary"
    assert registry.list_calls == 1


def test_model_selects_from_compact_catalog_without_lexical_hit(tmp_path):
    llm = SelectingLLM("repo_summary")

    result = _discovery(tmp_path).discover("please orient me", llm)

    assert result.selected_skill is not None
    assert result.selected_skill.name == "repo_summary"
    assert result.route_source == "model"
    assert result.skill_score == 0.0
    assert llm.catalog
    assert all(
        set(entry) == {"name", "scenario", "permission"}
        for entry in llm.catalog
    )


def test_model_reroute_excludes_attempted_skills_and_allocates_call_id(tmp_path):
    llm = SelectingLLM("code_review")

    result = _discovery(tmp_path).discover(
        "review the unchanged observation",
        llm,
        excluded_skills={"repo_summary"},
        model_call_id_factory=lambda: "model_router_1",
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name == "code_review"
    assert result.router_model_call_id == "model_router_1"
    assert "repo_summary" not in {item["name"] for item in llm.catalog}
    assert "repo_summary" not in {item["name"] for item in result.skill_catalog}


def test_offline_reroute_excludes_attempted_skill_without_model_call_id(tmp_path):
    allocations = []

    result = _discovery(tmp_path).discover(
        "帮我修复 pytest 报错",
        OfflineLLM(None),
        excluded_skills={"fix_pytest"},
        model_call_id_factory=lambda: allocations.append("called") or "model_bad",
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name != "fix_pytest"
    assert result.router_model_call_id is None
    assert allocations == []
    assert "fix_pytest" not in {item["name"] for item in result.skill_catalog}


def test_model_explicit_no_match_does_not_trigger_lexical_fallback(tmp_path):
    registry = LazyCountingSkillRegistry(tmp_path)
    result = ProgressiveSkillDiscovery(
        registry=registry,
        lexical_router=SkillRouter(registry),
    ).discover(
        "review current changes",
        SelectingLLM(None),
    )

    assert result.selected_skill is None
    assert result.route_source == "model_no_match"
    assert result.candidate_skills == []
    assert registry.definition_loads == []


def test_model_selection_loads_only_selected_definition(tmp_path):
    registry = LazyCountingSkillRegistry(tmp_path)

    result = ProgressiveSkillDiscovery(
        registry=registry,
        lexical_router=SkillRouter(registry),
    ).discover("please orient me", SelectingLLM("repo_summary"))

    assert result.selected_skill is not None
    assert result.selected_skill.name == "repo_summary"
    assert registry.definition_loads == ["repo_summary"]


def test_model_catalog_excludes_skill_with_model_invocation_disabled(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "manual-only"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        """---
name: manual-only
description: Use only when explicitly invoked by a user.
disable-model-invocation: true
---
# Manual only
""",
        encoding="utf-8",
    )
    llm = SelectingLLM(None)

    result = _discovery(tmp_path).discover("hello", llm)

    assert "manual-only" not in {item["name"] for item in result.skill_catalog}
    assert "manual-only" not in {item["name"] for item in llm.catalog}


def test_unavailable_model_selection_uses_redacted_lexical_fallback(tmp_path):
    result = _discovery(tmp_path).discover(
        "review current changes",
        UnavailableSelectingLLM(None),
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name == "code_review"
    assert result.route_source == "lexical_fallback"
    assert result.fallback_reason == "Model Skill selection unavailable."
    assert "ghp_selection_secret" not in result.fallback_reason
    assert "supersecret" not in result.fallback_reason
    assert "sk-selection-secret" not in result.fallback_reason


def test_rule_based_provider_uses_lexical_router_directly(tmp_path):
    result = _discovery(tmp_path).discover(
        "帮我修复 pytest 报错",
        OfflineLLM(None),
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name == "fix_pytest"
    assert result.route_source == "lexical"


def test_discovery_short_circuits_greeting_before_skill_routing(tmp_path):
    result = _discovery(tmp_path).discover("hi", OfflineLLM(None))

    assert result.selected_skill is None
    assert result.route_source == "intent_conversation"
    assert result.skill_score == 0.0
    assert result.candidate_skills == []


def test_discovery_keeps_repository_task_routing_after_intent_analysis(tmp_path):
    result = _discovery(tmp_path).discover("summarize this repo", OfflineLLM(None))

    assert result.selected_skill is not None
    assert result.selected_skill.name == "repo_summary"
    assert result.route_source == "lexical"


def test_legacy_llm_without_selection_protocol_uses_lexical_fallback(tmp_path):
    result = _discovery(tmp_path).discover(
        "fix failing pytest",
        LegacyDuckTypedLLM(),
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name == "fix_pytest"
    assert result.route_source == "lexical_fallback"
    assert result.fallback_reason == "LLM does not support model Skill selection."


def test_unknown_model_selection_fails_closed_without_authorizing_skill(tmp_path):
    result = _discovery(tmp_path).discover(
        "review current changes",
        SelectingLLM("unknown_skill"),
    )

    assert result.selected_skill is None
    assert result.route_source == "model_invalid"
    assert result.skill_score == 0.0
    assert result.candidate_skills == []


@pytest.mark.parametrize("selected", [{}, [], 42])
def test_non_string_model_selection_fails_closed(tmp_path, selected):
    result = _discovery(tmp_path).discover(
        "review current changes",
        SelectingLLM(selected),
    )

    assert result.selected_skill is None
    assert result.route_source == "model_invalid"
    assert result.candidate_skills == []

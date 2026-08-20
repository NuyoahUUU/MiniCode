from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from minicode.llm.base import (
    BaseLLM,
    SkillSelectionInvalid,
    SkillSelectionUnavailable,
)
from minicode.skills.models import (
    SkillRouteCandidate,
    SkillRouteResult,
)
from minicode.skills.intent import IntentKind, analyze_intent
from minicode.skills.registry import SkillRegistry
from minicode.skills.router import SkillRouter


@dataclass
class ProgressiveSkillDiscovery:
    registry: SkillRegistry
    lexical_router: SkillRouter

    def discover(
        self,
        task: str,
        llm: BaseLLM,
        *,
        excluded_skills: set[str] | None = None,
        model_call_id_factory: Callable[[], str] | None = None,
    ) -> SkillRouteResult:
        excluded = excluded_skills or set()
        list_metadata = getattr(self.registry, "list_metadata", None)
        registry_snapshot = (
            list_metadata()
            if callable(list_metadata)
            else self.registry.list_skills()
        )
        skills = [
            skill
            for skill in registry_snapshot
            if skill.name not in excluded and not skill.disable_model_invocation
        ]
        catalog = self.registry.compact_catalog(skills)
        if not catalog:
            return SkillRouteResult(
                selected_skill=None,
                route_source="empty_catalog",
                skill_catalog=catalog,
            )

        if (
            getattr(llm, "provider_name", "unknown") == "rule_based"
            and isinstance(self.lexical_router, SkillRouter)
            and analyze_intent(task).kind is IntentKind.CONVERSATION
        ):
            return SkillRouteResult(
                selected_skill=None,
                route_source="intent_conversation",
                skill_catalog=catalog,
            )

        if getattr(llm, "provider_name", "unknown") == "rule_based":
            return self._lexical_route(task, skills).model_copy(
                update={
                    "route_source": "lexical",
                    "skill_catalog": catalog,
                }
            )

        selector = getattr(llm, "select_skill", None)
        if not callable(selector):
            return self._lexical_route(task, skills).model_copy(
                update={
                    "route_source": "lexical_fallback",
                    "fallback_reason": (
                        "LLM does not support model Skill selection."
                    ),
                    "skill_catalog": catalog,
                }
            )

        router_model_call_id = (
            model_call_id_factory()
            if model_call_id_factory is not None
            else None
        )
        try:
            selected_name = selector(task, catalog)
        except SkillSelectionInvalid as exc:
            return SkillRouteResult(
                selected_skill=None,
                route_source="model_invalid",
                fallback_reason=_safe_reason(exc),
                skill_catalog=catalog,
                router_model_call_id=router_model_call_id,
            )
        except SkillSelectionUnavailable as exc:
            return self._lexical_route(task, skills).model_copy(
                update={
                    "route_source": "lexical_fallback",
                    "fallback_reason": _safe_reason(exc),
                    "skill_catalog": catalog,
                    "router_model_call_id": router_model_call_id,
                }
            )

        if selected_name is None:
            return SkillRouteResult(
                selected_skill=None,
                route_source="model_no_match",
                skill_catalog=catalog,
                router_model_call_id=router_model_call_id,
            )
        if not isinstance(selected_name, str):
            return SkillRouteResult(
                selected_skill=None,
                route_source="model_invalid",
                fallback_reason="Model Skill selection must be a string or null.",
                skill_catalog=catalog,
                router_model_call_id=router_model_call_id,
            )

        skills_by_name = {skill.name: skill for skill in skills}
        if selected_name not in skills_by_name:
            return SkillRouteResult(
                selected_skill=None,
                route_source="model_invalid",
                fallback_reason="Model selected an unknown Skill.",
                skill_catalog=catalog,
                router_model_call_id=router_model_call_id,
            )

        selected = self.registry.load_definition(selected_name)
        return SkillRouteResult(
            selected_skill=selected,
            skill_score=0.0,
            candidate_skills=[
                SkillRouteCandidate(
                    name=selected.name,
                    score=0.0,
                    recall_score=0.0,
                    reasons=["model:selected"],
                )
            ],
            route_source="model",
            skill_catalog=catalog,
            router_model_call_id=router_model_call_id,
        )

    def _lexical_route(
        self,
        task: str,
        skills,
    ) -> SkillRouteResult:
        if isinstance(self.lexical_router, SkillRouter):
            result = self.lexical_router.route(task, skills)
        else:
            result = self.lexical_router.route(task)
        if result.selected_skill is None:
            return result
        return result.model_copy(
            update={
                "selected_skill": self.registry.load_definition(
                    result.selected_skill.name
                )
            }
        )


def _safe_reason(error: Exception) -> str:
    if isinstance(error, SkillSelectionUnavailable):
        return "Model Skill selection unavailable."
    return "Model Skill selection response was invalid."

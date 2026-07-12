from __future__ import annotations

from pydantic import BaseModel

from minicode.skills.models import (
    SkillRouteCandidate,
    SkillRouteResult,
)
from minicode.skills.registry import SkillRegistry


class SkillInvocationError(ValueError):
    """An explicit `/skill` request is invalid or not permitted."""


class ManualSkillInvocation(BaseModel):
    skill_name: str
    task: str
    original_input: str


class ResolvedManualSkillInvocation(BaseModel):
    invocation: ManualSkillInvocation
    route_result: SkillRouteResult


class SkillInvocationResolver:
    def resolve(
        self,
        text: str,
        registry: SkillRegistry,
    ) -> ResolvedManualSkillInvocation | None:
        stripped = text.strip()
        command, separator, remainder = stripped.partition(" ")
        if command != "/skill":
            return None
        remainder = remainder.strip() if separator else ""
        if not remainder:
            raise SkillInvocationError("/skill requires a Skill name")
        skill_name, _, tail = remainder.partition(" ")
        try:
            skill = registry.load_definition(skill_name)
        except KeyError as exc:
            raise SkillInvocationError(f"Unknown Skill: {skill_name}") from exc
        if not skill.user_invocable:
            raise SkillInvocationError(
                f"Skill is not user-invocable: {skill_name}"
            )
        task = tail.strip() or skill.intent
        if not task:
            raise SkillInvocationError(
                f"Skill has no invocation task or intent: {skill_name}"
            )
        metadata = [
            item
            for item in registry.list_metadata()
            if not item.disable_model_invocation
        ]
        route_result = SkillRouteResult(
            selected_skill=skill,
            skill_score=0.0,
            candidate_skills=[
                SkillRouteCandidate(
                    name=skill.name,
                    score=0.0,
                    recall_score=0.0,
                    reasons=["manual:explicit"],
                )
            ],
            route_source="manual",
            skill_catalog=registry.compact_catalog(metadata),
        )
        return ResolvedManualSkillInvocation(
            invocation=ManualSkillInvocation(
                skill_name=skill.name,
                task=task,
                original_input=text,
            ),
            route_result=route_result,
        )

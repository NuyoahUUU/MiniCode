from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SkillRerouteFacts:
    trigger: str
    current_skill: str | None
    reroute_attempts: int
    steps_remaining: int
    collaboration_denied: bool
    permission_denied: bool


@dataclass(frozen=True)
class SkillRerouteDecision:
    allowed: bool
    reason: str


class SkillReroutePolicy:
    """Pure gate for the single safe runtime reroute trigger."""

    def decide(self, facts: SkillRerouteFacts) -> SkillRerouteDecision:
        if facts.trigger != "no_progress_unchanged_observation":
            return SkillRerouteDecision(False, "unsupported_reroute_trigger")
        if facts.current_skill is None:
            return SkillRerouteDecision(False, "no_active_skill")
        if facts.collaboration_denied:
            return SkillRerouteDecision(
                False,
                "collaboration_denial_cannot_reroute",
            )
        if facts.permission_denied:
            return SkillRerouteDecision(False, "permission_denial_cannot_reroute")
        if facts.reroute_attempts >= 1:
            return SkillRerouteDecision(False, "reroute_budget_exhausted")
        if facts.steps_remaining < 1:
            return SkillRerouteDecision(False, "no_steps_remaining")
        return SkillRerouteDecision(True, "no_progress_reroute_allowed")

from __future__ import annotations

import pytest

from minicode.skills.reroute import SkillRerouteFacts, SkillReroutePolicy


def _facts(**updates):
    values = {
        "trigger": "no_progress_unchanged_observation",
        "current_skill": "repo_summary",
        "reroute_attempts": 0,
        "steps_remaining": 4,
        "collaboration_denied": False,
        "permission_denied": False,
    }
    values.update(updates)
    return SkillRerouteFacts(**values)


def test_reroute_policy_allows_one_no_progress_attempt():
    decision = SkillReroutePolicy().decide(_facts())

    assert decision.allowed is True
    assert decision.reason == "no_progress_reroute_allowed"


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"reroute_attempts": 1}, "reroute_budget_exhausted"),
        ({"steps_remaining": 0}, "no_steps_remaining"),
        ({"permission_denied": True}, "permission_denial_cannot_reroute"),
        ({"collaboration_denied": True}, "collaboration_denial_cannot_reroute"),
        ({"current_skill": None}, "no_active_skill"),
        ({"trigger": "tool_execution_failed"}, "unsupported_reroute_trigger"),
    ],
)
def test_reroute_policy_rejects_unsafe_or_unproductive_attempts(updates, reason):
    decision = SkillReroutePolicy().decide(_facts(**updates))

    assert decision.allowed is False
    assert decision.reason == reason

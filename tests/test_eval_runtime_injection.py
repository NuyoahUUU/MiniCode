from __future__ import annotations

from minicode.agent.loop import Agent
from minicode.llm.fake import RuleBasedLLM


def test_agent_llm_override_bypasses_provider_factory(tmp_path, monkeypatch):
    override = RuleBasedLLM()

    def fail_provider_factory(_settings):
        raise AssertionError("Provider factory must not run for deterministic Eval")

    monkeypatch.setattr(
        "minicode.runtime.session.create_llm",
        fail_provider_factory,
    )

    agent = Agent.create(tmp_path, max_steps=2, llm_override=override)

    assert agent.llm is override
    assert agent.session.llm is override
    assert agent.max_steps == 2

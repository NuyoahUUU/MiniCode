from minicode.agent.models import ToolCall, ToolResult
from minicode.context.artifact_store import ArtifactStore
from minicode.context.budget import ContextBudgeter
from minicode.context.compressor import ContextCompressor
from minicode.context.models import ContextSectionType, ModelRole
from minicode.context.prompt_builder import PromptBuilder
from minicode.context.resolver import ContextResolver
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import (
    MemoryCandidate,
    MemoryExpirationPolicy,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.prompts.provider import BaseSystemPromptProvider


def _store(tmp_path):
    return MemoryStore(SQLiteStore(tmp_path))


def _candidate(
    content,
    *,
    semantic_key,
    scope="project",
    memory_type=MemoryType.PROJECT_DECISION,
    expiration_policy=MemoryExpirationPolicy.LONG_LIVED,
):
    return MemoryCandidate(
        memory_type=memory_type,
        title="governed memory",
        content=content,
        tags=["integration"],
        source_trace_id="trace-integration",
        confidence=0.9,
        semantic_key=semantic_key,
        scope=scope,
        status=MemoryStatus.CANDIDATE,
        expiration_policy=expiration_policy,
    )


def _prompt(tmp_path, *, task, memories, max_tokens=512):
    candidates = ContextResolver().resolve(
        task=task,
        workspace=tmp_path,
        base_system_prompt="Follow the current task and runtime policy.",
        memories=[item.model_dump(mode="json") for item in memories],
    )
    resolved = ContextBudgeter(max_tokens=max_tokens).resolve(candidates)
    return resolved, PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)


def test_current_context_has_explicit_precedence_over_stale_memory(tmp_path):
    stale = _store(tmp_path).add_memory(
        _candidate("branch=main", semantic_key="project:branch")
    )

    resolved, request = _prompt(
        tmp_path,
        task="Current project state: branch=feature/context-memory.",
        memories=[stale],
    )

    task = next(item for item in resolved.sections if item.type is ContextSectionType.TASK)
    memory = next(
        item for item in resolved.sections if item.type is ContextSectionType.MEMORY
    )
    assert task.priority > memory.priority
    assert request.user_prompt.index("branch=feature/context-memory") < request.user_prompt.index(
        "branch=main"
    )
    assert "latest user correction take precedence" in request.user_prompt


def test_current_task_is_anchored_after_stale_conversation_history(tmp_path):
    current_task = "帮我审查一下你可见的仓库，先告诉你你能查看的范围"
    candidates = ContextResolver().resolve(
        task=current_task,
        workspace=tmp_path,
        base_system_prompt=BaseSystemPromptProvider().load(),
        messages=[
            {"role": "user", "content": "我的memory存在哪里"},
            {
                "role": "assistant",
                "content": "你的 Memory 存储在 .minicode/memory.db。",
            },
        ],
    )

    resolved = ContextBudgeter(max_tokens=2_000).resolve(candidates)
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)

    conversation_index = request.user_prompt.index("我的memory存在哪里")
    anchor_index = request.user_prompt.rindex(
        "[current_task source=runtime_task authority=user_context]"
    )
    assert conversation_index < anchor_index
    assert current_task in request.user_prompt[anchor_index:]
    assert f"Workspace: {tmp_path}" in request.user_prompt[anchor_index:]
    assert request.user_prompt.endswith(
        "Conversation history is background and must not replace it."
    )
    assert (
        "quote the exact Workspace value supplied by Runtime"
        in request.system_prompt
    )
    assert "never invent another path" in request.system_prompt


def test_long_lived_memory_survives_budget_reduction_with_scope_visible(tmp_path):
    preference = _store(tmp_path).add_memory(
        _candidate(
            "Prefer concise summaries.",
            semantic_key="preference:summary-style",
            scope="global",
            memory_type=MemoryType.USER_PREFERENCE,
        )
    )
    candidates = ContextResolver().resolve(
        task="Summarize the current repository.",
        workspace=tmp_path,
        base_system_prompt="Be accurate.",
        memories=[preference.model_dump(mode="json")],
        observations=["noise"],
    )

    resolved = ContextBudgeter(max_tokens=128).resolve(candidates)
    memory = next(
        item for item in resolved.sections if item.type is ContextSectionType.MEMORY
    )

    assert "Prefer concise summaries." in memory.content
    assert "scope: global" in memory.content


def test_temporary_state_is_rejected_and_never_injected(tmp_path):
    store = _store(tmp_path)
    rejected = store.observe_candidate(
        _candidate(
            "Use temporary port 9000 for this run.",
            semantic_key="runtime:port",
            memory_type=MemoryType.TRANSIENT_TASK_STATE,
            expiration_policy=MemoryExpirationPolicy.EPHEMERAL,
        )
    )

    resolved, request = _prompt(
        tmp_path,
        task="Continue the project.",
        memories=store.list_memory(),
    )

    assert rejected.status is MemoryStatus.REJECTED
    assert all(item.type is not ContextSectionType.MEMORY for item in resolved.sections)
    assert "temporary port 9000" not in request.user_prompt


def test_user_correction_supersedes_old_fact_before_context_injection(tmp_path):
    store = _store(tmp_path)
    old = store.add_memory(
        _candidate("branch=main", semantic_key="project:branch")
    )
    new = store.add_memory(
        _candidate("branch=feature/final", semantic_key="project:branch")
    )
    selected = store.search_memory("branch", scope="project")

    resolved, request = _prompt(
        tmp_path,
        task="Report the active branch.",
        memories=[item.memory for item in selected],
    )

    records = {item.id: item for item in store.list_records(include_inactive=True)}
    assert records[old.id].status is MemoryStatus.SUPERSEDED
    assert records[new.id].status is MemoryStatus.ACTIVE
    assert "branch=feature/final" in request.user_prompt
    assert "branch=main" not in request.user_prompt
    assert any(item.type is ContextSectionType.MEMORY for item in resolved.sections)


def test_scope_filter_keeps_global_and_current_project_but_excludes_other_project(
    tmp_path,
):
    store = _store(tmp_path)
    global_preference = store.add_memory(
        _candidate(
            "language=Python",
            semantic_key="preference:language",
            scope="global",
            memory_type=MemoryType.USER_PREFERENCE,
        )
    )
    current_project = store.add_memory(
        _candidate(
            "language=Java",
            semantic_key="preference:language",
            scope="project:minicode",
            memory_type=MemoryType.USER_PREFERENCE,
        )
    )
    store.add_memory(
        _candidate(
            "language=Rust",
            semantic_key="preference:language",
            scope="project:other",
            memory_type=MemoryType.USER_PREFERENCE,
        )
    )

    selected = store.search_memory("language", scope="project:minicode")
    _, request = _prompt(
        tmp_path,
        task="Choose the language for this project.",
        memories=[item.memory for item in selected],
    )

    assert [item.memory.id for item in selected] == [
        current_project.id,
        global_preference.id,
    ]
    assert "scope: project:minicode" in request.user_prompt
    assert "scope: global" in request.user_prompt
    assert "language=Rust" not in request.user_prompt


def test_forgotten_memory_cannot_resurrect_into_context(tmp_path):
    store = _store(tmp_path)
    store.add_memory(_candidate("branch=main", semantic_key="project:branch"))
    store.forget(semantic_key="project:branch", scope="project")
    resurrected = store.observe_candidate(
        _candidate("branch=main", semantic_key="project:branch")
    )

    _, request = _prompt(
        tmp_path,
        task="Report the project state.",
        memories=store.list_memory(),
    )

    assert resurrected.status is MemoryStatus.FORGOTTEN
    assert "branch=main" not in request.user_prompt


def test_secret_directive_neither_persists_nor_leaks_into_context(tmp_path):
    extractor = MemoryExtractor()
    candidates = extractor.extract_success(
        task="Please remember that the placeholder API key is sk-test-placeholder.",
        source_trace_id="trace-secret",
        selected_skill="repo_summary",
        steps=[],
        final_answer="done",
    )

    _, request = _prompt(
        tmp_path,
        task="Continue without credentials.",
        memories=[],
    )

    assert candidates == []
    assert _store(tmp_path).list_records(include_inactive=True) == []
    assert "sk-test-placeholder" not in request.user_prompt


def test_paraphrase_negative_and_boundary_cases_do_not_overfit_directive_text():
    extractor = MemoryExtractor()
    paraphrase = extractor.extract_success(
        task="请记住：我偏好简洁摘要。",
        source_trace_id="trace-paraphrase",
        selected_skill="repo_summary",
        steps=[],
        final_answer="done",
    )
    negative = extractor.extract_success(
        task="The README explains how to remember settings.",
        source_trace_id="trace-negative",
        selected_skill="repo_summary",
        steps=[],
        final_answer="done",
    )
    boundary = extractor.extract_success(
        task="Remember that this project must never access the network.",
        source_trace_id="trace-boundary",
        selected_skill="repo_summary",
        steps=[],
        final_answer="done",
    )

    assert paraphrase[0].memory_type is MemoryType.USER_PREFERENCE
    assert paraphrase[0].status is MemoryStatus.APPROVED
    assert negative == []
    assert boundary[0].memory_type is MemoryType.LONG_LIVED_CONSTRAINT
    assert boundary[0].scope == "project"
    assert boundary[0].expiration_policy is MemoryExpirationPolicy.LONG_LIVED


def test_artifact_reference_survives_compression_without_rehydration_claim(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    compressor = ContextCompressor(
        ArtifactStore(tmp_path, sqlite_store),
        threshold_bytes=1,
        max_observation_bytes=256,
    )
    raw = "\n".join(
        ["verbose tool output"] * 80
        + ["Current constraint: do not access the network."]
    )

    result = compressor.compress(
        ToolCall(name="read_file", arguments={"path": "large.txt"}),
        ToolResult(name="read_file", ok=True, content=raw),
    )

    assert result.raw_output_artifact_id
    assert result.data["artifact_id"] == result.raw_output_artifact_id
    assert result.raw_output_artifact_id in result.compressed_observation
    assert "Current constraint: do not access the network." in result.compressed_observation
    assert "rehydrated" not in result.compressed_observation.casefold()

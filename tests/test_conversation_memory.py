import pytest

from minicode.llm.base import MemoryAnalysisUnavailable
from minicode.memory.conversation import ConversationMemoryService
from minicode.memory.models import (
    MemoryAnalysis,
    MemoryAnalysisCandidate,
    MemoryCategory,
    MemoryCandidate,
    MemoryOperation,
    MemorySourceKind,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore


class AnalysisLLM:
    def __init__(self, analysis):
        self.analysis = analysis

    def analyze_memory(self, task, answer=None):
        return self.analysis


class UnavailableLLM:
    def analyze_memory(self, task, answer=None):
        raise MemoryAnalysisUnavailable("down")


class AnswerSensitiveLLM:
    """Models the provider misclassifying the assistant's memory claim."""

    def __init__(self):
        self.answers = []

    def analyze_memory(self, task, answer=None):
        self.answers.append(answer)
        candidate = MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_FACT,
            content="The user's name is Sun Liang.",
            semantic_key="fact:user-name",
            scope="global",
            confidence=0.9 if answer is None else 1.0,
            importance=0.9,
            explicit=answer is not None,
        )
        return MemoryAnalysis(
            operation=(
                MemoryOperation.NONE
                if answer is None
                else MemoryOperation.REMEMBER
            ),
            category=MemoryCategory.PERSONAL,
            candidates=[candidate],
        )


def _service(tmp_path, *, writes=True):
    return ConversationMemoryService(
        MemoryStore(SQLiteStore(tmp_path)),
        project_scope="project:minicode",
        writes_enabled=writes,
    )


def _explicit_preference_candidate(*, content="Prefer concise Chinese answers."):
    return MemoryCandidate(
        memory_type=MemoryType.USER_PREFERENCE,
        title="Explicit user memory",
        content=content,
        tags=["explicit-memory", "user_preference"],
        source_trace_id="conversation",
        confidence=1.0,
        importance=0.9,
        semantic_key="preference:response-style",
        scope="global",
        status=MemoryStatus.APPROVED,
        source_kind=MemorySourceKind.CONVERSATION_EXPLICIT,
    )


def test_explicit_remember_is_active_and_sanitized_without_trace(tmp_path):
    analysis = MemoryAnalysis(
        operation=MemoryOperation.REMEMBER,
        category=MemoryCategory.PERSONAL,
        candidates=[MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_PREFERENCE,
            content="Prefer concise Chinese answers.",
            semantic_key="preference:response-style",
            scope="global",
            confidence=1.0,
            importance=0.9,
            explicit=True,
        )],
    )
    service = _service(tmp_path)

    result = service.handle_memory_request("记住我偏好简洁中文", AnalysisLLM(analysis))

    records = service.store.list_memory()
    assert result.handled is True
    assert records[0].status.value == "ACTIVE"
    assert records[0].source_kind is MemorySourceKind.CONVERSATION_EXPLICIT
    assert records[0].source_trace_id == "conversation"
    assert not (tmp_path / ".minicode" / "traces").exists()


def test_implicit_learning_requires_repeated_observation(tmp_path):
    analysis = MemoryAnalysis(
        operation=MemoryOperation.NONE,
        candidates=[MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_FACT,
            content="The user writes Python.",
            semantic_key="fact:language-python",
            scope="global",
            confidence=0.72,
            importance=0.7,
            explicit=False,
        )],
    )
    service = _service(tmp_path)
    llm = AnalysisLLM(analysis)

    service.learn_from_turn("I mainly write Python", "Understood.", llm)
    first = service.store.list_records()[0]
    service.learn_from_turn("Python is my main language", "Understood.", llm)
    second = service.store.list_records()[0]

    assert first.status.value == "CANDIDATE"
    assert second.status.value == "ACTIVE"
    assert second.observation_count == 2


def test_implicit_learning_analyzes_only_the_user_message(tmp_path):
    service = _service(tmp_path)
    llm = AnswerSensitiveLLM()

    changed = service.learn_from_turn(
        "我叫孙亮",
        "好的，孙亮。我已经记住你的名字了。",
        llm,
    )

    assert llm.answers == [None]
    assert len(changed) == 1
    assert changed[0].status is MemoryStatus.CANDIDATE
    assert changed[0].semantic_key == "fact:user-name"


def test_explicit_personal_list_includes_candidate_scores(tmp_path):
    service = _service(tmp_path)
    llm = AnswerSensitiveLLM()
    service.learn_from_turn("我叫孙亮", "知道了。", llm)

    rendered = service.render_category(
        MemoryCategory.PERSONAL,
        include_inactive=True,
    )

    assert "The user's name is Sun Liang." in rendered
    assert "status=CANDIDATE" in rendered
    assert "confidence=0.90" in rendered
    assert "importance=0.90" in rendered
    assert "observations=1" in rendered


def test_no_memory_mode_allows_reads_but_blocks_all_writes(tmp_path):
    writable = _service(tmp_path)
    writable.store.add_memory(_explicit_preference_candidate())
    readonly = _service(tmp_path, writes=False)

    assert "Prefer concise Chinese answers." in readonly.context_for("你好").text
    result = readonly.handle_memory_request(
        "忘记我的回答偏好",
        AnalysisLLM(MemoryAnalysis(
            operation=MemoryOperation.FORGET,
            query="response-style",
            category=MemoryCategory.PERSONAL,
        )),
    )

    assert result.changed_records == ()
    assert readonly.store.list_memory()
    assert readonly.store.list_memory()[0].use_count == 0


def test_personal_memory_survives_a_query_with_no_shared_term(tmp_path):
    """个人记忆是每轮的常驻上下文，不因查询无共享词而消失。

    `你好` 与 `Prefer concise Chinese answers.` 没有共同词：按词法相关度过滤会
    把这条偏好整体丢掉，而它恰恰决定回复的语言与风格。相关度只用于排序。
    """
    service = _service(tmp_path)
    service.store.add_memory(_explicit_preference_candidate())

    context = service.context_for("你好")

    assert context.memory_ids
    assert "Prefer concise Chinese answers." in context.text


def test_topical_personal_memory_outranks_an_unrelated_one(tmp_path):
    """有共享词的记忆排在前面：相关度仍然决定顺序，只是不再淘汰。"""
    service = _service(tmp_path)
    service.store.add_memory(_explicit_preference_candidate())
    factual = service.store.add_memory(MemoryCandidate(
        memory_type=MemoryType.USER_FACT,
        title="Explicit user memory",
        content="The user writes Python.",
        tags=["explicit-memory"],
        source_trace_id="conversation",
        confidence=0.9,
        importance=0.9,
        semantic_key="fact:language-python",
        scope="global",
        status=MemoryStatus.APPROVED,
        source_kind=MemorySourceKind.CONVERSATION_EXPLICIT,
    ))

    context = service.context_for("Python")
    lines = [line for line in context.text.splitlines() if line.startswith("- ")]

    assert context.memory_ids[0] == factual.id
    assert "The user writes Python." in lines[0]


def test_non_personal_memory_is_still_excluded_from_chat_context(tmp_path):
    """放宽词法过滤不得顺带放开记忆类型边界。

    工作流记忆属于仓库执行经验，不是个人上下文，必须继续排除在对话注入之外。
    """
    service = _service(tmp_path)
    service.store.add_memory(MemoryCandidate(
        memory_type=MemoryType.PROCEDURAL,
        title="workflow",
        content="Run focused tests before patching.",
        tags=["workflow"],
        source_trace_id="conversation",
        confidence=0.9,
        semantic_key="workflow:test",
        scope="project:minicode",
        status=MemoryStatus.APPROVED,
    ))

    context = service.context_for("Run focused tests")

    assert context.memory_ids == ()
    assert context.text == "Stored personal memory: none."


def test_forgotten_personal_memory_stays_out_of_chat_context(tmp_path):
    """放宽词法过滤不得让 Forget 失效。"""
    service = _service(tmp_path)
    record = service.store.add_memory(_explicit_preference_candidate())

    service.forget_query(record.id)
    context = service.context_for("你好")

    assert context.memory_ids == ()
    assert context.text == "Stored personal memory: none."


@pytest.mark.parametrize(
    "fact",
    [
        "The API key is sk-test-placeholder.",
        "Use temporary port 9000 for this run.",
    ],
)
def test_implicit_secret_and_ephemeral_facts_are_rejected(tmp_path, fact):
    analysis = MemoryAnalysis(
        operation=MemoryOperation.NONE,
        candidates=[MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_FACT,
            content=fact,
            semantic_key="fact:unsafe",
            scope="global",
            confidence=0.72,
            importance=0.7,
            explicit=False,
        )],
    )

    _service(tmp_path).learn_from_turn(fact, "Understood.", AnalysisLLM(analysis))

    assert _service(tmp_path).store.list_records() == []


def test_forget_requires_one_unique_match_and_creates_tombstone(tmp_path):
    service = _service(tmp_path)
    first = service.store.add_memory(_explicit_preference_candidate())
    second = service.store.add_memory(
        _explicit_preference_candidate(content="Prefer concise English answers.")
        .model_copy(update={"semantic_key": "preference:response-length"})
    )

    ambiguous = service.forget_query("concise")

    assert {item.id for item in ambiguous.choices} == {first.id, second.id}
    assert {item.status for item in service.store.list_records()} == {MemoryStatus.ACTIVE}

    forgotten = service.forget_query(first.id)
    records = {item.id: item for item in service.store.list_records()}

    assert forgotten.changed_records[0].id == first.id
    assert records[first.id].status is MemoryStatus.FORGOTTEN
    assert records[second.id].status is MemoryStatus.ACTIVE


def test_workflow_inspection_is_categorized_but_chat_context_excludes_it(tmp_path):
    service = _service(tmp_path)
    service.store.add_memory(MemoryCandidate(
        memory_type=MemoryType.PROCEDURAL,
        title="workflow",
        content="Run focused tests before patching.",
        tags=["workflow"],
        source_trace_id="conversation",
        confidence=0.9,
        semantic_key="workflow:test",
        scope="project:minicode",
        status=MemoryStatus.APPROVED,
    ))

    assert "Run focused tests before patching." in service.render_category(
        MemoryCategory.WORKFLOW
    )
    assert "Run focused tests before patching." not in service.context_for("你好").text


def test_all_category_renders_each_memory_section(tmp_path):
    service = _service(tmp_path)

    rendered = service.render_category(MemoryCategory.ALL)

    assert "个人记忆:" in rendered
    assert "项目记忆:" in rendered
    assert "流程记忆:" in rendered


def test_project_inspection_excludes_unrelated_project_scope(tmp_path):
    service = _service(tmp_path)
    for scope, content in (
        ("project:minicode", "Use main for MiniCode."),
        ("project:other", "Use develop for Other."),
    ):
        service.store.add_memory(MemoryCandidate(
            memory_type=MemoryType.PROJECT_DECISION,
            title="branch decision",
            content=content,
            tags=["branch"],
            source_trace_id="conversation",
            confidence=1.0,
            semantic_key=f"project:branch:{scope}",
            scope=scope,
            status=MemoryStatus.APPROVED,
        ))

    rendered = service.render_category(MemoryCategory.PROJECT)

    assert "Use main for MiniCode." in rendered
    assert "Use develop for Other." not in rendered


def test_analysis_failure_is_auxiliary_and_writes_nothing(tmp_path):
    service = _service(tmp_path)

    assert service.learn_from_turn("I write Python", "Understood.", UnavailableLLM()) == ()
    assert service.store.list_records() == []


def test_explicit_requests_require_explicit_candidates_and_normalize_scope(tmp_path):
    service = _service(tmp_path)
    inferred = MemoryAnalysisCandidate(
        memory_type=MemoryType.PROJECT_DECISION,
        content="The default branch is main.",
        semantic_key="project:default-branch",
        scope="global",
        confidence=0.8,
        importance=0.7,
        explicit=False,
    )

    rejected = service.handle_memory_request(
        "remember the branch",
        AnalysisLLM(MemoryAnalysis(
            operation=MemoryOperation.REMEMBER,
            candidates=[inferred],
        )),
    )

    assert rejected.changed_records == ()
    assert service.store.list_records() == []

    remembered = service.handle_memory_request(
        "remember the branch",
        AnalysisLLM(MemoryAnalysis(
            operation=MemoryOperation.REMEMBER,
            candidates=[inferred.model_copy(update={"explicit": True})],
        )),
    )

    assert remembered.changed_records[0].scope == "project:minicode"
    assert remembered.changed_records[0].title == "Explicit user memory"

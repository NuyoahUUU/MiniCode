"""跨项目记忆隔离验证（Phase 2.1 任务 P1）。

审计结论（必须如实记录，不能夸大）：

* 生产检索使用字面常量 `scope="project"`，**不是真实项目标识**。所有项目的
  项目级记忆共用同一个 `"project"` 值。
* 跨项目隔离的真实来源是**每个 workspace 拥有独立的 `.minicode/minicode.db`**。
  在没有共享 DB 时，项目之间不会互相看到记忆。
* `scope` 只区分 `global` 与 `project` 两类可见性：`global` 对所有项目可见，
  `project` 只在本 DB 内可见。

因此「跨项目隔离已完整验证」是不成立的表述。本文件区分两类测试：

1. 已成立的隔离：不同 workspace（独立 DB）之间不泄漏。
2. 已记录的限制：同一 DB 内无法用 scope 区分两个不同项目的记忆。

补充的还有「相同语义内容在不同项目中的交叉泄漏」检查，防止语义去重逻辑把
两个项目的同名记忆错误合并。
"""

from __future__ import annotations

from pathlib import Path

from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore, memory_semantic_key


def _store(workspace: Path) -> MemoryStore:
    return MemoryStore(SQLiteStore(workspace))


def _remember(
    store: MemoryStore,
    *,
    title: str,
    content: str,
    scope: str,
    semantic_key: str | None = None,
):
    payload: dict[str, object] = {
        "memory_type": "procedural",
        "title": title,
        "content": content,
        "tags": ["pytest"],
        "scope": scope,
        "source_trace_id": f"fixture-{title}",
        "confidence": 0.8,
    }
    if semantic_key is not None:
        payload["semantic_key"] = semantic_key
    return store.add_memory(MemoryCandidate(**payload))


def test_separate_workspaces_do_not_share_project_memory(tmp_path):
    """不同 workspace（独立 DB）之间必须完全隔离。"""
    project_one = tmp_path / "project-one"
    project_two = tmp_path / "project-two"
    project_one.mkdir()
    project_two.mkdir()

    first = _store(project_one)
    _remember(
        first,
        title="project-one-procedure",
        content=(
            "Project one procedure: verification commands: python -m pytest -q"
        ),
        scope="project",
    )

    second = _store(project_two)
    leaked = second.search_memory(
        "project one procedure verification",
        limit=5,
        scope="project",
    )

    assert leaked == [], "另一个项目的 workspace 不能看到本项目记忆"


def test_global_memory_is_visible_to_every_workspace(tmp_path):
    """global scope 按设计对所有项目可见，隔离不能误伤它。"""
    project_one = tmp_path / "project-one"
    project_two = tmp_path / "project-two"
    project_one.mkdir()
    project_two.mkdir()

    for workspace in (project_one, project_two):
        store = _store(workspace)
        _remember(
            store,
            title="global-shared-procedure",
            content=(
                "Global shared procedure: verification commands: "
                "python -m pytest -q"
            ),
            scope="global",
        )
        found = store.search_memory(
            "global shared procedure verification",
            limit=5,
            scope="project",
        )
        assert any(
            item.memory.title == "global-shared-procedure" for item in found
        ), "global 记忆必须对本项目可见"


def test_scope_filter_hides_other_scope_values_within_one_database(tmp_path):
    """同一 DB 内，非 global / 非本项目 scope 的记忆不可见。

    这验证的是 `list_memory` 的过滤规则：`item.scope in {"global", scope}`。
    """
    store = _store(tmp_path)
    _remember(
        store,
        title="other-scope-procedure",
        content=(
            "Other scope procedure: verification commands: python -m pytest -q"
        ),
        scope="another-project-identity",
    )

    scoped = store.search_memory(
        "other scope procedure verification",
        limit=5,
        scope="project",
    )
    assert all(
        item.memory.title != "other-scope-procedure" for item in scoped
    ), "非 global、非当前 scope 的记忆必须被过滤"


def test_project_scope_is_a_constant_not_a_project_identity(tmp_path):
    """已记录的限制：`project` 是字面常量，不能区分两个不同项目。

    生产检索固定使用 `scope="project"`；两个都为 `"project"` 的记忆在同一
    DB 内无法区分归属。真正的隔离依赖每个 workspace 拥有独立 DB。

    本测试用**不同 semantic_key** 写入，避免触发 Supersede（相同 semantic_key
    的后写会取代前一条，这是既有的记忆更新语义，见下一个测试）。
    """
    store = _store(tmp_path)
    _remember(
        store,
        title="identity-a-procedure",
        content="Identity A procedure verification commands: python -m pytest -q",
        scope="project",
        semantic_key=memory_semantic_key(
            memory_type="PROCEDURAL",
            scope="project",
            subject="identity-a",
        ),
    )
    _remember(
        store,
        title="identity-b-procedure",
        content="Identity B procedure verification commands: python -m pytest -q",
        scope="project",
        semantic_key=memory_semantic_key(
            memory_type="PROCEDURAL",
            scope="project",
            subject="identity-b",
        ),
    )

    found = store.search_memory(
        "identity procedure verification",
        limit=5,
        scope="project",
    )
    titles = {item.memory.title for item in found}

    assert titles == {"identity-a-procedure", "identity-b-procedure"}, (
        "同一 DB 内两个不同项目的 project-scope 记忆会同时可见；"
        "scope 字段本身不提供项目身份隔离"
    )


def test_same_semantic_key_write_supersedes_previous_record(tmp_path):
    """既有记忆更新语义：相同 semantic_key 的后写取代前一条。

    这是设计行为，不是缺陷；但它意味着「两个项目的同名记忆」在同一 DB 内
    会互相取代，进一步说明隔离必须依赖独立 DB，而不能依赖 scope 或
    semantic_key。
    """
    store = _store(tmp_path)
    first = _remember(
        store,
        title="identity-a-procedure",
        content="Identity A procedure verification commands: python -m pytest -q",
        scope="project",
    )
    second = _remember(
        store,
        title="identity-b-procedure",
        content="Identity B procedure verification commands: python -m pytest -q",
        scope="project",
    )

    assert first.semantic_key == second.semantic_key
    records = {
        item.title: item.status.value
        for item in store.list_records(include_inactive=True, limit=64)
    }
    assert records["identity-a-procedure"] == "SUPERSEDED"
    assert records["identity-b-procedure"] == "ACTIVE"


def test_identical_semantic_content_in_two_projects_does_not_cross_merge(tmp_path):
    """相同语义内容在不同项目间不得交叉合并或覆盖。"""
    first = _store(tmp_path / "one")
    second = _store(tmp_path / "two")
    (tmp_path / "one").mkdir(exist_ok=True)
    (tmp_path / "two").mkdir(exist_ok=True)
    first = _store(tmp_path / "one")
    second = _store(tmp_path / "two")

    shared_key = memory_semantic_key(
        memory_type="PROCEDURAL",
        scope="project",
        subject="pytest-repair",
    )
    first_record = _remember(
        first,
        title="project-one-verification-order",
        content=(
            "Project one: run the focused test after the patch. "
            "Verification commands: python -m pytest -q"
        ),
        scope="project",
        semantic_key=shared_key,
    )
    second_record = _remember(
        second,
        title="project-two-verification-order",
        content=(
            "Project two: run the focused test before the patch. "
            "Verification commands: python -m pytest -q"
        ),
        scope="project",
        semantic_key=shared_key,
    )

    assert first_record.id != second_record.id
    assert first_record.content.startswith("Project one")
    assert second_record.content.startswith("Project two")

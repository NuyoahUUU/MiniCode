import pytest

from minicode.eval.memory_match_ab import MemoryMatchStrategy, _matched_terms
from minicode.memory.models import MemoryCandidate
from minicode.memory.scoring import MemoryScorer, TermMatchStrategy
from minicode.memory.store import MemoryStore, SQLiteStore


@pytest.mark.parametrize(
    "query,text,expected",
    [
        ("pytest", "运行pytest验证", ("pytest",)),
        ("Rust", "用Rust修复借用错误", ("rust",)),
        ("修复 pytest 失败", "修复pytest失败后验证", ("修复", "pytest", "失败")),
        ("foo_bar", "检查foo_bar变量", ("foo_bar",)),
        ("parseConfig", "调用parseConfig方法", ("parseconfig",)),
        ("_private", "_private2", ()),
        ("_private", "读取_private变量", ("_private",)),
        ("rust", "检查trust结果", ()),
        ("repo", "workflow:repo_summary", ("repo",)),
        ("caf", "café", ()),
        ("pytest", "𠀀pytest𠀁", ("pytest",)),
        ("rust修复", "trust修复", ()),
        ("修复rust", "修复rusty", ()),
    ],
)
def test_shared_matcher_handles_adjacent_cjk_and_identifier_boundaries(query, text, expected):
    assert _matched_terms(query, text, strategy=MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY) == expected


def test_global_boundary_remains_an_explicit_experimental_strategy():
    assert _matched_terms("失败", "失败后验证", strategy=MemoryMatchStrategy.WORD_BOUNDARY) == ()


def test_store_has_explicit_legacy_fallback_without_changing_default(tmp_path):
    store = MemoryStore(SQLiteStore(tmp_path))
    store.add_memory(MemoryCandidate(
        memory_type="procedural", title="deployment", tags=["deployment"],
        content="Deploy the service. Verification commands: python -m pytest -q",
        source_trace_id="fixture", confidence=0.8,
    ))
    query = "rust a borrow"
    assert store.search_memory(query) == []
    legacy = store.search_memory(query, match_strategy=TermMatchStrategy.SUBSTRING)
    assert len(legacy) == 1
    assert legacy[0].matched_terms == ["a"]
    assert store.search_memory(query) == []


def test_string_strategy_is_validated_instead_of_silently_falling_back():
    assert MemoryScorer(strategy="SUBSTRING").strategy is TermMatchStrategy.SUBSTRING
    with pytest.raises(ValueError):
        MemoryScorer(strategy="TYPO")


def test_real_store_preserves_mixed_language_recall(tmp_path):
    store = MemoryStore(SQLiteStore(tmp_path))
    record = store.add_memory(MemoryCandidate(
        memory_type="procedural", title="修复指南", content="运行pytest验证补丁。",
        source_trace_id="fixture", confidence=0.8,
        status="APPROVED",
    ))
    selected = store.search_memory("pytest")
    assert [item.memory.id for item in selected] == [record.id]

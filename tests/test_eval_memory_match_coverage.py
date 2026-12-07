"""匹配策略的扩展覆盖测试（Phase 2.2 任务 P0）。

Phase 2.1 已确认「子串包含」是假阳性根因，并给出候选策略
`CJK_AWARE_WORD_BOUNDARY`。本文件把覆盖扩展到实际编程与多语言场景，
确认新策略不会因 Unicode 边界处理破坏中文、不会误伤代码符号：

* 中文连续文本
* 中英混排
* Python / Java / C++ / Rust 风格标识符
* 单字符标识符
* 下划线变量
* kebab-case
* CamelCase
* 文件路径与扩展名
* 版本号
* 代码符号
* 词根相同但语义不同的词（rust/trust、check/checker）
* 非相关记忆负例

这些测试只断言**匹配语义**，不改动生产行为；生产接入见
`test_memory_phase22_matching.py`。
"""

from __future__ import annotations

import pytest

from minicode.eval.memory_match_ab import (
    MemoryMatchStrategy,
    _matched_terms,
)

CANDIDATE = MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY
LEGACY = MemoryMatchStrategy.SUBSTRING


def _matched(query: str, text: str, strategy=CANDIDATE) -> tuple[str, ...]:
    return _matched_terms(query, text, strategy=strategy)


# --- 中文连续文本 ---------------------------------------------------------


def test_continuous_chinese_text_matches():
    """中文没有空格分隔，候选策略必须保留子串匹配。"""
    matched = _matched("修复 pytest 失败", "修复 pytest 失败后重新验证。")
    assert "修复" in matched
    assert "pytest" in matched
    assert "失败" in matched, "中文词后接中文时必须仍能匹配"


def test_chinese_term_inside_longer_chinese_sentence_matches():
    matched = _matched(
        "检查 配置 文件",
        "在提交前检查 配置 文件 是否完整，并记录结果。",
    )
    assert set(matched) == {"检查", "配置", "文件"}


def test_chinese_only_query_without_spaces():
    matched = _matched("内存泄漏排查", "内存泄漏排查步骤说明。")
    assert "内存泄漏排查" in matched


# --- 中英混排 -------------------------------------------------------------


def test_mixed_chinese_english_matches_both_parts():
    matched = _matched(
        "修复 pytest 的 fixture 报错",
        "修复 pytest 的 fixture 报错后重新运行全部测试。",
    )
    assert "修复" in matched
    assert "pytest" in matched
    assert "fixture" in matched
    assert "报错" in matched


def test_english_token_does_not_match_inside_chinese_text_by_substring():
    """候选策略对拉丁词要求边界；中文文本中的拉丁子串不应误命中。"""
    # "art" 是拉丁词，落在中文语境但作为独立 ASCII 片段出现时仍应匹配；
    # 关键是它不应匹配到 "start" 内部。
    assert "art" not in _matched("art", "start the service")


# --- 语言风格标识符 -------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "text", "expected"),
    [
        # Python 风格
        ("def parse_config", "def parse_config(path): ...", {"def", "parse_config"}),
        # Java / CamelCase：tokenizer 先 casefold，因此比较小写形式
        ("parseConfig method", "The parseConfig method validates input.", {"parseconfig", "method"}),
        # C++ 风格：`::` 是分隔符，push_back 保留为整体
        ("std::vector push_back", "Call std::vector push_back for growth.", {"push_back"}),
        # Rust 风格
        ("let mut value", "let mut value = compute();", {"let", "mut", "value"}),
    ],
)
def test_language_style_identifiers_match(query, text, expected):
    matched = set(_matched(query, text))
    assert expected.issubset(matched), f"{query!r} 应匹配 {expected}，实际 {matched}"


# --- 单字符标识符 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "text", "term"),
    [
        ("C pointer arithmetic", "Use C pointer arithmetic in the parser.", "c"),
        ("R dataframe column", "Select the R dataframe column by name.", "r"),
        ("run x unit test", "The x unit test covers the branch.", "x"),
        ("Go routine", "Start a Go routine for the worker.", "go"),
    ],
)
def test_single_character_identifiers_still_match(query, text, term):
    """编程场景中 C / R / x 等单字符标识符有真实语义，不能被过滤。"""
    assert term in _matched(query, text)


# --- 下划线与 kebab-case --------------------------------------------------


def test_underscore_identifier_matches_whole_token():
    matched = _matched("MAX_RETRY_COUNT setting", "Set MAX_RETRY_COUNT in config.")
    assert "max_retry_count" in matched


def test_kebab_case_identifier_matches_whole_token():
    matched = _matched("enable-broken-tests flag", "Pass enable-broken-tests to CLI.")
    assert "enable-broken-tests" in matched


def test_underscore_token_does_not_match_across_boundary():
    """`foo_bar` 不应匹配 `foo` 或 `bar` 单独出现的位置。"""
    matched = _matched("foo_bar", "the foo and bar values")
    assert matched == ()


# --- 路径与扩展名 ---------------------------------------------------------


def test_file_path_tokens_match_per_segment():
    """tokenizer 按 `[\\w-]+` 切分，`/` 是分隔符，因此路径按段匹配。

    这是既有 tokenizer 语义，本轮不改动；记录它是为了让「路径整体匹配」这类
    期待不会被误认为已实现。
    """
    matched = set(
        _matched(
            "src/utils/parser.py",
            "Edit src/utils/parser.py to fix the bug.",
        )
    )
    assert {"src", "utils", "parser", "py"}.issubset(matched)


def test_file_extension_token_matches_as_segment():
    matched = set(_matched("config.json", "Update config.json with the new setting."))
    assert {"config", "json"}.issubset(matched)


def test_path_segment_does_not_match_unrelated_word():
    """`.py` 不应匹配到 `pyramid` 内部的 `py`——这正是词边界修复的价值。"""
    assert "py" not in _matched("py", "the pyramid scheme")


# --- 版本号 ---------------------------------------------------------------


def test_version_number_matches_per_component():
    """`3.12` 按 `.` 切分为 `3` 与 `12` 两个 token（既有 tokenizer 语义）。"""
    matched = set(
        _matched("upgrade to 3.12", "Upgrade the runtime to 3.12 before release.")
    )
    assert {"3", "12"}.issubset(matched)


def test_version_component_does_not_match_inside_longer_number():
    """`12` 不应匹配 `120`：这是词边界带来的改进。"""
    assert "12" not in _matched("12", "the limit is 120 requests")


# --- 代码符号 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "text", "expected_terms"),
    [
        # 符号本身被 tokenizer 丢弃，但两侧标识符保留
        ("value -> pointer", "Use value -> pointer for access.", {"value", "pointer"}),
        ("a != b", "Compare a != b in the assertion.", {"a", "b"}),
        # **kwargs 中的 kwargs 作为标识符保留
        ("**kwargs parameter", "Accept **kwargs as a parameter in the signature.", {"kwargs", "parameter"}),
    ],
)
def test_code_symbols_are_dropped_but_identifiers_survive(
    query, text, expected_terms
):
    """符号 token 被 `[\\w-]+` 丢弃；相邻标识符必须保留。

    记录既有语义：本轮不改变 tokenizer，只改变匹配判定方式。
    """
    matched = set(_matched(query, text))
    assert expected_terms.issubset(matched), (
        f"{query!r} 应保留 {expected_terms}，实际 {matched}"
    )


# --- 词根相同但语义不同 ---------------------------------------------------


def test_rust_does_not_match_inside_trust():
    """核心假阳性之一：`rust` 不应命中 `trust`。"""
    assert "rust" not in _matched("rust", "trust the borrow checker")


def test_check_does_not_match_inside_checker():
    assert "check" not in _matched("check", "the checker validated input")


def test_borrow_still_matches_as_whole_word():
    assert "borrow" in _matched("borrow", "the borrow checker")


def test_stopword_single_letter_no_longer_matches_arbitrary_text():
    """Phase 2.1 的核心假阳性：`a` 不应命中 `Deploy`。"""
    matched = _matched(
        "repair a Rust borrow checker error",
        "Deploy the service and inspect production logs after release.",
    )
    assert matched == ()


# --- 非相关记忆负例 -------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("repair a Rust borrow checker error", "Deploy the service and monitor logs."),
        ("fix async fixture teardown", "Draft release notes for maintainers."),
        ("tune SQL index", "Format Python source with ruff."),
        ("memory leak in worker", "Update the marketing site copy."),
    ],
)
def test_unrelated_text_produces_no_match(query, text):
    assert _matched(query, text) == ()


def test_legacy_strategy_would_have_matched_the_negative_cases():
    """记录对照：旧策略在这些负例上确实产生假阳性，证明改动的必要性。

    实测：4 个不相关负例中，旧策略命中 2 个（`a`、`in` 这类短词），
    候选策略命中 0 个。
    """
    negative_cases = (
        ("repair a Rust borrow checker error", "Deploy the service and monitor logs."),
        ("fix async fixture teardown", "Draft release notes for maintainers."),
        ("tune SQL index", "Format Python source with ruff."),
        ("memory leak in worker", "Update the marketing site copy."),
    )
    legacy_hits = sum(
        bool(_matched(query, text, strategy=LEGACY))
        for query, text in negative_cases
    )
    candidate_hits = sum(
        bool(_matched(query, text, strategy=CANDIDATE))
        for query, text in negative_cases
    )

    assert legacy_hits == 2, "旧策略应在 2 个负例上产生假阳性"
    assert candidate_hits == 0, "候选策略不应在这些负例上命中"
    assert candidate_hits < legacy_hits

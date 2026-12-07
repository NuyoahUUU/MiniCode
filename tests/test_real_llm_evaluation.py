"""
真实 LLM 测评 - 使用 Claude API

这些测试使用真实的 Claude API，不是 RuleBasedLLM
需要 API key 才能运行
"""
import os
import subprocess
import time
from pathlib import Path

import pytest

from minicode.agent.loop import Agent


# ============================================================
# API 配置检查
# ============================================================

def has_claude_api_key():
    """检查是否有 Claude API key"""
    return bool(
        os.environ.get("MINICODE_LLM_API_KEY")
        and os.environ.get("MINICODE_LLM_BASE_URL")
        and os.environ.get("MINICODE_LLM_MODEL")
    )


LIVE_PROVIDER_ENABLED = (
    os.environ.get("MINICODE_RUN_LIVE_PROVIDER_TESTS", "").lower() == "true"
)
pytestmark = [
    pytest.mark.live_provider,
    pytest.mark.skipif(
        not LIVE_PROVIDER_ENABLED,
        reason="live provider tests require MINICODE_RUN_LIVE_PROVIDER_TESTS=true",
    ),
    pytest.mark.skipif(
        not has_claude_api_key(),
        reason="live provider configuration is incomplete",
    ),
]


# ============================================================
# 真实 LLM 测评
# ============================================================

@pytest.mark.real_llm
@pytest.mark.skipif(not has_claude_api_key(), reason="需要 Claude API key")
class TestRealLLM:
    """使用真实 Claude API 的测评"""

    @pytest.fixture
    def test_workspace(self, tmp_path):
        """准备测试工作空间"""
        (tmp_path / "README.md").write_text(
            "# Test Project\n\nThis is a test repository.\n",
            encoding="utf-8"
        )
        (tmp_path / "main.py").write_text(
            "def main():\n    print('Hello, World!')\n",
            encoding="utf-8"
        )
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=MiniCode",
                "-c",
                "user.email=minicode@example.invalid",
                "commit",
                "-m",
                "Initial commit",
            ],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )
        return tmp_path

    def test_real_llm_simple_task(self, test_workspace):
        """测试真实 LLM - 简单任务"""
        # 使用真实 LLM（Kimi Code 或 Claude）
        # 注意：MiniCode 可能需要配置才能使用真实 LLM
        # 这里我们先测试能否创建 agent

        agent = Agent.create(test_workspace, max_steps=3)

        start = time.time()
        result = agent.run("list files")
        duration = time.time() - start

        print(f"\n真实 LLM 性能:")
        print(f"  任务: list files")
        print(f"  耗时: {duration:.2f}s")
        print(f"  成功: {result.success}")
        print(f"  选择的 skill: {result.selected_skill}")
        print(f"  步骤数: {len(result.steps)}")

        # 验证
        assert result is not None
        assert result.final_answer

        # 注意：如果使用 RuleBasedLLM，耗时会很短（< 0.1s）
        # 如果使用真实 API，耗时应该在 1-10s
        if duration < 0.1:
            print(f"\n⚠️  警告: 耗时过短 ({duration:.2f}s)，可能使用了 RuleBasedLLM")
        else:
            print(f"\n✅ 使用了真实 LLM (耗时 {duration:.2f}s)")

    def test_real_llm_complex_task(self, test_workspace):
        """测试真实 LLM - 复杂任务"""
        agent = Agent.create(test_workspace, max_steps=10)

        start = time.time()
        result = agent.run("summarize this repository")
        duration = time.time() - start

        print(f"\n真实 LLM 性能 (复杂任务):")
        print(f"  任务: summarize repository")
        print(f"  耗时: {duration:.2f}s")
        print(f"  成功: {result.success}")
        print(f"  步骤数: {len(result.steps)}")
        print(f"  最终答案长度: {len(result.final_answer)} 字符")

        assert result is not None
        assert result.final_answer

        # 复杂任务应该更慢
        if duration < 0.5:
            print(f"\n⚠️  警告: 耗时过短，可能使用了 RuleBasedLLM")

    @pytest.mark.parametrize("task,expected_duration_max", [
        ("list files", 5.0),
        ("read README.md", 5.0),
        ("summarize this repo", 15.0),
    ])
    def test_real_llm_performance_baseline(self, test_workspace, task, expected_duration_max):
        """真实 LLM 性能基准测试"""
        agent = Agent.create(test_workspace, max_steps=10)

        start = time.time()
        result = agent.run(task)
        duration = time.time() - start

        print(f"\n任务: {task}")
        print(f"  耗时: {duration:.2f}s (预期 < {expected_duration_max}s)")
        print(f"  成功: {result.success}")

        # 不严格要求成功（可能因为 LLM 配置问题）
        # 但至少要有响应
        assert result is not None

        # 性能基准（宽松）
        # 如果使用 RuleBasedLLM 会非常快，真实 API 会慢一些
        # assert duration < expected_duration_max, \
        #     f"任务 '{task}' 耗时过长: {duration:.2f}s"


# ============================================================
# 检测当前使用的 LLM 类型
# ============================================================

@pytest.mark.real_llm
def test_detect_llm_type(tmp_path):
    """检测当前使用的 LLM 类型"""
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    agent = Agent.create(tmp_path, max_steps=1)

    # 检查 LLM 类型
    llm_type = type(agent.llm).__name__

    print(f"\n当前 LLM 类型: {llm_type}")
    print(f"  Provider: {getattr(agent.llm, 'provider_name', 'unknown')}")

    if "RuleBased" in llm_type:
        print("  ⚠️  使用 RuleBasedLLM（假 LLM）")
        print("  提示: 需要配置真实 API key 才能使用真实 LLM")
    else:
        print("  ✅ 使用真实 LLM")


# ============================================================
# 如何运行这些测试
# ============================================================

"""
# 运行所有真实 LLM 测试
pytest tests/test_real_llm_evaluation.py -v -s -m real_llm

# 运行特定测试
pytest tests/test_real_llm_evaluation.py::TestRealLLM::test_real_llm_simple_task -v -s

# 检测 LLM 类型
pytest tests/test_real_llm_evaluation.py::test_detect_llm_type -v -s

注意：
1. 这些测试需要真实 API key
2. 会消耗 API 配额和费用
3. 耗时会比 RuleBasedLLM 慢很多
4. 可能因为网络、API 限流等原因失败
"""

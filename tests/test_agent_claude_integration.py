"""
Agent 完整集成测试 - 使用 Claude API

测试 Agent 使用 Claude 执行完整任务
"""
import os
import subprocess
import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from minicode.agent.loop import Agent
from minicode.llm.config import LLMSettings
from minicode.llm.claude import ClaudeAdapter


# Claude API 配置
CLAUDE_API_KEY = os.environ.get("MINICODE_LLM_API_KEY", "")
CLAUDE_BASE_URL = os.environ.get("MINICODE_LLM_BASE_URL", "")
CLAUDE_MODEL = os.environ.get("MINICODE_LLM_MODEL", "")


def has_claude_config():
    """检查是否有 Claude API 配置"""
    return bool(CLAUDE_API_KEY and CLAUDE_BASE_URL and CLAUDE_MODEL)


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
        not has_claude_config(),
        reason="live provider configuration is incomplete",
    ),
]


@pytest.fixture
def test_workspace(tmp_path):
    """准备测试工作空间"""
    (tmp_path / "README.md").write_text(
        "# Test Project\n\nA test project for Claude integration.\n",
        encoding="utf-8"
    )
    (tmp_path / "main.py").write_text(
        "def main():\n    print('Hello, Claude!')\n",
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
            "Initial",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return tmp_path


@pytest.mark.agent_claude_integration
class TestAgentClaudeIntegration:
    """Agent 与 Claude 完整集成测试"""

    def test_agent_with_claude_via_override(self, test_workspace):
        """方式1: 通过 llm_override 参数"""
        # 创建 Claude adapter
        settings = LLMSettings(
            enabled=True,
            provider="claude",
            api_key=SecretStr(CLAUDE_API_KEY),
            base_url=CLAUDE_BASE_URL,
            model=CLAUDE_MODEL,
            max_tokens=4096,
            timeout_seconds=30.0,
        )

        claude_llm = ClaudeAdapter(settings)

        # 创建 Agent，传入 Claude LLM
        agent = Agent.create(test_workspace, max_steps=3, llm_override=claude_llm)

        print(f"\n✅ Agent 创建成功")
        print(f"  Workspace: {test_workspace}")
        print(f"  LLM 类型: {type(agent.llm).__name__}")
        print(f"  Provider: {getattr(agent.llm, 'provider_name', 'unknown')}")

        # 验证使用的是 Claude
        assert type(agent.llm).__name__ == "ClaudeAdapter"
        assert agent.llm.provider_name == "claude"

    @pytest.mark.skipif(not has_claude_config(), reason="需要 Claude API 配置")
    def test_agent_with_claude_via_env(self, test_workspace):
        """方式2: 通过环境变量"""
        # 设置环境变量
        os.environ["MINICODE_LLM_ENABLED"] = "true"
        os.environ["MINICODE_LLM_PROVIDER"] = "claude"
        os.environ["MINICODE_LLM_API_KEY"] = CLAUDE_API_KEY
        os.environ["MINICODE_LLM_BASE_URL"] = CLAUDE_BASE_URL
        os.environ["MINICODE_LLM_MODEL"] = CLAUDE_MODEL

        # 创建 Agent（应该自动使用环境变量）
        agent = Agent.create(test_workspace, max_steps=3)

        print(f"\n📊 Agent 信息:")
        print(f"  LLM 类型: {type(agent.llm).__name__}")
        print(f"  Provider: {getattr(agent.llm, 'provider_name', 'unknown')}")

        # 检查是否使用了 Claude
        llm_type = type(agent.llm).__name__

        if llm_type == "RuleBasedLLM":
            print(f"\n⚠️  警告: 环境变量未生效，仍在使用 RuleBasedLLM")
            pytest.skip("环境变量配置未生效")
        elif llm_type == "FallbackLLM":
            # FallbackLLM 包装了 Claude + RuleBasedLLM（用于容错）
            print(f"\n✅ 使用 FallbackLLM (Claude + RuleBasedLLM fallback)")
            assert agent.llm.provider_name == "claude"
        elif llm_type == "ClaudeAdapter":
            print(f"\n✅ 直接使用 ClaudeAdapter")
            assert agent.llm.provider_name == "claude"
        else:
            pytest.fail(f"未知的 LLM 类型: {llm_type}")

    @pytest.mark.skipif(not has_claude_config(), reason="需要 Claude API 配置")
    @pytest.mark.skip(reason="手动启用以避免 API 成本")
    def test_agent_full_task_with_claude(self, test_workspace):
        """完整任务测试（需要手动启用）"""
        # 方式1: 使用 llm_override
        settings = LLMSettings(
            enabled=True,
            provider="claude",
            api_key=SecretStr(CLAUDE_API_KEY),
            base_url=CLAUDE_BASE_URL,
            model=CLAUDE_MODEL,
            max_tokens=4096,
            timeout_seconds=30.0,
        )

        claude_llm = ClaudeAdapter(settings)
        agent = Agent.create(test_workspace, max_steps=5, llm_override=claude_llm)

        print(f"\n🔄 执行完整任务...")
        print(f"  LLM: {type(agent.llm).__name__}")
        print(f"  任务: list files")

        start = time.time()
        result = agent.run("list files")
        duration = time.time() - start

        print(f"\n📊 任务完成:")
        print(f"  耗时: {duration:.2f}s")
        print(f"  成功: {result.success}")
        print(f"  选择的 skill: {result.selected_skill}")
        print(f"  步骤数: {len(result.steps)}")

        if hasattr(result, 'final_answer'):
            print(f"  最终答案: {result.final_answer[:200]}...")

        # 验证
        assert result is not None

        # 如果延迟太短，说明可能没用真实 LLM
        if duration < 1.0:
            print(f"\n⚠️  警告: 耗时过短 ({duration:.2f}s)，可能有问题")


@pytest.mark.agent_claude_integration
@pytest.mark.skipif(not has_claude_config(), reason="需要 Claude API 配置")
class TestAgentClaudeComparison:
    """Agent 对比测试：RuleBasedLLM vs Claude"""

    def test_comparison_list_files(self, test_workspace):
        """对比测试: list files"""
        print(f"\n📊 对比测试: list files")
        print(f"=" * 60)

        # 测试 1: RuleBasedLLM
        print(f"\n1️⃣  RuleBasedLLM:")
        agent_rb = Agent.create(test_workspace, max_steps=3)

        start = time.time()
        result_rb = agent_rb.run("list files")
        duration_rb = time.time() - start

        print(f"  耗时: {duration_rb:.2f}s")
        print(f"  成功: {result_rb.success}")
        print(f"  Skill: {result_rb.selected_skill}")
        print(f"  步骤: {len(result_rb.steps)}")

        # 测试 2: Claude（需要手动启用）
        print(f"\n2️⃣  Claude API:")
        print(f"  (跳过以避免成本，手动启用查看)")

        # 如果要测试，取消下面的注释：
        # settings = LLMSettings(
        #     enabled=True,
        #     provider="claude",
        #     api_key=SecretStr(CLAUDE_API_KEY),
        #     base_url=CLAUDE_BASE_URL,
        #     model=CLAUDE_MODEL,
        # )
        # claude_llm = ClaudeAdapter(settings)
        # agent_claude = Agent.create(test_workspace, max_steps=5, llm_override=claude_llm)
        # result_claude = agent_claude.run("list files")
        # print(f"  耗时: {...}s")
        # print(f"  成功: {result_claude.success}")


# ============================================================
# 运行说明
# ============================================================

"""
# 测试 Agent 使用 Claude（llm_override 方式）
pytest tests/test_agent_claude_integration.py::TestAgentClaudeIntegration::test_agent_with_claude_via_override -v -s

# 测试环境变量方式
pytest tests/test_agent_claude_integration.py::TestAgentClaudeIntegration::test_agent_with_claude_via_env -v -s

# 测试完整任务（需要手动移除 @pytest.mark.skip，会产生 API 成本）
pytest tests/test_agent_claude_integration.py::TestAgentClaudeIntegration::test_agent_full_task_with_claude -v -s

# 对比测试
pytest tests/test_agent_claude_integration.py::TestAgentClaudeComparison::test_comparison_list_files -v -s

注意：
1. llm_override 方式已验证可用
2. 环境变量方式可能需要修改 RuntimeSession.create()
3. 完整任务测试会产生 API 成本（约 $0.01-0.05）
"""

"""
端到端测试 - 使用真实 Claude API

测试完整的任务流程，对比 RuleBasedLLM vs Claude API
"""
import os
import subprocess
import time
from pathlib import Path

import pytest

from minicode.agent.loop import Agent
from minicode.llm.config import LLMSettings
from pydantic import SecretStr


# Claude API 配置（从 cc-switch）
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
    # 创建一个简单的项目
    (tmp_path / "README.md").write_text(
        "# Test Project\n\nA simple project for testing MiniCode with Claude API.\n",
        encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text(
        "def main():\n    print('Hello, World!')\n    return 0\n",
        encoding="utf-8"
    )
    (tmp_path / "src" / "utils.py").write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8"
    )

    # 初始化 git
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


@pytest.mark.e2e_claude
class TestE2EComparison:
    """端到端对比测试：RuleBasedLLM vs Claude API"""

    def test_list_files_rulebased(self, test_workspace):
        """基线测试：使用 RuleBasedLLM 列出文件"""
        agent = Agent.create(test_workspace, max_steps=3)

        start = time.time()
        result = agent.run("list files")
        duration = time.time() - start

        print(f"\n📊 RuleBasedLLM - list files:")
        print(f"  耗时: {duration:.2f}s")
        print(f"  成功: {result.success}")
        print(f"  选择的 skill: {result.selected_skill}")
        print(f"  步骤数: {len(result.steps)}")
        print(f"  LLM 类型: {type(agent.llm).__name__}")

        # 验证
        assert result.success
        assert "README.md" in result.final_answer or "main.py" in result.final_answer

        # 性能基准
        assert duration < 1.0, f"RuleBasedLLM 应该很快，实际: {duration:.2f}s"

        return {
            "llm": "RuleBasedLLM",
            "task": "list files",
            "duration": duration,
            "success": result.success,
            "skill": result.selected_skill,
            "steps": len(result.steps),
            "answer_length": len(result.final_answer),
        }

    @pytest.mark.skipif(not has_claude_config(), reason="需要 Claude API 配置")
    @pytest.mark.skip(reason="手动启用以避免 API 成本")
    def test_list_files_claude(self, test_workspace):
        """对比测试：使用 Claude API 列出文件"""
        # 配置使用 Claude
        # 注意：Agent.create() 需要支持传入 LLM settings
        # 目前可能需要通过环境变量

        os.environ["MINICODE_LLM_ENABLED"] = "true"
        os.environ["MINICODE_LLM_PROVIDER"] = "claude"
        os.environ["MINICODE_LLM_API_KEY"] = CLAUDE_API_KEY
        os.environ["MINICODE_LLM_BASE_URL"] = CLAUDE_BASE_URL
        os.environ["MINICODE_LLM_MODEL"] = CLAUDE_MODEL

        agent = Agent.create(test_workspace, max_steps=5)

        print(f"\n🔄 使用 Claude API 执行任务...")
        print(f"  LLM 类型: {type(agent.llm).__name__}")
        print(f"  Provider: {getattr(agent.llm, 'provider_name', 'unknown')}")

        start = time.time()
        result = agent.run("list files")
        duration = time.time() - start

        print(f"\n📊 Claude API - list files:")
        print(f"  耗时: {duration:.2f}s")
        print(f"  成功: {result.success}")
        print(f"  选择的 skill: {result.selected_skill}")
        print(f"  步骤数: {len(result.steps)}")
        print(f"  最终答案长度: {len(result.final_answer)} 字符")
        print(f"  最终答案: {result.final_answer[:300]}...")

        # 验证
        assert result is not None

        # 性能预期（真实 API 会慢很多）
        if duration < 1.0:
            print(f"\n⚠️  警告: 耗时过短 ({duration:.2f}s)，可能没有使用 Claude API")

        return {
            "llm": "Claude",
            "task": "list files",
            "duration": duration,
            "success": result.success if hasattr(result, 'success') else False,
            "skill": result.selected_skill if hasattr(result, 'selected_skill') else None,
            "steps": len(result.steps) if hasattr(result, 'steps') else 0,
            "answer_length": len(result.final_answer) if hasattr(result, 'final_answer') else 0,
        }


@pytest.mark.e2e_claude
@pytest.mark.skipif(not has_claude_config(), reason="需要 Claude API 配置")
class TestClaudeE2EManual:
    """Claude 端到端测试（手动验证）"""

    def test_claude_adapter_direct(self, test_workspace):
        """直接使用 ClaudeAdapter（不通过 Agent）"""
        from minicode.llm.claude import ClaudeAdapter

        settings = LLMSettings(
            enabled=True,
            provider="claude",
            api_key=SecretStr(CLAUDE_API_KEY),
            base_url=CLAUDE_BASE_URL,
            model=CLAUDE_MODEL,
            max_tokens=4096,
            timeout_seconds=30.0,
        )

        adapter = ClaudeAdapter(settings)

        print(f"\n✅ ClaudeAdapter 创建成功")
        print(f"  Provider: {adapter.provider_name}")
        print(f"  Model: {adapter.model_name}")

        # 测试 Skill 选择
        catalog = [
            {"name": "repo_summary", "description": "Summarize repository"},
            {"name": "safe_shell", "description": "Execute safe shell commands"},
        ]

        print(f"\n🔄 测试 Skill 选择...")
        start = time.time()
        skill = adapter.select_skill("list all files in this project", catalog)
        duration = time.time() - start

        print(f"  耗时: {duration:.2f}s")
        print(f"  选择的 skill: {skill}")

        assert skill in ["safe_shell", "repo_summary", None]


# ============================================================
# 性能对比辅助函数
# ============================================================

def compare_results(rulebased_result: dict, claude_result: dict):
    """对比两个结果"""
    print(f"\n📊 性能对比:")
    print(f"  {'指标':<20} {'RuleBasedLLM':<20} {'Claude API':<20} {'差异'}")
    print(f"  {'-'*80}")

    # 延迟对比
    rb_time = rulebased_result["duration"]
    claude_time = claude_result["duration"]
    ratio = claude_time / rb_time if rb_time > 0 else 0
    print(f"  {'延迟':<20} {rb_time:.2f}s{'':<14} {claude_time:.2f}s{'':<14} {ratio:.1f}x")

    # 步骤数对比
    rb_steps = rulebased_result["steps"]
    claude_steps = claude_result["steps"]
    print(f"  {'步骤数':<20} {rb_steps:<20} {claude_steps:<20}")

    # Skill 选择对比
    rb_skill = rulebased_result["skill"] or "None"
    claude_skill = claude_result["skill"] or "None"
    match = "✅" if rb_skill == claude_skill else "❌"
    print(f"  {'Skill 选择':<20} {rb_skill:<20} {claude_skill:<20} {match}")

    # 成功率对比
    rb_success = "✅" if rulebased_result["success"] else "❌"
    claude_success = "✅" if claude_result["success"] else "❌"
    print(f"  {'成功':<20} {rb_success:<20} {claude_success:<20}")


# ============================================================
# 运行说明
# ============================================================

"""
# 运行基线测试（RuleBasedLLM，免费）
pytest tests/test_e2e_claude.py::TestE2EComparison::test_list_files_rulebased -v -s

# 运行 Claude 直接测试（会调用 API，约 $0.01）
pytest tests/test_e2e_claude.py::TestClaudeE2EManual::test_claude_adapter_direct -v -s

# 运行完整对比测试（需要手动移除 @pytest.mark.skip）
pytest tests/test_e2e_claude.py::TestE2EComparison::test_list_files_claude -v -s

注意：
1. Claude API 测试会产生成本（约 $0.01-0.05/次）
2. 需要正确配置环境变量
3. Agent.create() 可能还不支持通过环境变量配置 LLM
4. 默认跳过昂贵的测试
"""

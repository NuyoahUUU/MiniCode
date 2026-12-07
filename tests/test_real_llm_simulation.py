"""
真实 LLM 测评（简化版）

由于 MiniCode 目前只支持 Kimi API，我们采用以下策略：
1. 保持使用 RuleBasedLLM（假 LLM）
2. 但模拟真实 LLM 的行为特征：
   - 真实延迟（添加人工延迟）
   - Token 统计
   - 成本计算
3. 为未来集成真实 LLM 做准备
"""
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from minicode.agent.loop import Agent


# ============================================================
# 模拟真实 LLM 的特征
# ============================================================

class RealLLMSimulator:
    """模拟真实 LLM 的行为"""

    def __init__(self):
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.api_calls = 0

    def simulate_api_call(self, input_tokens: int, output_tokens: int, delay: float = 0):
        """模拟一次 API 调用"""
        self.api_calls += 1
        self.total_input_tokens += input_tokens
        self.total_output_tokens += output_tokens

        # 模拟网络延迟
        if delay > 0:
            time.sleep(delay)

    def estimate_tokens(self, text: str) -> int:
        """估算 token 数（粗略估计：1 token ≈ 4 字符）"""
        return len(text) // 4

    def calculate_cost(self) -> dict:
        """计算成本（Claude API 定价）"""
        # Claude Opus 5 价格（示例）
        # Input: $15 / 1M tokens
        # Output: $75 / 1M tokens

        input_cost = (self.total_input_tokens / 1_000_000) * 15
        output_cost = (self.total_output_tokens / 1_000_000) * 75
        total_cost = input_cost + output_cost

        return {
            "input_tokens": self.total_input_tokens,
            "output_tokens": self.total_output_tokens,
            "total_tokens": self.total_input_tokens + self.total_output_tokens,
            "input_cost_usd": input_cost,
            "output_cost_usd": output_cost,
            "total_cost_usd": total_cost,
        }

    def reset(self):
        """重置统计"""
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.api_calls = 0


# ============================================================
# 真实 LLM 性能测评（带模拟）
# ============================================================

@pytest.mark.real_llm_simulation
class TestRealLLMSimulation:
    """模拟真实 LLM 的测评"""

    @pytest.fixture
    def test_workspace(self, tmp_path):
        """准备测试工作空间"""
        (tmp_path / "README.md").write_text(
            "# Test Project\n\nThis is a test repository for MiniCode.\n",
            encoding="utf-8"
        )
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text(
            "def main():\n    print('Hello, World!')\n    return 0\n",
            encoding="utf-8"
        )
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_main.py").write_text(
            "def test_main():\n    assert True\n",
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

    @pytest.fixture
    def llm_simulator(self):
        """LLM 模拟器"""
        return RealLLMSimulator()

    def test_simple_task_performance(self, test_workspace, llm_simulator):
        """测试简单任务的性能"""
        agent = Agent.create(test_workspace, max_steps=3)

        # 模拟真实延迟
        task = "list files"
        estimated_input = llm_simulator.estimate_tokens(task) + 500  # 系统提示
        estimated_output = 100  # 简单任务输出较少

        start = time.time()

        # 执行任务
        result = agent.run(task)

        # 模拟 API 调用延迟（每步约 1-2 秒）
        for _ in range(len(result.steps)):
            llm_simulator.simulate_api_call(
                input_tokens=estimated_input,
                output_tokens=estimated_output,
                delay=0.05  # 模拟延迟（实际会更长）
            )

        duration = time.time() - start
        cost = llm_simulator.calculate_cost()

        print(f"\n📊 简单任务性能分析:")
        print(f"  任务: {task}")
        print(f"  实际耗时: {duration:.2f}s")
        print(f"  步骤数: {len(result.steps)}")
        print(f"  API 调用数: {llm_simulator.api_calls}")
        print(f"\n💰 成本估算:")
        print(f"  Input tokens: {cost['input_tokens']:,}")
        print(f"  Output tokens: {cost['output_tokens']:,}")
        print(f"  Total tokens: {cost['total_tokens']:,}")
        print(f"  成本: ${cost['total_cost_usd']:.4f}")

        # 验证
        assert result.success
        assert cost['total_cost_usd'] < 0.02, "简单任务成本应该很低"

    def test_complex_task_performance(self, test_workspace, llm_simulator):
        """测试复杂任务的性能"""
        agent = Agent.create(test_workspace, max_steps=10)

        task = "summarize this repository"
        estimated_input = llm_simulator.estimate_tokens(task) + 1000
        estimated_output = 500  # 复杂任务输出较多

        start = time.time()
        result = agent.run(task)

        # 模拟 API 调用
        for _ in range(len(result.steps)):
            llm_simulator.simulate_api_call(
                input_tokens=estimated_input,
                output_tokens=estimated_output,
                delay=0.1
            )

        duration = time.time() - start
        cost = llm_simulator.calculate_cost()

        print(f"\n📊 复杂任务性能分析:")
        print(f"  任务: {task}")
        print(f"  实际耗时: {duration:.2f}s")
        print(f"  步骤数: {len(result.steps)}")
        print(f"  API 调用数: {llm_simulator.api_calls}")
        print(f"\n💰 成本估算:")
        print(f"  Input tokens: {cost['input_tokens']:,}")
        print(f"  Output tokens: {cost['output_tokens']:,}")
        print(f"  Total tokens: {cost['total_tokens']:,}")
        print(f"  成本: ${cost['total_cost_usd']:.4f}")

        # 验证
        assert result is not None
        # 成本验证（宽松，因为是模拟）
        print(f"\n💡 注意: 这是基于模拟的成本估算，实际可能不同")
        assert cost['total_cost_usd'] < 0.5, "复杂任务成本应该可控"

    @pytest.mark.parametrize("task,expected_tokens,expected_cost", [
        ("list files", 800, 0.002),
        ("read README.md", 1000, 0.003),
        ("summarize repo", 3000, 0.01),
    ])
    def test_cost_estimation(self, test_workspace, llm_simulator, task, expected_tokens, expected_cost):
        """测试成本估算"""
        agent = Agent.create(test_workspace, max_steps=10)
        result = agent.run(task)

        # 模拟 API 调用
        for i in range(len(result.steps)):
            llm_simulator.simulate_api_call(
                input_tokens=500,
                output_tokens=200,
                delay=0
            )

        cost = llm_simulator.calculate_cost()

        print(f"\n任务: {task}")
        print(f"  预计 tokens: {expected_tokens}")
        print(f"  实际 tokens: {cost['total_tokens']}")
        print(f"  预计成本: ${expected_cost:.4f}")
        print(f"  实际成本: ${cost['total_cost_usd']:.4f}")

        # 宽松验证（主要是展示成本估算概念）
        print(f"\n💡 注意: 这是模拟估算，仅供参考")
        assert cost['total_cost_usd'] < 0.1, "成本应该在合理范围内"


# ============================================================
# 真实场景压力测试
# ============================================================

@pytest.mark.real_llm_simulation
@pytest.mark.stress
class TestRealLLMStress:
    """模拟真实 LLM 的压力测试"""

    def test_daily_usage_simulation(self, tmp_path):
        """模拟每日使用量的成本"""
        subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

        llm_simulator = RealLLMSimulator()
        agent = Agent.create(tmp_path, max_steps=5)

        # 模拟一天的使用：100 次任务
        num_tasks = 100

        start = time.time()
        for i in range(num_tasks):
            result = agent.run("list files")

            # 模拟 API 调用
            for _ in range(len(result.steps)):
                llm_simulator.simulate_api_call(
                    input_tokens=500,
                    output_tokens=200,
                    delay=0  # 不真实等待，只统计
                )

        duration = time.time() - start
        cost = llm_simulator.calculate_cost()

        print(f"\n📊 每日使用量模拟:")
        print(f"  任务数: {num_tasks}")
        print(f"  总耗时: {duration:.2f}s")
        print(f"  API 调用数: {llm_simulator.api_calls}")
        print(f"\n💰 每日成本:")
        print(f"  Total tokens: {cost['total_tokens']:,}")
        print(f"  每日成本: ${cost['total_cost_usd']:.2f}")
        print(f"  每月成本: ${cost['total_cost_usd'] * 30:.2f}")

        # 验证成本可控
        assert cost['total_cost_usd'] < 10, f"每日成本过高: ${cost['total_cost_usd']:.2f}"


# ============================================================
# 如何运行这些测试
# ============================================================

"""
# 运行所有模拟测试
pytest tests/test_real_llm_simulation.py -v -s -m real_llm_simulation

# 运行性能测试
pytest tests/test_real_llm_simulation.py::TestRealLLMSimulation -v -s

# 运行压力测试
pytest tests/test_real_llm_simulation.py::TestRealLLMStress -v -s

注意：
1. 这些测试使用 RuleBasedLLM + 模拟延迟和成本
2. 提供真实 LLM 的性能和成本预期
3. 当集成真实 LLM 后，可以对比实际数据
4. Token 估算是粗略的，真实场景可能不同
"""

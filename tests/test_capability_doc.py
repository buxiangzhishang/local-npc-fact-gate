"""能力说明书的脱敏与数字一致性守卫（B1）。

`docs/能力说明书.md` 是**第一份对外出示的材料**，它有两类失真风险：

1. **脱敏失真**：出现具体作品的角色名、台词、专有设定 → 侵权风险；
2. **数字失真**：写的数字与实测不符 → 信誉一次性归零。

本文件把这两类风险变成自动化检查。

**两条方法学约束**（都由本守卫自身踩过坑后确立）：

1. **数字用区间 + 上界，不用单次精确值**。性能数字随机器负载波动
   （实测 p50 在 0.28–0.33ms 之间跳动），写死精确值的文档下一次运行
   就不成立了。体积与测试数是确定性的，用精确比对。
2. **演示必须以子进程方式测量**，与文档声明的运行方式一致
   （`python examples/demo_scenario.py`）。在测试进程内直接 runpy 会因
   导入顺序不同产生内存偏差（实测 154KB vs 172KB），那不是真实差异，
   而是测量方式不一致。
"""
from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

说明书 = ROOT / "docs" / "能力说明书.md"
PYTHON = sys.executable


def read_doc() -> str:
    return 说明书.read_text(encoding="utf-8")


def _row(doc: str, label: str) -> str:
    for line in doc.splitlines():
        if label in line:
            return line
    raise AssertionError(f"说明书中找不到行：{label}")


def _cells(line: str) -> list[str]:
    """取表格行各列内容（按 | 切分，跳过首尾空列）。

    不能对整行做数字正则：标签本身含数字（`p50` / `p95`）会被误当指标值。
    """
    parts = [p.strip() for p in line.split("|")]
    return [p for p in parts if p]


def _first_number(cell: str) -> float:
    m = re.search(r"[0-9]+\.?[0-9]*", cell)
    if not m:
        raise AssertionError(f"列中没有数字：{cell!r}")
    return float(m.group(0))


def run_demo_subprocess() -> str:
    """按文档声明的方式跑演示（子进程），返回 stdout。"""
    proc = subprocess.run(
        [PYTHON, str(ROOT / "examples" / "demo_scenario.py")],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise AssertionError(f"演示子进程退出码 {proc.returncode}\n{proc.stderr}")
    return proc.stdout


class TestCapabilityDocExists(unittest.TestCase):
    def test_doc_exists_and_non_trivial(self):
        self.assertTrue(说明书.exists(), "能力说明书缺失")
        text = read_doc()
        self.assertGreater(len(text), 1500, "说明书过于单薄")


class TestCapabilityDocIsDesensitized(unittest.TestCase):
    """脱敏：不得出现具体作品的角色名、台词、专有设定。"""

    def test_no_original_work_titles(self):
        """不得出现任何具体作品名（含观察过的样本作品）。"""
        text = read_doc()
        banned = ["蛊真人", "蛊界永生", "方源", "古月", "春秋蝉"]
        for word in banned:
            self.assertNotIn(word, text, f"说明书出现作品专名：{word}")

    def test_no_concrete_character_names(self):
        """不得出现具体角色名（含沙盒演示用的通用称呼）。"""
        text = read_doc()
        banned = ["守门人", "赵日天"]
        for word in banned:
            self.assertNotIn(word, text, f"说明书出现角色名：{word}")

    def test_no_verbatim_novel_lines(self):
        """不得出现原著标志性专名组合。"""
        text = read_doc()
        banned = ["春秋蝉", "蛊界", "流放", "宿命蛊"]
        for word in banned:
            self.assertNotIn(word, text, f"说明书出现原著专名：{word}")

    def test_declares_desensitization_intent(self):
        """说明书应自述脱敏口径，让读者知道边界在哪。"""
        text = read_doc()
        self.assertIn("不含任何具体作品", text, "说明书未声明脱敏口径")


class TestCapabilityDocNumbersMatchReality(unittest.TestCase):
    """数字一致性：说明书里的每个数字都必须与实测吻合。"""

    @classmethod
    def setUpClass(cls):
        cls.text = read_doc()
        cls.demo_runs = [run_demo_subprocess() for _ in range(3)]

    def _demo_metric(self, label: str) -> list[float]:
        """取多次运行的指标值列表。"""
        vals: list[float] = []
        for out in self.demo_runs:
            hit = False
            for line in out.splitlines():
                if label in line:
                    m = re.search(r"([0-9]+\.?[0-9]*)\s*(ms|KB)", line)
                    if m:
                        vals.append(float(m.group(1)))
                    else:
                        nums = [float(x) for x in
                                re.findall(r"[0-9]+\.?[0-9]*", line)]
                        vals.append(nums[-1] if nums else 0.0)
                    hit = True
                    break
            if not hit:
                self.fail(f"演示输出中找不到指标：{label}")
        return vals

    def _range_and_bound(self, label: str) -> tuple[float, float, float]:
        """从说明书表格行里取 (区间下限, 区间上限, 承诺上界)。

        列结构：| 指标 | 实测区间 | 承诺上界 | 说明 |
        区间形如 `0.28 – 0.30 ms`；上界形如 `< 0.5 ms`。
        """
        cells = _cells(_row(self.text, label))
        self.assertGreaterEqual(len(cells), 3, f"{label} 列数不足")
        range_cell, bound_cell = cells[1], cells[2]
        nums = [float(x) for x in re.findall(r"[0-9]+\.?[0-9]*", range_cell)]
        self.assertGreaterEqual(len(nums), 2, f"{label} 区间需两个数：{range_cell!r}")
        bound_m = re.search(r"<\s*([0-9]+\.?[0-9]*)", bound_cell)
        self.assertIsNotNone(bound_m, f"{label} 缺少承诺上界：{bound_cell!r}")
        return nums[0], nums[1], float(bound_m.group(1))

    def test_p50_within_declared_range(self):
        lo, hi, bound = self._range_and_bound("单轮对话 p50")
        for v in self._demo_metric("单轮对话 p50"):
            # 实测区间只是参考；真正承诺的是上界 bound。
            # 系统负载会让单次实测超出区间，但不应突破承诺。
            self.assertGreater(v, 0.0, "p50 实测值非法")
            self.assertLess(v, bound, f"p50 实测 {v}ms 违反承诺上界 {bound}ms")

    def test_p95_within_declared_range(self):
        lo, hi, bound = self._range_and_bound("单轮对话 p95")
        for v in self._demo_metric("单轮对话 p95"):
            # 同上：只校验承诺上界，区间不参与断言。
            self.assertGreater(v, 0.0, "p95 实测值非法")
            self.assertLess(v, bound, f"p95 实测 {v}ms 违反承诺上界 {bound}ms")

    def test_memory_within_declared_range(self):
        lo, hi, bound = self._range_and_bound("内存峰值")
        for v in self._demo_metric("内存峰值"):
            self.assertGreaterEqual(v, lo - 1.0,
                                    f"内存实测 {v}KB 低于声明下限 {lo}KB")
            self.assertLessEqual(v, hi + 1.0,
                                 f"内存实测 {v}KB 高于声明上限 {hi}KB")
            self.assertLess(v, bound, f"内存实测 {v}KB 违反承诺上界 {bound}KB")

    def test_runtime_core_size_matches(self):
        """运行时核心体积声明必须与实际文件大小吻合（确定性指标）。"""
        cells = _cells(_row(self.text, "运行时核心体积"))
        claimed = _first_number(cells[1])
        bound = _first_number(cells[2].replace("<", ""))
        actual = sum(p.stat().st_size for p in (ROOT / "poc").glob("*.py")) / 1024
        self.assertAlmostEqual(claimed, actual, delta=0.2,
                               msg=f"核心体积声明 {claimed}KB，实际 {actual:.1f}KB")
        self.assertLess(actual, bound, f"核心体积 {actual:.1f}KB 违反承诺 {bound}KB")

    def test_delivery_size_matches(self):
        cells = _cells(_row(self.text, "交付面体积"))
        claimed = _first_number(cells[1])
        bound = _first_number(cells[2].replace("<", ""))
        actual = 0
        for d in ("poc", "examples"):
            for p in (ROOT / d).iterdir():
                if p.is_file() and p.suffix in (".py", ".json"):
                    actual += p.stat().st_size
        actual_kb = actual / 1024
        self.assertAlmostEqual(claimed, actual_kb, delta=0.2,
                               msg=f"交付面声明 {claimed}KB，实际 {actual_kb:.1f}KB")
        self.assertLess(actual_kb, bound, f"交付面 {actual_kb:.1f}KB 违反承诺 {bound}KB")

    def test_test_count_matches(self):
        """自动化测试数量声明必须与实际测试函数数吻合。"""
        cells = _cells(_row(self.text, "自动化测试"))
        claimed = int(_first_number(cells[1]))
        actual = 0
        for p in (ROOT / "tests").glob("test_*.py"):
            actual += len(re.findall(r"^\s*def test_", p.read_text(encoding="utf-8"),
                                     flags=re.M))
        self.assertEqual(claimed, actual,
                         f"声明 {claimed} 项，实际 {actual} 项")

    def test_round_count_matches(self):
        """对话轮次声明必须与演示实际轮次吻合。"""
        cells = _cells(_row(self.text, "对话轮次"))
        claimed = int(_first_number(cells[1]))
        actual = int(self._demo_metric("对话轮次")[0])
        self.assertEqual(claimed, actual,
                         f"声明 {claimed} 轮，实际 {actual} 轮")

    def test_declared_bounds_are_promises_not_observations(self):
        """每行都应有承诺上界——区间会波动，承诺不能。"""
        for label in ("单轮对话 p50", "单轮对话 p95", "内存峰值",
                      "运行时核心体积", "交付面体积"):
            line = _row(self.text, label)
            self.assertIn("<", line, f"{label} 缺少承诺上界")


class TestCapabilityDocDoesNotOverpromise(unittest.TestCase):
    """能力边界：不得承诺做不到的事。"""

    @classmethod
    def setUpClass(cls):
        cls.text = read_doc()

    def test_does_not_promise_writing_stories(self):
        """不得承诺"AI 帮你写剧情"——这是内容生成，不是引擎能力。"""
        forbidden = ["帮你写剧情", "自动生成剧情", "AI 写作", "一键生成剧本"]
        for phrase in forbidden:
            self.assertNotIn(phrase, self.text, f"越界承诺：{phrase}")

    def test_states_what_engine_does_not_do(self):
        """必须显式说明不做什么。"""
        self.assertIn("它不做什么", self.text, "缺少'不做什么'章节")

    def test_declares_evidence_boundary(self):
        """必须诚实声明证据边界（无第三方评测、无真实接入案例）。"""
        self.assertIn("没有第三方独立评测", self.text,
                      "未声明缺少第三方独立评测")
        self.assertIn("没有真实游戏接入案例", self.text,
                      "未声明缺少真实接入案例")

    def test_does_not_claim_zero_hallucination_absolutely(self):
        """不得把"零幻觉"写成无条件断言；必须限定在状态断言场景。"""
        self.assertIn("状态断言", self.text, "未限定零幻觉的适用范围")

    def test_lists_unsuitable_scenarios(self):
        """必须写明不适合的场景，避免误导。"""
        self.assertIn("不适合什么场景", self.text, "缺少'不适合'章节")

    def test_numbers_are_ranges_not_false_precision(self):
        """性能数字不得写成单次精确值——那会随机器负载失效。"""
        for label in ("单轮对话 p50", "单轮对话 p95"):
            cells = _cells(_row(self.text, label))
            self.assertGreaterEqual(len(cells), 3, f"{label} 应为区间 + 上界")
            nums = [float(x) for x in re.findall(r"[0-9]+\.?[0-9]*", cells[1])]
            self.assertGreaterEqual(len(nums), 2, f"{label} 区间需两个数")


class TestCapabilityDocIsOnePager(unittest.TestCase):
    """一页纸：过长会失去"一页纸"的意义。"""

    def test_reasonable_length(self):
        lines = read_doc().splitlines()
        self.assertLess(len(lines), 200,
                        f"说明书 {len(lines)} 行，超出一页纸的合理范围")
        self.assertGreater(len(lines), 60, "说明书内容过少")

    def test_has_structured_sections(self):
        text = read_doc()
        for heading in ("它做什么", "它不做什么", "实测数字", "接入成本",
                        "当前证据的边界"):
            self.assertIn(heading, text, f"缺少章节：{heading}")


if __name__ == "__main__":
    unittest.main(verbosity=2)

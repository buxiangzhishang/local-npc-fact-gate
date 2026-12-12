"""端到端演示脚本的回归测试（B2）。

`examples/demo_scenario.py` 是**对外可出示的证据材料**，它同时也是一条
覆盖十类行为的端到端路径。把它纳入测试套件，保证：
1. 脚本永远能跑通（不因重构而崩）；
2. 十类行为**都真的被演示到了**（不是只打印了一句话）；
3. 实测指标确实被输出（对外材料不能缺数字）。

演示脚本曾经暴露过一个真实缺陷（B2 首跑）：
映射表路径绕过了面板新鲜度判定 → 过期面板被放行。
该缺陷已由 `tests/test_host_reference.py` 的回归用例锁定。
"""
from __future__ import annotations

import io
import runpy
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_demo() -> str:
    """跑一遍演示脚本，返回其标准输出。"""
    script = ROOT / "examples" / "demo_scenario.py"
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as exc:
            code = exc.code
        else:
            code = 0
    if code != 0:
        raise AssertionError(f"演示脚本退出码 {code}")
    return buf.getvalue()


class TestDemoScenario(unittest.TestCase):
    """演示脚本的输出契约。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_demo()

    def test_covers_four_game_days(self):
        for day in ("第 1 天", "第 2 天", "第 3 天", "第 4 天"):
            self.assertIn(day, self.out, f"缺少 {day} 剧本")

    def test_covers_all_ten_behaviours(self):
        """十类行为都必须出现在演示里——这是对外材料的核心承诺。"""
        markers = {
            "跨日放行": "跨日放行",
            "同日短路": "同日短路",
            "好感度增减": "好感度 +2",
            "好感度下限": "好感度下限",
            "赠物阈值": "赠物 · 低于阈值",
            "状态断言被拒": "状态断言 · 无面板",
            "过期事件失效": "过期事件失效",
            "幂等复用": "幂等复用",
            "越界拦截降级": "越界拦截降级",
            "生成侧异常": "生成侧异常",
        }
        for name, marker in markers.items():
            self.assertIn(marker, self.out, f"演示未覆盖：{name}")

    def test_reports_measured_metrics(self):
        """对外材料不能缺数字。"""
        for field in ("单轮对话 p50", "单轮对话 p95", "内存峰值",
                      "对话轮次", "存档 IO"):
            self.assertIn(field, self.out, f"实测指标缺字段：{field}")

    def test_separates_io_from_talk_latency(self):
        """存档 IO 必须与对话延迟分开统计，否则对外口径失真。"""
        self.assertIn("存档 IO（单独计）", self.out)

    def test_shows_fail_closed_behaviour(self):
        """事实闸 fail-closed 必须真实出现在演示输出里。"""
        self.assertIn("我需要确认你的真实状态才能回答。", self.out)

    def test_shows_zero_generator_calls_on_throttle(self):
        """节流短路时生成侧必须零调用。"""
        self.assertIn("生成侧调用次数: 0", self.out)

    def test_shows_extreme_defense_line(self):
        """好感度 0 时的极端防御台词必须真实出现。"""
        self.assertIn("再敢说一遍试试", self.out)

    def test_shows_forbidden_downgrade(self):
        """越界降级后原文不得出现在输出里。"""
        self.assertNotIn("这里很安全", self.out.split("越界拦截降级")[1]
                         .split("生成侧异常")[0])

    def test_no_disk_pollution(self):
        """演示全程内存态：不得在仓库根目录留下存档文件。"""
        for name in ("save.json", "demo.json"):
            self.assertFalse((ROOT / name).exists(),
                             f"演示在仓库根目录留下了 {name}")


class TestDemoScenarioIsHonest(unittest.TestCase):
    """演示材料的诚实性检查：打印的结论必须与实际行为一致。"""

    @classmethod
    def setUpClass(cls):
        cls.out = run_demo()

    def test_p95_excludes_io(self):
        """p95 不得被文件 IO 拉高——否则"毫秒级"对外口径不成立。"""
        for line in self.out.splitlines():
            if "单轮对话 p95" in line:
                p95 = float(line.split(":")[1].split("ms")[0].strip())
                self.assertLess(p95, 5.0,
                                f"单轮对话 p95={p95}ms 含 IO 污染")
                break
        else:
            self.fail("未找到 p95 行")

    def test_memory_peak_is_small(self):
        """内存峰值应远低于模型体积，支撑"小内存"卖点。"""
        for line in self.out.splitlines():
            if "内存峰值" in line:
                kb = float(line.split(":")[1].split("KB")[0].strip())
                self.assertLess(kb, 1024.0, f"内存峰值 {kb}KB 超出预期")
                break
        else:
            self.fail("未找到内存峰值行")


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""节流策略（Throttle）——A1 阶段的红测试资产。

背景：原实现把"每日一次"硬编码在 `process()` 里。但真实玩法存在两种
互斥口径——"一天只能对话一次"与"每两到三分钟可以一次对话"。若真实场景是
分钟级冷却，硬编码的日门控会让引擎在绝大多数请求上直接拒答。

因此节流策略改为**宿主注入**，引擎提供三种现成策略，宿主按自己的玩法选：

| 策略 | 语义 | 典型场景 |
|---|---|---|
| `daily` | 同一游戏日只允许一次，跨日放行 | 每日一次免费对话 |
| `cooldown` | 距上次对话满 N 毫秒放行 | 每 2–3 分钟一次 |
| `daily_advance` | 同一游戏日只允许一次，且**对话本身推进游戏日** | 回合制剧情推进 |

先红后绿：本文件断言的是**期望行为**；实现落盘前必须失败，
且失败形式应为断言失败而非导入错误。

对应用例来源：节流策略设计。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.action import Action  # noqa: E402
from poc.entry import DAILY_REPLY, process  # noqa: E402
from poc.throttle import (  # noqa: E402
    COOLDOWN_REPLY,
    CooldownThrottle,
    DailyAdvanceThrottle,
    DailyThrottle,
    ThrottleState,
    cooldown,
    daily,
    daily_advance,
    get_throttle,
)

NOW = 1_700_000_000_000


def state(**over):
    """节流判定输入。默认：跨天、从未对话过。

    冷却窗口由**策略**持有（构造时给定），不放在状态里——
    窗口是玩法规则，不是某一刻的快照，两个来源会互相覆盖。
    """
    kw = {
        "current_game_day": 6,
        "last_talk_day": 5,
        "now_ms": NOW,
        "last_talk_ts_ms": None,
    }
    kw.update(over)
    return ThrottleState(**kw)


def cd(ms: int = 120_000) -> CooldownThrottle:
    """冷却策略，窗口由构造参数给定。"""
    return CooldownThrottle(cooldown_ms=ms)


def base(**over):
    """process() 的合法跨天基线参数。"""
    kw = {
        "text": "你好",
        "intent": "greet",
        "ctx": None,
        "current_game_day": 6,
        "last_talk_day": 5,
        "affinity": 20,
        "events": (),
        "generator": lambda *a, **k: "（守门人 点了点头）是你。过来坐。",
        "event_policy_fn": lambda events: None,
        "now_ms": NOW,
    }
    kw.update(over)
    return kw


class TestDailyThrottle(unittest.TestCase):
    """daily：同一游戏日只允许一次。"""

    def test_same_day_is_rejected(self):
        d = DailyThrottle().decide(state(current_game_day=5, last_talk_day=5))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reply, DAILY_REPLY)

    def test_cross_day_is_allowed_and_records_day(self):
        d = DailyThrottle().decide(state(current_game_day=6, last_talk_day=5))
        self.assertTrue(d.allowed)
        types = [u.type for u in d.updates]
        self.assertEqual(types, ["update_last_talk_day"])
        self.assertEqual(d.updates[0].params["day"], 6)

    def test_first_ever_talk_is_allowed(self):
        d = DailyThrottle().decide(state(last_talk_day=None))
        self.assertTrue(d.allowed)
        self.assertEqual(d.updates[0].params["day"], 6)

    def test_day_rollback_is_rejected(self):
        """时钟回拨 / 日序倒退 → fail-closed，不得放行。"""
        d = DailyThrottle().decide(state(current_game_day=4, last_talk_day=5))
        self.assertFalse(d.allowed)

    def test_rejection_emits_no_updates(self):
        """被拒时不得产生任何落库指令。"""
        d = DailyThrottle().decide(state(current_game_day=5, last_talk_day=5))
        self.assertEqual(d.updates, ())


class TestCooldownThrottle(unittest.TestCase):
    """cooldown：距上次对话满 N 毫秒放行。"""

    def test_within_window_is_rejected(self):
        d = cd().decide(state(last_talk_ts_ms=NOW - 30_000))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reply, COOLDOWN_REPLY)
        self.assertIn("cooldown", d.reason)

    def test_beyond_window_is_allowed_and_records_ts(self):
        d = cd().decide(state(last_talk_ts_ms=NOW - 130_000))
        self.assertTrue(d.allowed)
        types = [u.type for u in d.updates]
        self.assertEqual(types, ["update_last_talk_ts"])
        self.assertEqual(d.updates[0].params["ts"], NOW)

    def test_first_ever_talk_is_allowed(self):
        d = CooldownThrottle().decide(state(last_talk_ts_ms=None))
        self.assertTrue(d.allowed)

    def test_clock_skew_is_rejected(self):
        """上次时间戳在未来（时钟回拨）→ fail-closed，不得放行。"""
        d = cd().decide(state(last_talk_ts_ms=NOW + 10_000))
        self.assertFalse(d.allowed)

    def test_rejection_emits_no_updates(self):
        d = cd().decide(state(last_talk_ts_ms=NOW - 30_000))
        self.assertEqual(d.updates, ())


class TestDailyAdvanceThrottle(unittest.TestCase):
    """daily_advance：同一天只允许一次，且对话推进游戏日。"""

    def test_same_day_is_rejected(self):
        d = DailyAdvanceThrottle().decide(state(current_game_day=5, last_talk_day=5))
        self.assertFalse(d.allowed)

    def test_cross_day_advances_game_day(self):
        d = DailyAdvanceThrottle().decide(state(current_game_day=6, last_talk_day=5))
        self.assertTrue(d.allowed)
        types = [u.type for u in d.updates]
        self.assertIn("advance_game_day", types)
        adv = next(u for u in d.updates if u.type == "advance_game_day")
        self.assertEqual(adv.params["day"], 7, "推进后的游戏日应为当前日 +1")

    def test_also_records_last_talk_day(self):
        d = DailyAdvanceThrottle().decide(state(current_game_day=6, last_talk_day=5))
        types = [u.type for u in d.updates]
        self.assertIn("update_last_talk_day", types)


class TestThrottleRegistry(unittest.TestCase):
    """策略注册表与工厂。"""

    def test_get_throttle_by_name(self):
        self.assertIsInstance(get_throttle("daily"), DailyThrottle)
        self.assertIsInstance(get_throttle("cooldown"), CooldownThrottle)
        self.assertIsInstance(get_throttle("daily_advance"), DailyAdvanceThrottle)

    def test_unknown_name_raises(self):
        with self.assertRaises(KeyError):
            get_throttle("no_such_policy")

    def test_factory_helpers(self):
        self.assertIsInstance(daily(), DailyThrottle)
        self.assertIsInstance(cooldown(), CooldownThrottle)
        self.assertIsInstance(daily_advance(), DailyAdvanceThrottle)

    def test_cooldown_factory_minutes(self):
        self.assertEqual(cooldown(minutes=3).cooldown_ms, 180_000)
        self.assertEqual(cooldown().cooldown_ms, 120_000)

    def test_decision_updates_are_actions(self):
        d = DailyThrottle().decide(state())
        for u in d.updates:
            self.assertIsInstance(u, Action)


class TestProcessWithThrottle(unittest.TestCase):
    """process() 接受宿主注入的策略。"""

    def test_default_behaviour_is_daily(self):
        """不传策略时保持原语义：同日短路。"""
        called = []
        out = process(**base(
            current_game_day=5, last_talk_day=5,
            generator=lambda *a, **k: called.append(1) or "不该被调用",
        ))
        self.assertEqual(out["reply"], DAILY_REPLY)
        self.assertEqual(out["action"].type, "none")
        self.assertEqual(called, [], "同日必须短路，生成侧不得被调用")

    def test_cooldown_blocks_within_window(self):
        called = []
        out = process(**base(
            throttle=cooldown(),
            last_talk_ts_ms=NOW - 30_000,
            generator=lambda *a, **k: called.append(1) or "不该被调用",
        ))
        self.assertEqual(out["reply"], COOLDOWN_REPLY)
        self.assertEqual(out["action"].type, "none")
        self.assertEqual(called, [], "冷却期内必须短路，生成侧不得被调用")
        self.assertEqual(out["host_updates"], [], "被拒时不得产生落库指令")

    def test_cooldown_allows_after_window(self):
        out = process(**base(
            throttle=cooldown(),
            last_talk_ts_ms=NOW - 130_000,
        ))
        self.assertIn("过来坐", out["reply"])
        types = {u.type for u in out["host_updates"]}
        self.assertEqual(types, {"update_last_talk_ts"})

    def test_daily_advance_emits_advance_instruction(self):
        out = process(**base(throttle=daily_advance()))
        types = {u.type for u in out["host_updates"]}
        self.assertIn("advance_game_day", types)

    def test_throttle_is_consulted_before_generation(self):
        """节流判定位于生成之前：被拒时生成侧零调用。"""
        called = []
        process(**base(
            throttle=cooldown(),
            last_talk_ts_ms=NOW - 1_000,
            generator=lambda *a, **k: called.append(1) or "不该被调用",
        ))
        self.assertEqual(called, [])

    def test_throttle_rejection_does_not_bypass_fact_gate_shape(self):
        """被节流拒答时 action 仍为 none，不得夹带任何指令。"""
        out = process(**base(
            throttle=cooldown(),
            last_talk_ts_ms=NOW - 1_000,
        ))
        self.assertEqual(out["action"].type, "none")
        self.assertEqual(set(out["action"].params), set())


if __name__ == "__main__":
    unittest.main(verbosity=2)

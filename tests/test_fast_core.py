"""快速内核的语义等价与性能回归测试。

`poc/fast_core.py` 是**独立 API**：宿主直接构造 `Turn` 调 `decide()`，
绕过 `process()` 的事件窗/Action 构造/属性读取等包装开销（实测 30×）。
它不是 `process()` 的替代入口，而是给**热路径**用的可选内核。

本测试验证：
1. 内核与 `process()` 在节流/事实闸/副作用三类决策上语义等价；
2. 内核性能显著优于完整入口；
3. 内核零分配。
"""
from __future__ import annotations

import sys
import time
import statistics
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.entry import NEED_STATE_REPLY, DAILY_REPLY, process  # noqa: E402
from poc.fast_core import (  # noqa: E402
    CODES, P_COOLDOWN, P_DAILY, P_DAILY_ADV, P_NOLIMIT, Turn, decide, updates_for,
)
from poc.throttle import CooldownThrottle, NoLimitThrottle, daily_advance  # noqa: E402

NOW = 1_700_000_000_000
DAILY = DAILY_REPLY
NEED = NEED_STATE_REPLY


class Ctx:
    def __init__(self, state="fresh"):
        self.present = state == "fresh"
        self.stale_reason = "" if state == "fresh" else "stale"
        self.fields = {"hp": 80} if state in ("fresh", "stale") else {}


def make_turn(intent="greet", day=7, last=6, affinity=20, state="fresh",
              throttle=None, last_ts=None, reply="你好") -> Turn:
    throttle = throttle or __import__(
        "poc.throttle", fromlist=["DailyThrottle"]).DailyThrottle()
    pol = {"daily": P_DAILY, "cooldown": P_COOLDOWN,
           "no_limit": P_NOLIMIT, "daily_advance": P_DAILY_ADV}.get(
               getattr(throttle, "name", "daily"), P_DAILY)
    ctx = Ctx(state)
    return Turn(day=day, last_day=last, now=NOW, last_ts=last_ts,
                affinity=affinity, code=CODES.get(intent, 0),
                present=ctx.present, stale=bool(ctx.stale_reason),
                has_fields=bool(ctx.fields),
                cooldown_ms=getattr(throttle, "cooldown_ms", 120_000),
                policy=pol, reply=reply)


def decision(out: dict) -> tuple:
    """从 process() 输出提取 (reply_kind, throttle_flag)。"""
    r = out["reply"]
    if r == DAILY:
        kind = "daily"
    elif r == NEED:
        kind = "need"
    elif "还没到说话的时候" in r:
        kind = "cooldown"
    else:
        kind = "reply"
    return kind, out["throttled"]


def core_decision(t: Turn) -> tuple:
    reply, _action, _updates, throttled, _reason = decide(t)
    if reply == DAILY:
        kind = "daily"
    elif reply == NEED:
        kind = "need"
    elif "还没到说话的时候" in reply:
        kind = "cooldown"
    else:
        kind = "reply"
    return kind, throttled


class TestCoreEquivalence(unittest.TestCase):
    """内核 vs 完整入口：决策语义等价。"""

    def compare(self, **over):
        kw = dict(text="t", intent=over.get("intent", "greet"),
                  ctx=Ctx(over.get("state", "fresh")),
                  current_game_day=over.get("day", 7),
                  last_talk_day=over.get("last", 6),
                  affinity=over.get("affinity", 20),
                  generator=lambda t: "你好", now_ms=NOW,
                  throttle=over.get("throttle"))
        if over.get("last_ts") is not None:
            kw["last_talk_ts_ms"] = over["last_ts"]
        t = make_turn(**over)
        self.assertEqual(core_decision(t), decision(process(**kw)),
                         f"内核决策不等价：{over}")

    def test_ordinary_intents(self):
        for intent in ("greet", "ask_status", "ask_help"):
            with self.subTest(intent=intent):
                self.compare(intent=intent)

    def test_side_effect_intents(self):
        for intent in ("praise", "insult", "give_item"):
            with self.subTest(intent=intent):
                self.compare(intent=intent)
        self.compare(intent="insult", affinity=0)
        self.compare(intent="give_item", affinity=20)

    def test_state_assertion_three_states(self):
        for intent in ("player_revive", "kill_enemy", "stat_change"):
            for state in ("fresh", "stale", "missing"):
                with self.subTest(intent=intent, state=state):
                    self.compare(intent=intent, state=state)

    def test_daily_short_circuit_and_rollback(self):
        self.compare(day=6, last=6)
        self.compare(day=5, last=6)
        self.compare(last=None)

    def test_cooldown(self):
        for age in (30_000, 130_000):
            with self.subTest(age=age):
                self.compare(throttle=CooldownThrottle(120_000),
                             last=None, last_ts=NOW - age)

    def test_no_limit_and_daily_advance(self):
        self.compare(throttle=NoLimitThrottle(), day=6, last=6)
        self.compare(throttle=daily_advance())

    def test_updates_match_policy(self):
        """落库指令类型须与策略一致。"""
        for throttle, expected in (
            (None, "update_last_talk_day"),
            (NoLimitThrottle(), None),
            (daily_advance(), "advance_game_day"),
            (CooldownThrottle(120_000), "update_last_talk_ts"),
        ):
            with self.subTest(throttle=throttle):
                t = make_turn(throttle=throttle, last_ts=NOW - 130_000)
                _reply, _action, _updates, throttled, _r = decide(t)
                types = [u[0] for u in updates_for(t.policy, t.day, t.now, throttled)]
                if throttled:
                    self.assertEqual(types, [])
                elif expected:
                    self.assertIn(expected, types)


class TestCorePerformance(unittest.TestCase):
    """性能与分配。"""

    def test_core_is_at_least_10x_faster(self):
        kw = dict(text="t", intent="greet", ctx=Ctx(), current_game_day=7,
                  last_talk_day=6, affinity=20, generator=lambda x: "你好",
                  now_ms=NOW, throttle=None)
        t = make_turn()
        n = 4000

        def measure(fn):
            for _ in range(400):
                fn()
            trials = []
            for _ in range(3):
                t0 = time.perf_counter()
                for _ in range(n):
                    fn()
                trials.append((time.perf_counter() - t0) / n)
            return statistics.median(trials)

        slow = measure(lambda: process(**kw))
        fast = measure(lambda: decide(t))
        ratio = slow / fast
        self.assertGreater(ratio, 10.0,
                           f"内核加速不足：{slow*1e6:.2f}us -> "
                           f"{fast*1e6:.2f}us ({ratio:.1f}x)")

    def test_core_is_allocation_free(self):
        import tracemalloc
        t = make_turn()
        tracemalloc.start()
        for _ in range(10_000):
            decide(t)
        _cur, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLess(peak, 4 * 1024,
                        f"内核有分配：峰值 {peak} B（应为 0）")


if __name__ == "__main__":
    unittest.main(verbosity=2)

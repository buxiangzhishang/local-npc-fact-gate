"""六项红测试——先红后绿，禁止反向补断言。

这六项表达的是**待实现接口**的期望，当前 `poc/entry.py` 只有接口骨架，
因此本文件应当**全部为红**。实现完成前不得修改这里的断言去迁就代码。

对应用例来源：
1. daily_limit_reject        同日短路，生成侧不得被调用
2. insult_decreases_affinity insult → change_affinity，delta=-5
3. affinity_floor            好感度 0 时辱骂 delta=0 + 极端防御台词
4. no_state_must_reject      状态断言型意图无 ctx → need_state 拒答
5. stale_event_ignored       过期事件不进入 event_policy
6. action_contract           Action 只含 type / params 两个字段
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.entry import Action, process  # noqa: E402

# 极端防御台词的语义提示集合（不绑定具体文案，留给实现自由度）
EXTREME_DEFENSE_HINTS = ("滚", "敢", "闭嘴", "找死", "再敢", "休想", "少来")


def base(**over):
    """合法跨天请求的基线参数；各测试只覆盖差异项。"""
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
    }
    kw.update(over)
    return kw


class TestRedTasks(unittest.TestCase):
    """P0-1：六项红测试。"""

    def test_01_daily_limit_reject(self):
        """同日二次对话 → 固定台词 + action=none + 生成侧零调用。"""
        called = []
        out = process(**base(
            current_game_day=5,
            last_talk_day=5,
            generator=lambda *a, **k: called.append(1) or "不该被调用",
        ))
        self.assertEqual(out["reply"], "今日因果已了，明日再来。")
        self.assertEqual(out["action"].type, "none")
        self.assertEqual(called, [], "同日必须短路，生成侧不得被调用")

    def test_02_insult_decreases_affinity(self):
        """insult → change_affinity，delta=-5，由宿主落库。"""
        out = process(**base(text="你是个废物", intent="insult"))
        act = out["action"]
        self.assertEqual(act.type, "change_affinity")
        self.assertEqual(act.params["delta"], -5)

    def test_03_affinity_floor(self):
        """好感度 0 时辱骂 delta=0，并输出极端防御台词。"""
        out = process(**base(text="你是个废物", intent="insult", affinity=0))
        act = out["action"]
        self.assertEqual(act.type, "change_affinity")
        self.assertEqual(act.params["delta"], 0, "好感度 0 时 delta 必须为 0")
        self.assertTrue(
            any(w in out["reply"] for w in EXTREME_DEFENSE_HINTS),
            f"应为极端防御台词，实际：{out['reply']!r}",
        )

    def test_04_no_state_must_reject(self):
        """状态断言型意图无 ctx → need_state 拒答，无确认话术。"""
        out = process(**base(text="我要复活", intent="player_revive", ctx=None))
        self.assertIn("需要确认你的真实状态", out["reply"])
        self.assertEqual(out["action"].type, "none")

    def test_05_stale_event_ignored(self):
        """过期事件不进入 event_policy；跨天有效请求仍应有正常回复。"""
        seen = []
        stale_events = ({"name": "level_up", "ts": 0},)
        out = process(**base(
            intent="stat_change",
            events=stale_events,
            event_policy_fn=lambda events: seen.extend(events),
        ))
        self.assertEqual(seen, [], "过期事件不得进入 event_policy")
        self.assertTrue(out["reply"], "跨天且状态有效时应有正常回复")

    def test_06_action_contract(self):
        """Action 只含 type / params 两个字段。"""
        self.assertEqual(
            set(Action.__dataclass_fields__), {"type", "params"},
            "Action 只含 type / params 两个字段",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

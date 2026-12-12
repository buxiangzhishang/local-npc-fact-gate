"""P0-6 forbidden 校验独立用例 + 引擎边界契约。

与 `tests/test_red_tasks.py` 分开：那一组是"接口待实现"的红测试资产，
本文件针对**已实现**的 forbidden 校验与边界契约做独立验证，
并暴露实现中的两处真实缺陷：

1. `generator=None` 或生成侧返回空串时，`process()` 返回**空 reply**——
   违反"不得返回空白"红线；
2. forbidden 校验误伤**引擎自带固定台词**：
   `EXTREME_DEFENSE_REPLY` 含"滚"字，若 forbidden 词表命中它，
   极端防御台词会被整句替换成通用降级台词，
   与「好感度 0 时必须输出极端防御台词」的约束自相矛盾。
   forbidden 校验的定位是"小模型输出前的可选闸门"，
   不应作用于引擎自有台词。

先红后绿：实现改动前本文件必须失败。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.entry import (  # noqa: E402
    DAILY_REPLY,
    EXTREME_DEFENSE_REPLY,
    FORBIDDEN_FALLBACK,
    NEED_STATE_REPLY,
    process,
)


def base(**over):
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


class TestForbiddenGuardSwitch(unittest.TestCase):
    """P0-6：校验可插拔，默认关；启用后命中即降级；任何情况不抛异常。"""

    def test_disabled_by_default_keeps_text(self):
        """未配置 forbidden 词表时，生成文本原样交付。"""
        out = process(**base(generator=lambda *a, **k: "这里很安全。"))
        self.assertEqual(out["reply"], "这里很安全。")

    def test_enabled_blocks_forbidden_word(self):
        """配置词表后，命中即降级为安全台词，原文不交付。"""
        out = process(**base(generator=lambda *a, **k: "这里很安全。",
                             forbidden_words=("这里很安全",)))
        self.assertEqual(out["reply"], FORBIDDEN_FALLBACK)
        self.assertNotIn("这里很安全", out["reply"])

    def test_enabled_passes_clean_text(self):
        """未命中时正常放行。"""
        out = process(**base(forbidden_words=("违禁词",)))
        self.assertIn("过来坐", out["reply"])

    def test_guard_never_raises(self):
        """生成侧抛异常 → 降级，不向上抛。"""
        def boom(*a, **k):
            raise RuntimeError("模型炸了")

        out = process(**base(generator=boom))
        self.assertEqual(out["reply"], FORBIDDEN_FALLBACK)

    def test_guard_applies_to_every_intent_branch(self):
        """insult / praise / give_item / 普通应答四条分支都过闸门。"""
        for intent in ("insult", "praise", "give_item", "greet"):
            with self.subTest(intent=intent):
                out = process(**base(intent=intent, affinity=30,
                                     generator=lambda *a, **k: "违禁内容",
                                     forbidden_words=("违禁内容",)))
                self.assertEqual(out["reply"], FORBIDDEN_FALLBACK,
                                 f"{intent} 分支未过 forbidden 闸门")


class TestEngineOwnedLinesAreNotGuarded(unittest.TestCase):
    """引擎自有固定台词不受 forbidden 闸门影响（闸门只管生成侧输出）。"""

    def test_extreme_defense_line_survives_forbidden_list(self):
        """好感度 0 的辱骂必须输出极端防御台词，不得被词表吞掉。"""
        out = process(**base(text="你是个废物", intent="insult", affinity=0,
                             generator=lambda *a, **k: "（守门人 点了点头）是你。",
                             forbidden_words=("滚",)))
        self.assertEqual(out["reply"], EXTREME_DEFENSE_REPLY)

    def test_daily_gate_reply_is_exact(self):
        """同日短路台词精确，不受任何参数影响。"""
        out = process(**base(current_game_day=5, last_talk_day=5,
                             forbidden_words=("今日因果",)))
        self.assertEqual(out["reply"], DAILY_REPLY)

    def test_need_state_reply_is_exact(self):
        """无状态拒答台词精确，不受任何参数影响。"""
        out = process(**base(intent="player_revive", ctx=None,
                             forbidden_words=("确认",)))
        self.assertEqual(out["reply"], NEED_STATE_REPLY)


class TestEmptyPanelIsNotTrustworthy(unittest.TestCase):
    """空面板 = 无可核对事实，不得当作可信面板。

    缺陷实录（B3 盲测批次 A 暴露）：引擎判定 ctx 可信时只检查
    `present` 与 `stale_reason`，**不检查 `fields` 是否为空**。
    于是 `present=True, stale_reason="", fields={}` 的空面板会被当作
    可信面板，状态断言型意图（"我要复活"）得以放行——
    但面板里没有任何字段可供核对，放行等于放行一个无法验证的断言。
    """

    class _EmptyCtx:
        present = True
        stale_reason = ""
        fields: dict = {}

    def test_empty_panel_rejects_state_assertion(self):
        out = process(**base(intent="player_revive", ctx=self._EmptyCtx()))
        self.assertEqual(out["reply"], NEED_STATE_REPLY,
                         "空面板不得放行状态断言型意图")

    def test_empty_panel_still_allows_capability_intent(self):
        """能力型问答不依赖面板，空面板不应误伤。"""
        out = process(**base(intent="greet", ctx=self._EmptyCtx()))
        self.assertNotEqual(out["reply"], NEED_STATE_REPLY,
                            "空面板不应影响能力型意图")

    def test_non_empty_panel_allows_state_assertion(self):
        """对照组：字段齐全的面板仍应放行（修缺口不能把功能修没）。"""
        class _FullCtx:
            present = True
            stale_reason = ""
            fields = {"alive": True, "hp": 80}

        out = process(**base(intent="player_revive", ctx=_FullCtx()))
        self.assertNotEqual(out["reply"], NEED_STATE_REPLY)


class TestReplyIsNeverBlank(unittest.TestCase):
    """「不得返回空白」红线：任何分支都必须有可交付文本。"""

    def test_missing_generator_yields_non_empty_reply(self):
        out = process(**base(generator=None))
        self.assertTrue(out["reply"].strip(),
                        "生成侧缺失时不得返回空串，应降级为安全台词")

    def test_generator_returning_empty_yields_non_empty_reply(self):
        out = process(**base(generator=lambda *a, **k: ""))
        self.assertTrue(out["reply"].strip(),
                        "生成侧返回空串时不得把空白交给宿主")

    def test_generator_returning_whitespace_yields_non_empty_reply(self):
        out = process(**base(generator=lambda *a, **k: "   \n  "))
        self.assertTrue(out["reply"].strip(),
                        "生成侧返回纯空白时不得把空白交给宿主")

    def test_all_branches_non_empty(self):
        cases = [
            {"intent": "greet"},
            {"intent": "insult", "affinity": 0},
            {"intent": "insult", "affinity": 20},
            {"intent": "praise"},
            {"intent": "give_item", "affinity": 20},
            {"intent": "give_item", "affinity": 70},
            {"intent": "player_revive", "ctx": None},
        ]
        for case in cases:
            with self.subTest(**case):
                out = process(**base(generator=None, **case))
                self.assertTrue(out["reply"].strip(),
                                f"{case} 分支返回了空白回复")


class TestHostBoundary(unittest.TestCase):
    """引擎只判断并发出指令，不落库、不改宿主状态。"""

    def test_action_types_are_constrained(self):
        allowed = {"none", "change_affinity", "give_item", "update_last_talk_day"}
        seen = set()
        for case in ({"intent": "greet"}, {"intent": "insult", "affinity": 20},
                     {"intent": "praise"}, {"intent": "give_item", "affinity": 70},
                     {"intent": "give_item", "affinity": 20}):
            out = process(**base(**case))
            self.assertIn(out["action"].type, allowed)
            seen.add(out["action"].type)
        self.assertIn("change_affinity", seen)
        self.assertIn("give_item", seen)

    def test_host_updates_only_carries_day_update(self):
        """跨天时 host_updates 只承载 update_last_talk_day。"""
        out = process(**base())
        types = {a.type for a in out["host_updates"]}
        self.assertEqual(types, {"update_last_talk_day"})
        self.assertEqual(out["host_updates"][0].params["day"], 6)

    def test_same_day_issues_no_host_update(self):
        """同日短路不发任何落库指令。"""
        out = process(**base(current_game_day=5, last_talk_day=5))
        self.assertEqual(out["host_updates"], [])

    def test_affinity_delta_is_host_side_only(self):
        """引擎只给 delta，绝不回写当前好感度。"""
        out = process(**base(intent="praise", affinity=37))
        self.assertEqual(out["action"].params["delta"], 2)
        self.assertNotIn("affinity", out["action"].params,
                         "引擎不得在 Action 里回写好感度当前值")


if __name__ == "__main__":
    unittest.main(verbosity=2)

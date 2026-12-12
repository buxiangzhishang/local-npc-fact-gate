"""宿主接入参考实现的红测试（A2 阶段）。

本文件定义"一个游戏方照文档接入后应该得到什么"的**期望契约**。
实现落盘前必须失败；实现完成后断言不得反向迁就代码。

对应设计目标：宿主接入参考实现 + 接入文档。

验收目标：
> 第三方按文档接入，**无需读引擎源码**即可跑通；
> 参考实现自身通过 `-W error::ResourceWarning`。

覆盖的接入要点：
1. 宿主持有状态（存档 / 背包 / 好感度 / 游戏日），引擎不写库；
2. `Action` 逐类型落库语义（宿主侧执行，引擎只发指令）；
3. 幂等：同一 `state_version` 重复请求复用缓存回复，不重复加好感；
4. 引擎拒答 / 节流短路时，宿主**不产生状态副作用**；
5. 面板映射：宿主游戏状态 → 引擎 ctx（可信 / 过期 / 缺失三态）；
6. 存档 Fail-fast：损坏不静默重置；
7. 三种节流策略在宿主侧的状态演进。

修订记录（规格澄清，非断言弱化）：
- **节流短路 ≠ 发生了一次交互**：被节流拒答时 `turn` 不推进、回复不入幂等缓存。
  理由：节流是"这一轮没开始"，若也记入缓存，宿主换日后重试会拿到过期的拒答。
- **事实闸拒答 = 发生了一次交互**：玩家确实说了话、拿到了回应，
  因此 `turn` 推进；但**不产生任何状态副作用**（好感度 / 背包不变）。
  在 `daily` 策略下，这仍会消耗当日的每日额度（引擎先放行、后拒答），
  由 `test_daily_refusal_still_consumes_daily_slot` 显式记录该决策。
- **幂等键只认显式传入的 `state_version`**：不传即视为每次都是新请求，
  否则同一存档内的连续两轮会被误判为重复请求。
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.host_reference import (  # noqa: E402
    GameState,
    HostGame,
    SaveCorruptError,
    SaveStore,
    build_ctx,
    execute_action,
)
from poc.action import Action  # noqa: E402
from poc.throttle import cooldown, daily, daily_advance, no_limit  # noqa: E402

NOW = 1_700_000_000_000


def state(**over):
    kw = {
        "save_id": "s1",
        "game_day": 6,
        "last_talk_day": 5,
        "affinity": 20,
        "inventory": {"rope": 1},
        "state_version": 10,
        "panel_ts_ms": NOW,
        "alive": True,
        "hp": 80,
        "max_hp": 100,
        "level": 3,
        "last_reply": "",
        "last_state_version": None,
    }
    kw.update(over)
    return GameState(**kw)


class TestGameState(unittest.TestCase):
    """宿主状态：可序列化、可恢复。"""

    def test_roundtrip_dict(self):
        s = state()
        d = s.to_dict()
        s2 = GameState.from_dict(d)
        self.assertEqual(s2.game_day, s.game_day)
        self.assertEqual(s2.affinity, s.affinity)
        self.assertEqual(s2.inventory, s.inventory)

    def test_inventory_defaults_empty(self):
        s = GameState(save_id="x")
        self.assertEqual(s.inventory, {})
        self.assertIsNone(s.last_talk_day)


class TestActionExecutor(unittest.TestCase):
    """Action 逐类型落库语义。"""

    def test_none_is_noop(self):
        s = state()
        execute_action(s, Action(type="none", params={}))
        self.assertEqual(s.affinity, 20)
        self.assertEqual(s.game_day, 6)

    def test_change_affinity_applies_delta(self):
        s = state()
        execute_action(s, Action(type="change_affinity",
                                 params={"delta": -5, "intent": "insult"}))
        self.assertEqual(s.affinity, 15)

    def test_change_affinity_positive(self):
        s = state()
        execute_action(s, Action(type="change_affinity",
                                 params={"delta": 2, "intent": "praise"}))
        self.assertEqual(s.affinity, 22)

    def test_affinity_floors_at_zero(self):
        """好感度不得为负——宿主是唯一持有者，底线必须在这里守。"""
        s = state(affinity=3)
        execute_action(s, Action(type="change_affinity",
                                 params={"delta": -5, "intent": "insult"}))
        self.assertEqual(s.affinity, 0)

    def test_give_item_grants_when_flag_true(self):
        s = state()
        execute_action(s, Action(type="give_item",
                                 params={"granted": True, "delta": 1,
                                         "affinity": 70}),
                       item="lamp")
        self.assertEqual(s.inventory.get("lamp"), 1)

    def test_give_item_also_applies_affinity_delta(self):
        """赠物指令携带的 delta 同样是好感度变化，宿主必须一并落库。"""
        s = state()
        execute_action(s, Action(type="give_item",
                                 params={"granted": True, "delta": 1,
                                         "affinity": 70}),
                       item="lamp")
        self.assertEqual(s.affinity, 21)

    def test_give_item_denied_does_not_add(self):
        s = state()
        execute_action(s, Action(type="give_item",
                                 params={"granted": False, "delta": -1,
                                         "affinity": 20}),
                       item="lamp")
        self.assertNotIn("lamp", s.inventory)

    def test_give_item_denied_still_applies_negative_delta(self):
        s = state()
        execute_action(s, Action(type="give_item",
                                 params={"granted": False, "delta": -1,
                                         "affinity": 20}),
                       item="lamp")
        self.assertEqual(s.affinity, 19)

    def test_update_last_talk_day(self):
        s = state()
        execute_action(s, Action(type="update_last_talk_day", params={"day": 6}))
        self.assertEqual(s.last_talk_day, 6)

    def test_update_last_talk_ts(self):
        s = state()
        execute_action(s, Action(type="update_last_talk_ts", params={"ts": NOW}))
        self.assertEqual(s.last_talk_ts_ms, NOW)

    def test_advance_game_day(self):
        s = state()
        execute_action(s, Action(type="advance_game_day", params={"day": 7}))
        self.assertEqual(s.game_day, 7)

    def test_unknown_action_type_raises(self):
        """未知指令必须报错，不得静默忽略（静默忽略 = 状态错乱无人知晓）。"""
        s = state()
        with self.assertRaises(ValueError):
            execute_action(s, Action(type="teleport_player", params={}))

    def test_execute_action_returns_summary(self):
        s = state()
        out = execute_action(s, Action(type="change_affinity",
                                       params={"delta": 2, "intent": "praise"}))
        self.assertIn("change_affinity", out)
        self.assertEqual(out["change_affinity"]["delta"], 2)


class TestPanelMapping(unittest.TestCase):
    """宿主游戏状态 → 引擎 ctx 的三态映射。"""

    def test_fresh_panel_is_trustworthy(self):
        ctx = build_ctx(state(), now_ms=NOW, stale_ms=5000)
        self.assertTrue(ctx.present)
        self.assertEqual(ctx.stale_reason, "")
        self.assertTrue(ctx.fields)

    def test_missing_panel_is_not_present(self):
        ctx = build_ctx(state(panel_ts_ms=None), now_ms=NOW, stale_ms=5000)
        self.assertFalse(ctx.present)
        self.assertEqual(ctx.stale_reason, "no-state")

    def test_stale_panel_is_not_present(self):
        ctx = build_ctx(state(panel_ts_ms=NOW - 30_000), now_ms=NOW, stale_ms=5000)
        self.assertFalse(ctx.present)
        self.assertEqual(ctx.stale_reason, "stale")

    def test_ctx_carries_only_host_fields(self):
        ctx = build_ctx(state(), now_ms=NOW, stale_ms=5000)
        self.assertEqual(ctx.fields["alive"], True)
        self.assertEqual(ctx.fields["hp"], 80)


class TestHostGameFlow(unittest.TestCase):
    """宿主对话外壳：调用引擎 → 执行指令 → 落库。"""

    def _game(self, throttle=None, **over):
        s = state(**over)
        return HostGame(s,
                        generator=lambda *a, **k: "（守门人 点了点头）是你。过来坐。",
                        throttle=throttle if throttle is not None else no_limit(),
                        now_ms=NOW)

    def test_talk_returns_reply_and_applies_action(self):
        g = self._game()
        out = g.talk("你好", intent="praise")
        self.assertIn("过来坐", out["reply"])
        self.assertEqual(g.state.affinity, 22, "宿主必须执行 change_affinity 指令")

    def test_talk_updates_last_talk_day(self):
        g = self._game(throttle=daily())
        g.talk("你好")
        self.assertEqual(g.state.last_talk_day, 6)

    def test_talk_turn_increments(self):
        g = self._game()
        g.talk("你好")
        self.assertEqual(g.state.turn, 1)
        g.talk("你好")
        self.assertEqual(g.state.turn, 2)

    def test_engine_rejection_leaves_state_untouched(self):
        """引擎拒答 → 不得产生任何状态副作用（好感度 / 背包 / 日期均不变）。"""
        g = self._game()
        before = g.state.to_dict()
        out = g.talk("我要复活", intent="player_revive", state_payload=None)
        self.assertIn("需要确认你的真实状态", out["reply"])
        self.assertEqual(g.state.affinity, before["affinity"])
        self.assertEqual(g.state.inventory, before["inventory"])
        self.assertEqual(g.state.last_talk_day, before["last_talk_day"])
        self.assertEqual(g.state.turn, 1, "拒答仍是一次交互，回合应推进")

    def test_same_state_version_is_idempotent(self):
        """同一 state_version 重复请求 → 复用回复，不重复加好感。"""
        g = self._game()
        a = g.talk("你好", intent="praise", state_version=42)
        b = g.talk("你好", intent="praise", state_version=42)
        self.assertEqual(a["reply"], b["reply"])
        self.assertEqual(g.state.affinity, 22, "重复请求不得重复加好感")
        self.assertEqual(g.state.turn, 1, "重复请求不得推进回合")

    def test_new_state_version_is_not_idempotent(self):
        g = self._game()
        g.talk("你好", intent="praise", state_version=42)
        g.talk("你好", intent="praise", state_version=43)
        self.assertEqual(g.state.affinity, 24)

    def test_no_state_version_means_no_idempotency(self):
        """不传 state_version → 每轮都是新请求，不得被误判为重复。"""
        g = self._game()
        g.talk("你好", intent="praise")
        g.talk("你好", intent="praise")
        self.assertEqual(g.state.affinity, 24)

    def test_state_assertion_with_fresh_panel_is_allowed(self):
        """有可信面板时，状态断言型意图不被无理由拒答。"""
        g = self._game()
        out = g.talk("我升级了", intent="stat_change")
        self.assertNotIn("需要确认你的真实状态", out["reply"])

    def test_state_assertion_with_stale_panel_is_rejected(self):
        """面板过期 → 事实闸 fail-closed。"""
        g = self._game(panel_ts_ms=NOW - 30_000)
        out = g.talk("我升级了", intent="stat_change")
        self.assertIn("需要确认你的真实状态", out["reply"])

    def test_state_payload_provides_panel(self):
        """宿主可逐轮推送实时面板 → 状态断言被允许。"""
        g = self._game()
        out = g.talk("我升级了", intent="stat_change",
                     state_payload={"alive": True, "hp": 90, "level": 4})
        self.assertNotIn("需要确认你的真实状态", out["reply"])


class TestThrottleIntegration(unittest.TestCase):
    """三种节流策略在宿主侧的状态演进。"""

    def _game(self, throttle, **over):
        return HostGame(state(**over),
                        generator=lambda *a, **k: "x",
                        throttle=throttle, now_ms=NOW)

    def test_daily_blocks_same_day(self):
        g = self._game(daily(), game_day=6, last_talk_day=6)
        out = g.talk("你好")
        self.assertEqual(out["reply"], "今日因果已了，明日再来。")
        self.assertEqual(g.state.turn, 0, "被节流拒答不得推进回合")
        self.assertIsNone(g.state.last_state_version,
                          "被节流拒答不得写入幂等缓存")

    def test_cooldown_blocks_within_window(self):
        g = self._game(cooldown(), last_talk_ts_ms=NOW - 30_000)
        out = g.talk("你好")
        self.assertIn("还没到说话的时候", out["reply"])
        self.assertEqual(g.state.turn, 0)

    def test_cooldown_records_ts_after_window(self):
        g = self._game(cooldown(), last_talk_ts_ms=NOW - 130_000)
        g.talk("你好")
        self.assertEqual(g.state.last_talk_ts_ms, NOW)

    def test_daily_advance_moves_game_day(self):
        g = self._game(daily_advance())
        g.talk("你好")
        self.assertEqual(g.state.game_day, 7, "daily_advance 应对话推进游戏日")

    def test_throttled_reply_is_not_cached(self):
        """被节流拒答后，换个条件重试应拿到真实回复，而不是缓存的拒答。"""
        g = self._game(daily(), game_day=6, last_talk_day=6)
        g.talk("你好")
        g.state.game_day = 7
        g.state.last_talk_day = 6
        out = g.talk("你好")
        self.assertNotIn("今日因果已了", out["reply"])

    def test_daily_refusal_still_consumes_daily_slot(self):
        """daily 策略下：引擎先放行、后因事实闸拒答，当日额度仍被消耗。

        这是显式决策：玩家说了话、拿到了回应，宿主据此记录"今天聊过"。
        副作用（好感度 / 背包）仍然不产生。
        """
        g = self._game(daily())
        out = g.talk("我要复活", intent="player_revive", state_payload=None)
        self.assertIn("需要确认你的真实状态", out["reply"])
        self.assertEqual(g.state.last_talk_day, 6)
        self.assertEqual(g.state.affinity, 20, "拒答不得改变好感度")


class TestSaveStore(unittest.TestCase):
    """存档：原子写、Fail-fast、不静默重置。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-hostref-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

    def test_save_and_load_roundtrip(self):
        store = SaveStore(self.tmp / "save.json")
        s = state()
        store.save(s)
        loaded = store.load()
        self.assertEqual(loaded.game_day, s.game_day)
        self.assertEqual(loaded.affinity, s.affinity)
        self.assertEqual(loaded.inventory, s.inventory)

    def test_missing_file_returns_default(self):
        store = SaveStore(self.tmp / "absent.json")
        s = store.load()
        self.assertEqual(s.save_id, "default")

    def test_corrupt_file_raises(self):
        """损坏存档必须报错退出，不得静默重置为默认值（会丢玩家进度）。"""
        path = self.tmp / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        store = SaveStore(path)
        with self.assertRaises(SaveCorruptError):
            store.load()

    def test_load_does_not_mutate_on_failure(self):
        path = self.tmp / "broken2.json"
        original = "{not json"
        path.write_text(original, encoding="utf-8")
        store = SaveStore(path)
        with self.assertRaises(SaveCorruptError):
            store.load()
        self.assertEqual(path.read_text(encoding="utf-8"), original,
                         "读取失败不得改动存档文件")

    def test_save_is_atomic_no_temp_left(self):
        store = SaveStore(self.tmp / "save2.json")
        store.save(state())
        leftovers = [p.name for p in self.tmp.iterdir()
                     if p.name != "save2.json"]
        self.assertEqual(leftovers, [], "原子写不得留下临时文件")

    def test_save_produces_readable_json(self):
        store = SaveStore(self.tmp / "save3.json")
        store.save(state())
        data = json.loads((self.tmp / "save3.json").read_text(encoding="utf-8"))
        self.assertEqual(data["game_day"], 6)
        self.assertEqual(data["affinity"], 20)


class TestHostIsolation(unittest.TestCase):
    """参考实现不得依赖主仓或数据库。"""

    def test_no_main_repo_import(self):
        import ast
        src = (ROOT / "examples" / "host_reference.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {a.name.split(".")[0] for a in node.names}
                self.assertFalse(roots & {"sqlite3", "engine", "game", "gateway"},
                                 f"引入外部依赖：{roots}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                self.assertNotIn(node.module, ("sqlite3", "engine", "game", "gateway"))


class TestHostWithAdapterTable(unittest.TestCase):
    """宿主填表即可接入：按钮 → 意图，宿主字段 → ctx。"""

    def _game(self, **over):
        from poc.adapters import ButtonMap, IntentBinding, StateFieldMap

        buttons = ButtonMap({
            "btn_talk": IntentBinding(intent="greet"),
            "btn_praise": IntentBinding(intent="praise"),
            "btn_gift": IntentBinding(intent="give_item", item="lamp"),
            "btn_revive": IntentBinding(intent="player_revive", requires_state=True),
        })
        fields = StateFieldMap({"alive": "alive", "hp": "hp", "bag": "inventory"})
        s = state(**over)
        return HostGame(s,
                        generator=lambda *a, **k: "（守门人 点了点头）是你。过来坐。",
                        throttle=no_limit(),
                        now_ms=NOW,
                        buttons=buttons,
                        state_fields=fields)

    def test_talk_button_resolves_intent(self):
        g = self._game()
        out = g.talk_button("btn_talk")
        self.assertIn("过来坐", out["reply"])

    def test_talk_button_applies_side_effect(self):
        g = self._game()
        g.talk_button("btn_praise")
        self.assertEqual(g.state.affinity, 22)

    def test_talk_button_carries_item(self):
        # 前置条件：赠物阈值 60，好感度达标才给予（未达标会被拒且 delta=-1）
        g = self._game(affinity=70)
        g.talk_button("btn_gift")
        self.assertEqual(g.state.inventory.get("lamp"), 1)
        self.assertEqual(g.state.affinity, 71, "赠物同时 +1 好感度")

    def test_talk_button_item_denied_below_threshold(self):
        """好感度不足 → 不给物品，好感度 -1。"""
        g = self._game(affinity=20)
        g.talk_button("btn_gift")
        self.assertIsNone(g.state.inventory.get("lamp"))
        self.assertEqual(g.state.affinity, 19)

    def test_unknown_button_raises(self):
        from poc.adapters import AdapterError
        g = self._game()
        with self.assertRaises(AdapterError):
            g.talk_button("btn_not_exist")

    def test_talk_button_without_table_raises(self):
        from poc.adapters import AdapterError
        g = HostGame(state(), now_ms=NOW)
        with self.assertRaises(AdapterError):
            g.talk_button("btn_talk")

    def test_state_fields_mapping_feeds_ctx(self):
        """声明式状态映射：宿主字段名与引擎字段名可以不同。"""
        g = self._game()
        out = g.talk_button("btn_revive")
        # 面板来自映射表 → 状态断言型意图被放行，不被无理由拒答
        self.assertNotIn("需要确认你的真实状态", out["reply"])

    def test_example_json_loads(self):
        """随包提供的示例映射表必须能直接装载。"""
        from poc.adapters import load_adapters
        buttons, fields = load_adapters(ROOT / "examples" / "adapters.example.json")
        self.assertEqual(buttons.resolve("btn_talk").intent, "greet")
        self.assertEqual(buttons.resolve("btn_gift_lamp").item, "lamp")
        self.assertTrue(buttons.resolve("btn_revive").requires_state)
        self.assertEqual(fields.build({"bag": {"rope": 1}})["inventory"],
                         {"rope": 1})

    def test_mapping_table_does_not_bypass_stale_check(self):
        """回归：映射表路径不得绕过面板新鲜度判定。

        缺陷实录（B2 演示暴露）：配置了 `state_fields` 后，`_ctx_for`
        直接按映射表构造 `present=True` 的面板，**跳过了 `panel_ts_ms`
        的过期检查**——面板过期 30 秒的状态断言型意图本该 fail-closed，
        却被当作可信面板放行。这是防幻觉底线的漏判。
        """
        g = self._game(panel_ts_ms=NOW - 30_000)
        out = g.talk_button("btn_revive")
        self.assertIn("需要确认你的真实状态", out["reply"],
                      "过期面板被放行——映射表路径绕过了新鲜度判定")

    def test_mapping_table_respects_missing_panel(self):
        """映射表路径同样要尊重"面板从未提供"这一态。"""
        g = self._game(panel_ts_ms=None)
        out = g.talk_button("btn_revive")
        self.assertIn("需要确认你的真实状态", out["reply"],
                      "无面板被放行——映射表路径绕过了缺失判定")

    def test_mapping_table_fresh_panel_still_allowed(self):
        """新鲜面板在映射表路径下仍应放行（修缺陷不能把功能一起修没）。"""
        g = self._game(panel_ts_ms=NOW)
        out = g.talk_button("btn_revive")
        self.assertNotIn("需要确认你的真实状态", out["reply"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

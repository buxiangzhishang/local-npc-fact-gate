"""A3 声明式映射表的红测试。

交付目标：
> `poc/adapters.py` —— 声明式映射（不写代码，只填表）：
>   - 按钮/交互 ID → `intent`；
>   - 宿主游戏状态 → 引擎 `ctx`（血量、背包、等级、游戏日 → 面板快照）。
> 验收：新增一个按钮意图**只改数据不改代码**；映射表可被宿主直接读取。

本文件定义"一张映射表应该表现成什么样"的**期望契约**。
实现落盘前必须失败；实现完成后断言不得反向迁就代码。

三条设计底线（与引擎既有纪律一致）：
1. **不猜**：按钮 ID 查不到 → 报错，不静默回退到某个"默认意图"；
2. **不编**：意图名不在注册表内 → 报错，不放行未知意图；
3. **数据即配置**：新增按钮只改数据（dict / JSON），不改任何代码路径。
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

from poc.adapters import (  # noqa: E402
    AdapterError,
    ButtonMap,
    IntentBinding,
    StateFieldMap,
    load_adapters,
)

NOW = 1_700_000_000_000


class TestIntentBinding(unittest.TestCase):
    """单条按钮绑定。"""

    def test_binding_is_frozen(self):
        b = IntentBinding(intent="praise")
        with self.assertRaises(Exception):
            b.intent = "insult"  # type: ignore[misc]

    def test_binding_defaults(self):
        b = IntentBinding(intent="greet")
        self.assertIsNone(b.item)
        self.assertFalse(b.requires_state)


class TestButtonMap(unittest.TestCase):
    """按钮 ID → 意图绑定表。"""

    def setUp(self):
        self.m = ButtonMap({
            "btn_talk": IntentBinding(intent="greet"),
            "btn_praise": IntentBinding(intent="praise"),
            "btn_gift": IntentBinding(intent="give_item", item="lamp"),
            "btn_revive": IntentBinding(intent="player_revive",
                                        requires_state=True),
        })

    def test_resolve_known_button(self):
        self.assertEqual(self.m.resolve("btn_talk").intent, "greet")
        self.assertEqual(self.m.resolve("btn_praise").intent, "praise")

    def test_resolve_carries_item(self):
        self.assertEqual(self.m.resolve("btn_gift").item, "lamp")

    def test_resolve_flags_state_requirement(self):
        self.assertTrue(self.m.resolve("btn_revive").requires_state)
        self.assertFalse(self.m.resolve("btn_talk").requires_state)

    def test_unknown_button_raises(self):
        """未知按钮必须报错——静默回退到默认意图 = 玩家点了别的按钮却得到错回应。"""
        with self.assertRaises(AdapterError):
            self.m.resolve("btn_unknown")

    def test_error_message_lists_available_buttons(self):
        """报错必须可诊断：告诉接入方有哪些合法按钮。"""
        with self.assertRaises(AdapterError) as ctx:
            self.m.resolve("btn_unknown")
        msg = str(ctx.exception)
        self.assertIn("btn_unknown", msg)
        self.assertIn("btn_talk", msg)

    def test_unknown_intent_rejected_at_build_time(self):
        """意图不在注册表内 → 构建期报错，不等到运行时才发现。"""
        with self.assertRaises(AdapterError):
            ButtonMap({"btn_x": IntentBinding(intent="not_a_real_intent")})

    def test_to_dict_is_json_serialisable(self):
        """映射表可被宿主直接读取 → 必须能导出成 JSON。"""
        d = self.m.to_dict()
        raw = json.dumps(d, ensure_ascii=False)
        self.assertIn("btn_talk", raw)

    def test_from_dict_roundtrip(self):
        d = self.m.to_dict()
        m2 = ButtonMap.from_dict(d)
        self.assertEqual(m2.resolve("btn_gift").intent, "give_item")
        self.assertEqual(m2.resolve("btn_gift").item, "lamp")

    def test_extending_only_needs_data(self):
        """核心验收：新增按钮**只改数据**，不改任何代码路径。"""
        extended = dict(self.m.to_dict())
        extended["btn_ask"] = {"intent": "ask_status"}
        m2 = ButtonMap.from_dict(extended)
        self.assertEqual(m2.resolve("btn_ask").intent, "ask_status")


class TestStateFieldMap(unittest.TestCase):
    """宿主游戏状态 → 引擎 ctx 字段映射。"""

    def setUp(self):
        self.m = StateFieldMap({
            "alive": "alive",
            "hp": "hp",
            "max_hp": "max_hp",
            "level": "level",
            "bag": "inventory",
        })

    def test_maps_host_fields_to_ctx_fields(self):
        ctx = self.m.build({
            "alive": True, "hp": 80, "max_hp": 100, "level": 3,
            "bag": {"rope": 1},
        })
        self.assertEqual(ctx["alive"], True)
        self.assertEqual(ctx["hp"], 80)
        self.assertEqual(ctx["inventory"], {"rope": 1})

    def test_missing_host_field_is_omitted(self):
        """宿主没提供的字段不进 ctx——缺失 ≠ false。"""
        ctx = self.m.build({"alive": True})
        self.assertNotIn("hp", ctx)
        self.assertNotIn("inventory", ctx)

    def test_inventory_is_copied_not_aliased(self):
        """映射不得把宿主对象直接交出去（宿主后续修改会污染引擎视图）。"""
        bag = {"rope": 1}
        ctx = self.m.build({"bag": bag})
        ctx["inventory"]["rope"] = 99
        self.assertEqual(bag["rope"], 1, "ctx 里的 inventory 必须是副本")

    def test_unmapped_extra_fields_are_ignored(self):
        ctx = self.m.build({"alive": True, "debug_flag": "x", "uid": 7})
        self.assertNotIn("debug_flag", ctx)
        self.assertNotIn("uid", ctx)

    def test_to_dict_is_json_serialisable(self):
        raw = json.dumps(self.m.to_dict(), ensure_ascii=False)
        self.assertIn("alive", raw)

    def test_from_dict_roundtrip(self):
        m2 = StateFieldMap.from_dict(self.m.to_dict())
        ctx = m2.build({"hp": 50})
        self.assertEqual(ctx["hp"], 50)


class TestLoadAdapters(unittest.TestCase):
    """从 JSON 文件装载整套映射。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wb-adapters-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))

    def _write(self, payload: dict) -> Path:
        path = self.tmp / "adapters.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_load_from_json_file(self):
        path = self._write({
            "buttons": {"btn_talk": {"intent": "greet"}},
            "state_fields": {"hp": "hp"},
        })
        buttons, fields = load_adapters(path)
        self.assertEqual(buttons.resolve("btn_talk").intent, "greet")
        self.assertEqual(fields.build({"hp": 30})["hp"], 30)

    def test_missing_file_raises(self):
        with self.assertRaises(AdapterError):
            load_adapters(self.tmp / "absent.json")

    def test_invalid_json_raises_adapter_error(self):
        path = self.tmp / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(AdapterError):
            load_adapters(path)

    def test_unknown_intent_in_file_raises(self):
        path = self._write({"buttons": {"btn_x": {"intent": "bogus"}}})
        with self.assertRaises(AdapterError):
            load_adapters(path)

    def test_data_only_extension_end_to_end(self):
        """端到端：只改 JSON，新增一个按钮即可用。"""
        path = self._write({
            "buttons": {"btn_talk": {"intent": "greet"}},
            "state_fields": {"hp": "hp"},
        })
        buttons, _ = load_adapters(path)
        self.assertEqual(buttons.resolve("btn_talk").intent, "greet")

        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["buttons"]["btn_new"] = {"intent": "praise"}
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        buttons2, _ = load_adapters(path)
        self.assertEqual(buttons2.resolve("btn_new").intent, "praise")


class TestKnownIntents(unittest.TestCase):
    """意图注册表：引擎认识的意图集合。"""

    def test_state_assertion_intents_are_registered(self):
        from poc.entry import STATE_ASSERTION_INTENTS
        from poc.adapters import KNOWN_INTENTS

        for intent in STATE_ASSERTION_INTENTS:
            self.assertIn(intent, KNOWN_INTENTS,
                          f"{intent} 是状态断言型意图，必须在注册表内")

    def test_side_effect_intents_are_registered(self):
        from poc.adapters import KNOWN_INTENTS

        for intent in ("insult", "praise", "give_item", "greet",
                       "ask_status", "ask_help"):
            self.assertIn(intent, KNOWN_INTENTS)


if __name__ == "__main__":
    unittest.main(verbosity=2)

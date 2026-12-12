"""剧情状态机与编排测试（隔离沙盒）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.contract import claims_in  # noqa: E402
from poc.runtime import Generator, TurnEngine, build_prompt  # noqa: E402
from poc.state_machine import (  # noqa: E402
    GENERIC_NAME,
    Node,
    StoryMachine,
    make_scenes,
)


class TestSceneContracts(unittest.TestCase):
    def test_four_nodes_have_distinct_constraints(self):
        scenes = make_scenes()
        self.assertEqual(set(scenes), set(Node))
        # 初遇禁止「已建立信任」，信任节点禁止「生人」——边界随节点变化
        self.assertIn("trust_earned",
                      {a.fact for a in scenes[Node.FIRST_MEET].forbidden})
        self.assertIn("stranger",
                      {a.fact for a in scenes[Node.TRUST].forbidden})
        self.assertIn("safe_here",
                      {a.fact for a in scenes[Node.CRISIS].forbidden})
        self.assertIn("safe_here",
                      {a.fact for a in scenes[Node.AFTERMATH].assertable})

    def test_generic_name_only(self):
        """演示文本不含原著角色名（版权边界）。"""
        banned = ("蛊真人", "方源", "古月")  # 原著专名，不得出现在演示
        scenes = make_scenes()
        for node, sc in scenes.items():
            for intent, text in sc.lines.items():
                for word in banned:
                    self.assertNotIn(word, text, f"{node}/{intent} 含专名 {word}")


class TestStateMachine(unittest.TestCase):
    def test_advances_after_threshold(self):
        m = StoryMachine()
        self.assertEqual(m.current, Node.FIRST_MEET)
        self.assertIsNone(m.advance())
        self.assertEqual(m.advance(), Node.TRUST)

    def test_force_jump(self):
        m = StoryMachine()
        m.force(Node.CRISIS)
        self.assertEqual(m.current, Node.CRISIS)

    def test_contract_for_disallowed_intent(self):
        m = StoryMachine()
        m.force(Node.CRISIS)
        c = m.contract_for("praise")
        self.assertFalse(c.allowed)
        self.assertIn("disallowed", c.reason)


class TestTurnEngine(unittest.TestCase):
    def test_same_intent_differs_by_node(self):
        """同一句话「你好」在四个节点给出不同反应。"""
        texts: dict[Node, str] = {}
        for node in Node:
            m = StoryMachine()
            m.force(node)
            eng = TurnEngine(m, Generator())
            texts[node] = eng.turn("greet", advance=False).text
        self.assertEqual(len(set(texts.values())), 4,
                         f"四节点应有四种反应：{texts}")

    def test_same_intent_contract_differs_by_node(self):
        """同一意图在不同节点的断言边界不同。"""
        facts: dict[Node, frozenset[str]] = {}
        for node in Node:
            m = StoryMachine()
            m.force(node)
            eng = TurnEngine(m, Generator())
            out = eng.turn("ask_status", advance=False)
            facts[node] = out.contract.assertable_facts()
        self.assertNotEqual(facts[Node.CRISIS], facts[Node.AFTERMATH])

    def test_forbidden_leak_is_degraded(self):
        m = StoryMachine()
        m.force(Node.CRISIS)
        eng = TurnEngine(m, Generator(leak="forbidden"))
        out = eng.turn("ask_status", advance=False)
        self.assertTrue(out.degraded)
        self.assertIn("forbidden:safe_here", out.verdict.violations)
        self.assertNotIn("这里很安全", out.text)

    def test_unsupported_leak_is_degraded(self):
        m = StoryMachine()
        m.force(Node.FIRST_MEET)
        eng = TurnEngine(m, Generator(leak="unsupported"))
        out = eng.turn("greet", advance=False)
        self.assertTrue(out.degraded)
        self.assertIn("unsupported:alive_asserted", out.verdict.violations)

    def test_disallowed_intent_skips_generation(self):
        m = StoryMachine()
        m.force(Node.CRISIS)
        eng = TurnEngine(m, Generator(leak="forbidden"))
        out = eng.turn("praise", advance=False)
        self.assertFalse(out.contract.allowed)
        self.assertTrue(out.verdict.ok)
        self.assertNotIn("这里很安全", out.text)

    def test_compliant_output_passes_through(self):
        m = StoryMachine()
        m.force(Node.TRUST)
        eng = TurnEngine(m, Generator())
        out = eng.turn("ask_help", advance=False)
        self.assertFalse(out.degraded)
        self.assertIn("信得过你", out.text)

    def test_prompt_carries_constraints(self):
        m = StoryMachine()
        m.force(Node.CRISIS)
        c = m.contract_for("ask_status")
        p = build_prompt(m.scene(), c, "ask_status")
        self.assertIn("danger_here", p)
        self.assertIn("safe_here", p)

    def test_no_database_touch(self):
        """沙盒不依赖主仓模块、不用 sqlite3（检查实际 import 语句）。"""
        import ast
        import poc
        mod_dir = Path(poc.__file__).parent
        for name in ("__init__.py", "contract.py", "state_machine.py", "runtime.py"):
            tree = ast.parse((mod_dir / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = {a.name.split(".")[0] for a in node.names}
                    self.assertFalse(roots & {"sqlite3", "engine", "game", "gateway"},
                                     f"{name} 引入了外部依赖：{roots}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    self.assertNotIn(node.module, ("sqlite3", "engine", "game", "gateway"),
                                     f"{name} 引入了主仓模块：{node.module}")


if __name__ == "__main__":
    unittest.main(verbosity=2)

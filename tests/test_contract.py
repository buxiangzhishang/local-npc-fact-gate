"""输出端契约校验测试（隔离沙盒）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.contract import (  # noqa: E402
    Contract,
    check_output,
    claims_in,
    decide,
    rule,
)


class TestClaimExtraction(unittest.TestCase):
    def test_extracts_declared_fact(self):
        self.assertIn("alive_asserted", claims_in("我还活着。"))
        self.assertIn("danger_here", claims_in("别出声，往后退。"))

    def test_unknown_text_claims_nothing(self):
        self.assertEqual(claims_in("（他沉默了一会儿。）"), frozenset())


class TestCheckOutput(unittest.TestCase):
    def test_compliant_text_passes(self):
        c = decide(allowed=True,
                   assertable=(rule("alive_asserted"),),
                   forbidden=(rule("safe_here"),))
        v = check_output("我还活着。", c, safe_text="安全台词")
        self.assertTrue(v.ok)
        self.assertEqual(v.safe_text, "我还活着。")

    def test_forbidden_claim_is_blocked(self):
        c = decide(allowed=True,
                   assertable=(rule("alive_asserted"),),
                   forbidden=(rule("safe_here"),))
        v = check_output("我还活着，这里很安全。", c, safe_text="安全台词")
        self.assertFalse(v.ok)
        self.assertIn("forbidden:safe_here", v.violations)
        self.assertEqual(v.safe_text, "安全台词", "违规必须降级，不能把原文给用户")

    def test_unsupported_claim_is_blocked(self):
        c = decide(allowed=True, assertable=(rule("stranger"),))
        v = check_output("站住，我还活着。", c, safe_text="安全台词")
        self.assertFalse(v.ok)
        self.assertIn("unsupported:alive_asserted", v.violations)

    def test_blacklist_beats_whitelist(self):
        """同一事实既在白名单又在黑名单时，黑名单优先（防止误列）。"""
        c = decide(allowed=True,
                   assertable=(rule("safe_here"),),
                   forbidden=(rule("safe_here"),))
        v = check_output("这里很安全。", c, safe_text="安全台词")
        self.assertFalse(v.ok)
        self.assertIn("forbidden:safe_here", v.violations)

    def test_generation_while_disallowed_is_blocked(self):
        c = decide(allowed=False)
        v = check_output("任何文本", c, safe_text="安全台词")
        self.assertFalse(v.ok)
        self.assertIn("generated_while_disallowed", v.violations)

    def test_no_claim_text_passes_even_with_empty_whitelist(self):
        c = decide(allowed=True)
        v = check_output("（他沉默。）", c, safe_text="安全台词")
        self.assertTrue(v.ok)


class TestContractShape(unittest.TestCase):
    def test_evidence_and_as_dict(self):
        c = decide(allowed=True, assertable=(rule("alive_asserted", value=True),),
                   evidence=("scene=gate",))
        d = c.as_dict()
        self.assertTrue(d["allowed"])
        self.assertEqual(d["assertable"][0]["fact"], "alive_asserted")
        self.assertEqual(d["evidence"], ["scene=gate"])

    def test_contract_is_frozen(self):
        c = Contract(allowed=True)
        with self.assertRaises(Exception):
            c.allowed = False  # type: ignore[misc]


if __name__ == "__main__":
    unittest.main(verbosity=2)

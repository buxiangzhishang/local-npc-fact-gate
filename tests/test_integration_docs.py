"""接入自检脚本的回归测试。

`examples/quickstart_check.py` 走的是"第三方照文档接入"的真实路径
（真实文件 IO、真实时钟推进）。把它纳入测试套件，防止文档与实现漂移。

文档漂移是最隐蔽的回归：文档改了、实现没改，或反之，
新接入方照文档写却跑不通。本文件让这种漂移在 CI 里就暴露。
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


class TestQuickstartCheck(unittest.TestCase):
    """自检脚本必须整体通过，且不得输出 FAIL。"""

    def test_quickstart_script_passes(self):
        script = ROOT / "examples" / "quickstart_check.py"
        self.assertTrue(script.exists(), "自检脚本缺失")

        buf = io.StringIO()
        with redirect_stdout(buf):
            try:
                runpy.run_path(str(script), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
            else:
                code = 0

        output = buf.getvalue()
        self.assertNotIn("[FAIL]", output, f"自检存在失败项：\n{output}")
        self.assertIn("16/16 项通过", output, output)
        self.assertEqual(code, 0, f"自检退出码 {code}\n{output}")

    def test_documentation_files_exist(self):
        """文档缺失 = 接入方无从下手。"""
        for rel in ("docs/接入指南.md",
                    "examples/host_reference.py",
                    "examples/quickstart_check.py",
                    "poc/entry.py", "poc/action.py", "poc/throttle.py"):
            self.assertTrue((ROOT / rel).exists(), f"缺少 {rel}")

    def test_integration_doc_mentions_all_action_types(self):
        """文档必须覆盖引擎实际支持的全部 Action 类型。"""
        from poc.entry import process  # noqa: F401  (确保可导入)

        doc = (ROOT / "docs" / "接入指南.md").read_text(encoding="utf-8")
        for kind in ("none", "change_affinity", "give_item",
                     "update_last_talk_day", "update_last_talk_ts",
                     "advance_game_day"):
            self.assertIn(kind, doc, f"接入文档未说明 Action 类型 {kind}")

    def test_integration_doc_mentions_all_throttle_policies(self):
        """文档必须覆盖全部节流策略，否则接入方会选错。"""
        from poc.throttle import _REGISTRY

        doc = (ROOT / "docs" / "接入指南.md").read_text(encoding="utf-8")
        for name in _REGISTRY:
            self.assertIn(name, doc, f"接入文档未说明节流策略 {name}")


if __name__ == "__main__":
    unittest.main(verbosity=2)

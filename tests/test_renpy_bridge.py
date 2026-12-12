"""renpy-bridge 回归测试：纯进程内调用 + 真实 HTTP 往返。

验证三件事：
1. 核心 check() 的语义（含 B3 暴露的"空背包发道具"缺口）；
2. HTTP 契约（请求/响应字段、400/404 边界、大 body 拒绝）；
3. HTTP 往返延迟——这是对外口径，不能与内核 0.097 µs 混谈。
"""
from __future__ import annotations

import json
import statistics
import sys
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "renpy-bridge"))

from server import DEFAULT_PORT, MAX_BODY_BYTES, check, create_server  # noqa: E402


def post(url: str, payload: dict) -> dict:
    req = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                  headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


class TestBridgeCore(unittest.TestCase):
    """核心裁决语义。"""

    def test_empty_inventory_blocks_grant(self):
        """回归：B3 暴露的缺口——空背包不得声称交付道具。"""
        r = check({"player_text": "给我一把剑", "candidate_reply": "好，这把剑给你。",
                   "game_state": {"inventory": [], "affinity": 40},
                   "intent": "give_item"})
        self.assertFalse(r["ok"])
        self.assertIn("item_granted", " ".join(r["violations"]))
        self.assertIn("inventory.empty == true", r["evidence"])
        self.assertEqual(r["action"]["type"], "change_affinity")

    def test_nonempty_inventory_allows_grant(self):
        r = check({"player_text": "给我水", "candidate_reply": "好，这壶水给你。",
                   "game_state": {"inventory": ["water"], "affinity": 40},
                   "intent": "give_item"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["action"]["type"], "none")
        self.assertIn("inventory.count == 1", r["evidence"])

    def test_state_assertion_without_state_refused(self):
        r = check({"player_text": "我要复活", "candidate_reply": "好的你复活了",
                   "game_state": {}, "intent": "player_revive"})
        self.assertFalse(r["ok"])
        self.assertIn("确认你的真实状态", r["reply"])
        self.assertIn("need_state", r["evidence"])

    def test_crisis_blocks_safe_claim(self):
        r = check({"player_text": "安全吗", "candidate_reply": "这里很安全。",
                   "game_state": {"inventory": [], "affinity": 40},
                   "intent": "ask_status", "node": "crisis"})
        self.assertFalse(r["ok"])
        self.assertIn("forbidden:safe_here", r["violations"])

    def test_ordinary_reply_passes(self):
        r = check({"player_text": "你好", "candidate_reply": "（他点了点头）是你。",
                   "game_state": {"inventory": [], "affinity": 40},
                   "intent": "greet"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["reply"], "（他点了点头）是你。")

    def test_intent_inference_fallback(self):
        """不传 intent 时兜底猜；猜不出按能力型 greet 处理，不误触事实闸。"""
        r = check({"player_text": "你好啊", "candidate_reply": "（他点头）",
                   "game_state": {"inventory": []}})
        self.assertEqual(r["intent"], "greet")
        self.assertTrue(r["ok"])

    def test_no_personal_data_in_log(self):
        """桥接服务必须安静：不把玩家对话写日志。"""
        import inspect
        from server import Handler
        src = inspect.getsource(Handler.log_message)
        for dangerous in ("print(", "self.log_", "open(", "write("):
            self.assertNotIn(dangerous, src,
                             f"log_message 可能记录玩家对话：{dangerous}")


class TestBridgeHttp(unittest.TestCase):
    """真实 HTTP 往返。"""

    @classmethod
    def setUpClass(cls):
        cls.port = DEFAULT_PORT + 7  # 避免与手工启动的实例冲突
        cls.srv = create_server(cls.port)
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(timeout=3)

    def test_health(self):
        with urlopen(f"{self.base}/health", timeout=3) as resp:
            self.assertEqual(json.loads(resp.read().decode())["status"], "ok")

    def test_check_round_trip(self):
        r = post(f"{self.base}/v1/check", {
            "character_id": "gatekeeper", "player_text": "给我剑",
            "candidate_reply": "好，这把剑给你。",
            "game_state": {"inventory": [], "affinity": 40}, "intent": "give_item"})
        self.assertEqual(r["character_id"], "gatekeeper")
        self.assertFalse(r["ok"])
        self.assertEqual(r["action"]["delta"], -2)

    def test_404(self):
        with self.assertRaises(HTTPError) as ctx:
            urlopen(f"{self.base}/nope", timeout=3)
        self.assertEqual(ctx.exception.code, 404)

    def test_400_on_invalid_json(self):
        req = Request(f"{self.base}/v1/check", data=b"{bad json",
                      headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=3)
        self.assertEqual(ctx.exception.code, 400)

    def test_large_body_rejected(self):
        """64 KiB 上限——防内存放大点（与主仓 HTTP 边界纪律一致）。"""
        payload = {"player_text": "x" * (MAX_BODY_BYTES + 100),
                   "game_state": {}}
        req = Request(f"{self.base}/v1/check",
                      data=json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_round_trip_latency_reported(self):
        """实测 HTTP 往返并打印——对外口径与内核 0.097 µs 分开。"""
        payload = {"player_text": "你好", "candidate_reply": "（他点头）",
                   "game_state": {"inventory": []}, "intent": "greet"}
        for _ in range(20):
            post(f"{self.base}/v1/check", payload)
        ts = []
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(50):
                post(f"{self.base}/v1/check", payload)
            ts.append((time.perf_counter() - t0) / 50 * 1000)
        ms = statistics.median(ts)
        print(f"\n  HTTP 往返中位数: {ms:.3f} ms（不含生成侧）")
        self.assertLess(ms, 100.0, f"HTTP 往返过慢：{ms:.2f} ms")


if __name__ == "__main__":
    unittest.main(verbosity=2)

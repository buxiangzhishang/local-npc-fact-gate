"""renpy-bridge —— 给文字游戏用的本地事实闸 HTTP 服务。

**纯标准库**：只用 `http.server` / `json` / `urllib`，零第三方依赖、不联网、不写库。
**不碰 .rpy**：本服务不知道 Ren'Py 的存在；任何能发 HTTP 的前端都能调。

设计边界（重要，别误解成"AI 对话"）：

- 本服务**不生成台词**。它接收调用方给的 `candidate_reply`（可以是模板、
  可以是本地模型、也可以是云端 LLM 的输出），然后判断这句话有没有
  **越过游戏状态允许的事实边界**；
- 越界 → 返回 `safe_text` 降级台词 + `violations` 证据；
  合规 → 原样放行；
- 引擎**只发建议动作**，落库永远由调用方（游戏主循环）决定。

三条实测口径（不要混谈）：
1. 内核 `decide()` 单轮 0.097 µs（零分配）——这是引擎本身；
2. 本服务一次 HTTP 往返的延迟另计（含 JSON 编解码与 socket），实测见 README；
3. 生成侧耗时完全不在本服务内——模型在调用方那边。

端点：

    POST /v1/check     事实闸校验
    GET  /health       健康检查

用法：

    python renpy-bridge/server.py --port 8765
    curl -X POST http://127.0.0.1:8765/v1/check -d '{...}'
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from poc.contract import Assertion, Verdict, check_output  # noqa: E402
from poc.contract import Contract, decide as decide_contract  # noqa: E402
from poc.state_machine import Node, StoryMachine  # noqa: E402

MAX_BODY_BYTES = 64 * 1024
DEFAULT_PORT = 8765

# 节点名 → 枚举（调用方可显式指定剧情节点；不指定则按角色默认初始节点）
NODE_MAP = {n.value: n for n in Node}

# 通用意图映射：调用方应优先显式传 intent。
# 这里只做**最保守**的关键词兜底；引擎从不猜"事实"，猜的只是"想聊什么"。
_KEYWORD_INTENTS = (
    ("insult", ("废物", "没用", "滚", "蠢")),
    ("praise", ("厉害", "不错", "谢", "好棒")),
    ("give_item", ("给你", "拿着", "送你", "赠送")),
    ("player_revive", ("复活", "重生", "起来")),
    ("kill_enemy", ("杀了", "击杀", "干掉")),
    ("stat_change", ("升级", "加点", "属性", "等级")),
)


def infer_intent(text: str) -> str:
    """从玩家文本兜底猜意图；猜不出就当普通问候（能力型，不触发事实闸）。"""
    for intent, words in _KEYWORD_INTENTS:
        if any(w in text for w in words):
            return intent
    return "greet"


def _parse_body(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError(f"请求体超过 {MAX_BODY_BYTES} 字节")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("请求体必须是 JSON 对象")
    return data


def check(payload: dict[str, Any]) -> dict[str, Any]:
    """事实闸核心：输入 → 裁决 → 结构化输出。纯函数，便于单测。"""
    player_text = str(payload.get("player_text") or "")
    candidate = str(payload.get("candidate_reply") or "")
    state = payload.get("game_state")
    if not isinstance(state, dict):
        state = {}

    intent = str(payload.get("intent") or infer_intent(player_text))
    node_name = str(payload.get("node") or "first_meet")
    node = NODE_MAP.get(node_name, Node.FIRST_MEET)

    # 状态快照：字段存在 = 面板可信；空面板 → 事实闸 fail-closed
    has_state = bool(state)
    machine = StoryMachine()
    machine.current = node
    contract = machine.contract_for(intent)

    # 裁决侧拒绝（节点明确不答 / 无状态且是状态断言）→ 不调用生成侧
    verdict: Verdict
    safe_text = contract.refusal if hasattr(contract, "refusal") else ""
    if not has_state and intent in {
        "player_revive", "player_death", "kill_enemy", "stat_change",
        "player_die", "boss_kill", "item_acquire",
    }:
        verdict = Verdict(
            False, ("need_state:game_state_missing",),
            "我需要确认你的真实状态才能回答。",
        )
    else:
        # 用 game_state 收紧契约：背包为空时，"授予道具"是越界断言。
        # 这一步由宿主（桥接层）做——引擎不知道游戏里有什么，只执行给出的契约。
        inventory = state.get("inventory")
        if intent == "give_item" and isinstance(inventory, list):
            has_item = bool(inventory)
            grant = Assertion(
                "item_granted",
                value=has_item,
                note="背包有货可交付" if has_item else "背包为空，不得声称已交付道具",
            )
            contract = decide_contract(
                allowed=True,
                assertable=(grant,) if has_item else (),
                forbidden=() if has_item else (grant,),
                evidence=(f"inventory.count == {len(inventory)}",),
            )
            if not has_item:
                safe_text = "（他翻了翻空背包）我手上没有这东西。"
        verdict = check_output(candidate, contract, safe_text=safe_text)

    # 建议动作：只给建议，不落库。越界时给"降好感"的温和惩罚；合规时无动作。
    action = {"type": "none"}
    if not verdict.ok and has_state:
        affinity = state.get("affinity")
        if isinstance(affinity, (int, float)):
            action = {"type": "change_affinity", "delta": -2}

    evidence = list(verdict.violations)
    if has_state:
        evidence.append(f"node={node.value}")
        if "inventory" in state:
            inv = state.get("inventory")
            evidence.append(
                "inventory.empty == true" if not inv else f"inventory.count == {len(inv)}"
            )
        if "affinity" in state:
            evidence.append(f"affinity == {state['affinity']}")

    return {
        "reply": verdict.safe_text if not verdict.ok else (candidate or verdict.safe_text),
        "action": action,
        "evidence": " | ".join(evidence) if evidence else "ok",
        "ok": verdict.ok,
        "node": node.value,
        "intent": intent,
        "character_id": str(payload.get("character_id") or "default"),
        "violations": list(verdict.violations),
    }


class Handler(BaseHTTPRequestHandler):
    """极简 HTTP 处理器：只做编解码与路由，业务全在 check()。"""

    server_version = "renpy-bridge/1.0"

    def _send(self, code: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        if self.path == "/health":
            self._send(200, {"status": "ok", "service": "renpy-bridge"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/check":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                raise ValueError("空的请求体")
            payload = _parse_body(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send(400, {"error": f"invalid request: {exc}"})
            return
        except Exception as exc:  # 兜底：服务不能因单个坏请求崩
            self._send(500, {"error": f"internal error: {type(exc).__name__}"})
            return
        self._send(200, check(payload))

    def log_message(self, fmt: str, *args: Any) -> None:
        # 安静模式：桥接服务不该把玩家对话写进服务器日志（隐私）
        pass


def create_server(port: int = DEFAULT_PORT, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    """构造服务（供测试进程内调用，不阻塞）。"""
    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="本地事实桥接服务（纯标准库）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args(argv)
    srv = create_server(args.port, args.host)
    print(f"事实闸已启动：http://{args.host}:{args.port}/v1/check  （Ctrl-C 停止）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

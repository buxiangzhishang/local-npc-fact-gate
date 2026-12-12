"""接入自检脚本 —— 按 `docs/接入指南.md` 的步骤从零走一遍。

用途：验证"第三方照文档接入"这条路径真的能跑通，
而不是只在测试夹具里成立。全部走真实文件 IO。

运行：python examples/quickstart_check.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.host_reference import (  # noqa: E402
    GameState,
    HostGame,
    SaveCorruptError,
    SaveStore,
    execute_action,
)
from poc.action import Action  # noqa: E402
from poc.throttle import cooldown, daily  # noqa: E402

PASS = "PASS"
FAIL = "FAIL"


def section(title: str) -> None:
    print()
    print("=" * 60)
    print(title)
    print("=" * 60)


def check(label: str, ok: bool, detail: str = "") -> bool:
    print(f"[{PASS if ok else FAIL}] {label}" + (f" — {detail}" if detail else ""))
    return ok


def main() -> int:
    results: list[bool] = []
    tmp = Path(tempfile.mkdtemp(prefix="wb-quickstart-"))

    section("步骤 1 · 准备存档")
    store = SaveStore(tmp / "save.json", save_id="player1")
    state = store.load()
    results.append(check("新档 load() 返回默认存档", state.save_id == "player1"))
    state.panel_ts_ms = 1_700_000_000_000
    state.alive = True
    state.hp = 80
    state.max_hp = 100
    state.level = 3
    state.game_day = 6
    state.last_talk_day = 5
    state.affinity = 20

    section("步骤 2 · 选节流策略（每 3 分钟一次）")
    policy = cooldown(minutes=3)
    results.append(check("策略为 cooldown", policy.name == "cooldown"))

    section("步骤 3 · 接入对话")
    calls = []

    def gen(text: str) -> str:
        calls.append(text)
        return "（守门人 点了点头）是你。过来坐。"

    # 宿主自带时钟：cooldown 这类按时间判定的策略依赖宿主的时间源。
    # 真实接入用 time.time()；这里用可推进的假时钟模拟"过了 3 分钟"。
    clock_now = 1_700_000_000_000

    def clock() -> int:
        return clock_now

    def advance(minutes: float) -> None:
        nonlocal clock_now
        clock_now += int(minutes * 60_000)

    game = HostGame(state, generator=gen, throttle=policy, store=store, clock=clock)
    out = game.talk("你好", intent="greet", state_version=42)
    results.append(check("拿到回复", bool(out["reply"]), repr(out["reply"])))
    results.append(check("生成侧被调用", len(calls) == 1))
    results.append(check("Action 类型受限",
                         set(out["action"].params) <= {"delta", "intent", "granted",
                                                      "affinity", "day", "ts"}))

    section("步骤 4 · 意图映射（按钮 → 意图）")
    BUTTON_TO_INTENT = {
        "btn_talk": "greet", "btn_praise": "praise",
        "btn_insult": "insult", "btn_gift": "give_item",
    }
    intent = BUTTON_TO_INTENT["btn_praise"]
    results.append(check("按钮映射到意图", intent == "praise"))
    advance(4)  # 冷却窗口已过
    out2 = game.talk("你真厉害", intent=intent, state_version=43)
    results.append(check("praise 产出 change_affinity",
                         out2["action"].type == "change_affinity"))
    results.append(check("好感度已落库", state.affinity == 22,
                         f"affinity={state.affinity}"))

    section("步骤 5 · 幂等（同一 state_version 重发）")
    before = state.affinity
    out3 = game.talk("你真厉害", intent="praise", state_version=43)
    results.append(check("复用上一轮回复", out3["reply"] == out2["reply"]))
    results.append(check("不重复加好感", state.affinity == before,
                         f"affinity={state.affinity}"))

    section("步骤 6 · 事实闸（无面板的状态断言）")
    advance(4)  # 再过一次冷却，否则会先被节流拦下
    out4 = game.talk("我要复活", intent="player_revive", state_payload=None)
    results.append(check("拒答而非编造",
                         "需要确认你的真实状态" in out4["reply"], repr(out4["reply"])))
    results.append(check("拒答不改变好感度", state.affinity == before))

    section("步骤 7 · 存档落盘与 Fail-fast")
    results.append(check("存档文件已生成", (tmp / "save.json").exists()))
    data = json.loads((tmp / "save.json").read_text(encoding="utf-8"))
    results.append(check("存档含好感度", data.get("affinity") == state.affinity))
    (tmp / "save.json").write_text("{broken", encoding="utf-8")
    try:
        store.load()
        results.append(check("损坏存档报错", False, "未抛异常"))
    except SaveCorruptError:
        results.append(check("损坏存档报错", True))

    section("步骤 8 · 未知 Action 必须报错")
    try:
        execute_action(state, Action(type="teleport", params={}))
        results.append(check("未知 Action 报错", False, "未抛异常"))
    except ValueError:
        results.append(check("未知 Action 报错", True))

    section("自检汇总")
    passed = sum(1 for r in results if r)
    print(f"{passed}/{len(results)} 项通过")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

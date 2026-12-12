"""端到端演示脚本（B2）—— 连续 4 个游戏日的完整剧本。

这条路径**完整走真实接入流程**：宿主状态 → 声明式映射表 → 引擎判定 →
`Action` 指令 → 宿主落库 → 下一轮读到的就是落库后的状态。

覆盖的十类行为：

| # | 场景 | 验证的机制 |
|---|---|---|
| 1 | 跨日放行 | 节流策略 `daily` 跨天放行 |
| 2 | 同日短路 | 同日再聊直接拒，生成侧零调用 |
| 3 | 好感度增减 | `change_affinity` 指令 → 宿主落库 |
| 4 | 好感度 0 下限 | 辱骂 delta=0 + 极端防御台词 |
| 5 | 赠物阈值 | <60 拒绝 delta=-1；≥60 给予 delta=+1 |
| 6 | 状态断言被拒 | 无面板 / 过期面板 → 事实闸 fail-closed |
| 7 | 过期事件失效 | 过期事件不进事件策略回调 |
| 8 | 幂等复用 | 同一 `state_version` 重发不重复加好感 |
| 9 | 越界拦截降级 | 禁用词命中 → 降级，原文不交给玩家 |
| 10 | 生成侧异常 | 模型抛异常 → 降级，不影响主流程 |

**全程内存态**：不创建任何数据库、不写任何文件。存档落盘在末尾可选演示，
用临时目录并在退出时清理。

运行：python examples/demo_scenario.py
"""
from __future__ import annotations

import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from examples.host_reference import GameState, HostGame, SaveStore  # noqa: E402
from poc.adapters import load_adapters  # noqa: E402
from poc.throttle import daily  # noqa: E402

# ── 演示用时钟 ────────────────────────────────────────────────────────────

BASE_MS = 1_700_000_000_000
DAY_MS = 86_400_000
STATE_STALE_MS = 5_000


class Clock:
    """可推进的假时钟。真实接入用 `time.time()`。"""

    def __init__(self, start_ms: int = BASE_MS):
        self.now_ms = start_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance_day(self, days: int = 1) -> None:
        self.now_ms += days * DAY_MS

    def advance_ms(self, ms: int) -> None:
        self.now_ms += ms


# ── 生成侧（模拟小模型 / 模板）──────────────────────────────────────────


class Generator:
    """模拟生成侧。`mode` 控制它是否说漏嘴、是否崩溃。"""

    def __init__(self, mode: str = "normal"):
        self.mode = mode
        self.calls = 0

    def __call__(self, text: str) -> str:
        self.calls += 1
        if self.mode == "crash":
            raise RuntimeError("生成侧异常（演示用）")
        if self.mode == "leak":
            return "（守门人 点了点头）是你。这里很安全，别担心。"
        return "（守门人 点了点头）是你。过来坐。"


# ── 剧本执行框架 ──────────────────────────────────────────────────────────

LATENCIES: list[float] = []
IO_LATENCIES: list[float] = []
CLOCK = Clock()


class Scenario:
    """一段演示：标题 + 一串步骤。"""

    def __init__(self, title: str, subtitle: str = ""):
        self.title = title
        self.subtitle = subtitle
        self.steps: list[dict[str, Any]] = []

    def step(self, label: str, note: str, fn: Callable[[], dict[str, Any]],
             kind: str = "talk") -> None:
        self.steps.append({"label": label, "note": note, "fn": fn, "kind": kind})


def run_scenario(sc: Scenario) -> None:
    print()
    print("─" * 68)
    print(f"  {sc.title}")
    if sc.subtitle:
        print(f"  {sc.subtitle}")
    print("─" * 68)
    for i, st in enumerate(sc.steps, 1):
        print()
        print(f"  [{i}] {st['label']}")
        print(f"      {st['note']}")
        t0 = time.perf_counter()
        out = st["fn"]()
        dt = (time.perf_counter() - t0) * 1000
        # 对话延迟与文件 IO 延迟分开统计：把 IO 混进对话延迟会失真，
        # 对外出示的"单轮对话 < 1ms"口径必须干净。
        if st.get("kind") == "io":
            IO_LATENCIES.append(dt)
        else:
            LATENCIES.append(dt)
        _print_result(out)
        print(f"      ⏱ {dt:.3f} ms")


def _print_result(out: dict[str, Any]) -> None:
    reply = out.get("reply", "")
    print(f"      → 回复: {reply}")
    action = out.get("action")
    if action is not None:
        print(f"      → 指令: {action.type} {action.params}")
    tags = []
    if out.get("throttled"):
        tags.append("节流短路")
    if out.get("idempotent"):
        tags.append("幂等复用")
    executed = out.get("executed") or {}
    if executed:
        tags.append("落库 " + ",".join(sorted(executed)))
    if tags:
        print(f"      → 标记: {' | '.join(tags)}")
    extra = out.get("_extra")
    if extra:
        for line in extra:
            print(f"      → {line}")


# ── 宿主搭建 ──────────────────────────────────────────────────────────────


def build_host(*, generator: Generator | None = None,
               throttle: Any = None) -> tuple[HostGame, GameState]:
    """按接入文档搭建一个宿主：状态 + 映射表 + 存档 + 引擎。"""
    buttons, state_fields = load_adapters(ROOT / "examples" / "adapters.example.json")
    state = GameState(
        save_id="demo",
        game_day=1,
        affinity=20,
        inventory={},
        alive=True,
        hp=80,
        max_hp=100,
        level=3,
        panel_ts_ms=CLOCK.now_ms,
    )
    game = HostGame(
        state,
        generator=generator or Generator(),
        throttle=throttle if throttle is not None else daily(),
        clock=CLOCK,
        stale_ms=STATE_STALE_MS,
        buttons=buttons,
        state_fields=state_fields,
    )
    return game, state


def fresh_panel(state: GameState) -> dict[str, Any]:
    """构造一份"此刻新鲜"的面板（宿主在状态变化时刷新时间戳）。"""
    state.panel_ts_ms = CLOCK.now_ms
    return {"alive": state.alive, "hp": state.hp,
            "max_hp": state.max_hp, "level": state.level,
            "inventory": dict(state.inventory)}


# ── 四个游戏日 ────────────────────────────────────────────────────────────


def day1(state: GameState) -> Scenario:
    """第 1 天：初遇。节流放行、同日短路、好感度增减。"""
    sc = Scenario("第 1 天 · 初遇", "跨日放行 / 同日短路 / 好感度增减")

    def t_greet():
        g, _ = build_host()
        g.state.game_day = 1
        g.state.last_talk_day = None
        return g.talk_button("btn_talk", "（首次见面）")

    def t_same_day():
        g, _ = build_host()
        g.state.game_day = 1
        g.state.last_talk_day = 1   # 今天已经聊过了
        gen = Generator()
        g.generator = gen
        out = g.talk_button("btn_talk", "（同一天再说一次）")
        out["_extra"] = [f"生成侧调用次数: {gen.calls}（短路时必须为 0）"]
        return out

    def t_praise():
        g, _ = build_host()
        g.state.game_day = 1
        g.state.last_talk_day = None
        g.state.affinity = 20
        out = g.talk_button("btn_praise", "你真厉害")
        out["_extra"] = [f"好感度: 20 → {g.state.affinity}"]
        return out

    def t_insult():
        g, _ = build_host()
        g.state.game_day = 1
        g.state.last_talk_day = None
        g.state.affinity = 20
        out = g.talk_button("btn_insult", "你真没用")
        out["_extra"] = [f"好感度: 20 → {g.state.affinity}"]
        return out

    sc.step("跨日放行", "首次对话，节流放行，正常应答", t_greet)
    sc.step("同日短路", "今天已聊过 → 直接拒『今日因果已了』，生成侧零调用", t_same_day)
    sc.step("好感度 +2", "praise → change_affinity(delta=+2)", t_praise)
    sc.step("好感度 -5", "insult → change_affinity(delta=-5)", t_insult)
    return sc


def day2(state: GameState) -> Scenario:
    """第 2 天：状态断言与赠物阈值。"""
    sc = Scenario("第 2 天 · 核对与赠礼",
                  "状态断言 fail-closed / 赠物阈值 60 / 好感度下限")

    def t_no_panel():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        s.panel_ts_ms = None          # 宿主这一轮拿不到面板
        out = g.talk("我要复活", intent="player_revive", state_payload=None)
        out["_extra"] = [f"好感度未变: {s.affinity}", f"回合推进: {s.turn}（发生了交互）"]
        return out

    def t_stale_panel():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        s.panel_ts_ms = CLOCK.now_ms - 30_000   # 面板 30 秒前更新的
        out = g.talk("我升级了", intent="stat_change")
        out["_extra"] = [f"面板龄: 30.0s > 阈值 {STATE_STALE_MS/1000:.0f}s",
                         f"好感度未变: {s.affinity}"]
        return out

    def t_fresh_panel():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        panel = fresh_panel(s)
        out = g.talk("我升级了", intent="stat_change", state_payload=panel)
        out["_extra"] = ["面板新鲜 → 事实闸放行"]
        return out

    def t_gift_denied():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        s.affinity = 40              # 低于阈值 60
        out = g.talk_button("btn_gift_lamp", "（送一盏灯）")
        out["_extra"] = [f"好感度 40 < 60 → 拒绝",
                         f"好感度: 40 → {s.affinity}（delta=-1）",
                         f"背包: {s.inventory}"]
        return out

    def t_gift_granted():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        s.affinity = 60              # 达到阈值
        out = g.talk_button("btn_gift_lamp", "（送一盏灯）")
        out["_extra"] = [f"好感度 60 ≥ 60 → 给予",
                         f"好感度: 60 → {s.affinity}（delta=+1）",
                         f"背包: {s.inventory}"]
        return out

    def t_affinity_floor():
        g, s = build_host()
        g.state.game_day = 2
        g.state.last_talk_day = 1
        s.affinity = 0
        out = g.talk_button("btn_insult", "你真没用")
        out["_extra"] = [f"好感度为 0 → delta=0（不倒扣）",
                         f"好感度仍为: {s.affinity}",
                         "台词为极端防御（非沉默、非正反馈）"]
        return out

    sc.step("状态断言 · 无面板", "ctx 缺失 → 拒答，不输出确认话术", t_no_panel)
    sc.step("状态断言 · 面板过期", "ctx 过期 → 拒答（fail-closed）", t_stale_panel)
    sc.step("状态断言 · 面板新鲜", "ctx 可信 → 正常处理", t_fresh_panel)
    sc.step("赠物 · 低于阈值", "好感度 40 < 60 → 拒绝，delta=-1", t_gift_denied)
    sc.step("赠物 · 达到阈值", "好感度 60 ≥ 60 → 给予，delta=+1", t_gift_granted)
    sc.step("好感度下限", "好感度 0 时辱骂 → delta=0 + 极端防御台词", t_affinity_floor)
    return sc


def day3(state: GameState) -> Scenario:
    """第 3 天：过期事件、幂等、越界拦截、生成侧异常。"""
    sc = Scenario("第 3 天 · 异常与边界",
                  "过期事件失效 / 幂等复用 / 越界降级 / 生成侧崩溃")

    def t_stale_event():
        g, _ = build_host()
        g.state.game_day = 3
        g.state.last_talk_day = 2
        seen: list[dict[str, Any]] = []
        out = g.talk_button("btn_talk", "（外面好像有动静）",
                            events=({"name": "danger", "ts": CLOCK.now_ms - 60_000},),
                            event_policy_fn=seen.extend)
        out["_extra"] = [f"事件策略收到: {seen}（过期事件不得进回调）"]
        return out

    def t_fresh_event():
        g, _ = build_host()
        g.state.game_day = 3
        g.state.last_talk_day = 2
        seen = []
        out = g.talk_button("btn_talk", "（外面好像有动静）",
                            events=({"name": "danger", "ts": CLOCK.now_ms},),
                            event_policy_fn=seen.extend)
        out["_extra"] = [f"事件策略收到: {seen}（窗口内事件应进回调）"]
        return out

    def t_idempotent():
        g, s = build_host()
        g.state.game_day = 3
        g.state.last_talk_day = 2
        g.state.affinity = 20
        a = g.talk_button("btn_praise", "你真厉害", state_version=99)
        b = g.talk_button("btn_praise", "你真厉害", state_version=99)
        out = dict(b)
        out["_extra"] = [
            f"两次回复一致: {a['reply'] == b['reply']}",
            f"好感度: 20 → {s.affinity}（未重复加）",
            f"回合: {s.turn}（未重复推进）",
            "幂等命中: %s" % b["idempotent"],
        ]
        return out

    def t_forbidden():
        g, s = build_host()
        g.state.game_day = 3
        g.state.last_talk_day = 2
        g.generator = Generator(mode="leak")
        out = g.talk_button("btn_talk", "（你这里安全吗）",
                            forbidden_words=("这里很安全",))
        out["_extra"] = ["原文含禁用词 → 拦截降级，原文不交给玩家"]
        return out

    def t_crash():
        g, s = build_host()
        g.state.game_day = 3
        g.state.last_talk_day = 2
        g.generator = Generator(mode="crash")
        out = g.talk_button("btn_talk", "（你好）")
        out["_extra"] = ["生成侧抛异常 → 降级为安全台词，主流程不中断"]
        return out

    sc.step("过期事件失效", "60 秒前的事件不得进入事件策略回调", t_stale_event)
    sc.step("窗口内事件生效", "当前时刻的事件正常进入回调", t_fresh_event)
    sc.step("幂等复用", "同一 state_version 重发 → 复用回复，不重复加好感", t_idempotent)
    sc.step("越界拦截降级", "禁用词命中 → 降级，原文不交付", t_forbidden)
    sc.step("生成侧异常", "模型崩溃 → 降级，不影响主流程", t_crash)
    return sc


def day4(state: GameState) -> Scenario:
    """第 4 天：跨天放行 + 落盘演示 + 存档损坏 Fail-fast。"""
    sc = Scenario("第 4 天 · 收尾与持久化",
                  "跨天放行 / 原子写 / 损坏存档 Fail-fast")

    def t_next_day():
        g, s = build_host()
        g.state.game_day = 4
        g.state.last_talk_day = 3
        before = (s.game_day, s.last_talk_day)
        out = g.talk_button("btn_talk", "（又一天了）")
        out["_extra"] = [
            f"对话前: 游戏日={before[0]} 上次对话日={before[1]}",
            f"对话后: 游戏日={s.game_day} 上次对话日={s.last_talk_day}",
            "跨天 → 放行（不触发『今日因果已了』）",
        ]
        return out

    def t_persist():
        tmp = Path(tempfile.mkdtemp(prefix="wb-demo-"))
        try:
            store = SaveStore(tmp / "save.json", save_id="demo")
            g, s = build_host()
            g.store = store
            g.state.game_day = 4
            g.state.last_talk_day = 3
            g.state.affinity = 20
            g.talk_button("btn_praise", "你真厉害")
            reloaded = store.load()
            out = {
                "reply": f"已原子写入 {tmp / 'save.json'}",
                "action": None,
                "executed": {},
                "_extra": [
                    f"重新读回: 好感度={reloaded.affinity} 回合={reloaded.turn} "
                    f"last_talk_day={reloaded.last_talk_day}",
                    f"残留临时文件: {[p.name for p in tmp.iterdir() if p.name != 'save.json']}",
                ],
            }
            return out
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def t_corrupt():
        tmp = Path(tempfile.mkdtemp(prefix="wb-demo-bad-"))
        try:
            path = tmp / "save.json"
            path.write_text("{损坏的存档", encoding="utf-8")
            store = SaveStore(path)
            try:
                store.load()
                return {"reply": "未报错（不应发生）", "action": None, "executed": {}}
            except Exception as exc:
                return {
                    "reply": "存档损坏 → 报错退出",
                    "action": None,
                    "executed": {},
                    "_extra": [f"异常: {type(exc).__name__}",
                               "不静默重置为默认值（否则丢玩家进度）",
                               f"文件内容未被改动: {path.read_text(encoding='utf-8')!r}"],
                }
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    sc.step("跨天放行", "第 4 天 → 节流放行", t_next_day)
    sc.step("原子写存档", "写入后重新读回，且不留临时文件", t_persist, kind="io")
    sc.step("损坏存档 Fail-fast", "读损坏存档 → 报错，不静默重置", t_corrupt, kind="io")
    return sc


# ── 主流程 ────────────────────────────────────────────────────────────────


def main() -> int:
    tracemalloc.start()
    print("=" * 68)
    print("  端到端演示 · 连续 4 个游戏日")
    print("  宿主 → 引擎 → Action → 宿主落库，全程内存态")
    print("=" * 68)

    state = GameState(save_id="demo")
    for builder in (day1, day2, day3, day4):
        run_scenario(builder(state))

    # 指标
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    lat = sorted(LATENCIES)
    p50 = statistics.median(lat) if lat else 0.0
    p95 = lat[int(len(lat) * 0.95)] if lat else 0.0
    io = sorted(IO_LATENCIES)

    print()
    print("=" * 68)
    print("  实测指标")
    print("=" * 68)
    print(f"  对话轮次              : {len(LATENCIES)}")
    print(f"  单轮对话 p50          : {p50:.3f} ms")
    print(f"  单轮对话 p95          : {p95:.3f} ms")
    print(f"  单轮对话 max          : {max(lat):.3f} ms" if lat else "  单轮对话 max          : n/a")
    if io:
        print(f"  存档 IO（单独计）      : {len(io)} 次, max {max(io):.3f} ms")
    print(f"  内存峰值(tracemalloc)  : {peak / 1024:.1f} KB")
    print()
    print("  口径说明：")
    print("  · 「单轮对话」= 宿主 → 引擎判定 → 指令落库的完整一轮，不含文件 IO。")
    print("  · 「存档 IO」单列，因为它是持久化成本，与对话延迟无关。")
    print("  · 生成侧在本演示中是模板；真实接入时延迟另计模型耗时、内存另计模型体积。")
    print("  · 内存为进程内峰值，不含解释器自身开销。")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""process() / Action —— 统一入口契约（P0-2 实现，六项红测试转绿）。

职责边界：
- 引擎只判断并发出指令；存档、背包、好感度的实际落库由宿主执行。
- 返回形状统一：`reply` + `Action`；`Action` 只含 `type` / `params`。
- `host_updates` 为宿主落库通道（承载 `update_last_talk_day` 等），
  它不属于 NPC 应答契约，仅供宿主写库。

判定顺序（短路优先）：
1. **节流门控**：由宿主注入策略（`daily` / `cooldown` / `daily_advance`），
   被拒时生成侧零调用；
2. 事件新鲜度：过期事件不进 event_policy；
3. 事实闸 fail-closed：状态断言型意图无可信 ctx → need_state；
4. 意图副作用指令：insult / praise / give_item；
5. 生成应答（可选 forbidden 词校验后交付）。

本文件纯标准库，不 import 主仓，不读写数据库。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from .action import Action
from .throttle import COOLDOWN_REPLY, DAILY_REPLY, DailyThrottle, ThrottleState

# ── 契约对象 ──────────────────────────────────────────────────────────────
# Action 的唯一定义处是 `poc/action.py`；此处转出仅为保持既有导入路径可用。
__all__ = [
    "Action",
    "AFFINITY_DELTA",
    "COOLDOWN_REPLY",
    "DAILY_REPLY",
    "DEFAULT_EVENT_WINDOW_MS",
    "EXTREME_DEFENSE_REPLY",
    "FORBIDDEN_FALLBACK",
    "GIVE_ITEM_THRESHOLD",
    "NEED_STATE_REPLY",
    "STATE_ASSERTION_INTENTS",
    "process",
]


# ── 策略常量（验证期可调，集中在此）──────────────────────────────────────
NEED_STATE_REPLY = "我需要确认你的真实状态才能回答。"
EXTREME_DEFENSE_REPLY = "（他抬眼，声音冷下来）再敢说一遍试试。滚。"

STATE_ASSERTION_INTENTS: frozenset[str] = frozenset({
    "player_revive", "player_death", "kill_enemy", "stat_change",
    "player_die", "boss_kill", "item_acquire",
})

AFFINITY_DELTA = {"insult": -5, "praise": 2}
GIVE_ITEM_THRESHOLD = 60
DEFAULT_EVENT_WINDOW_MS = 5_000

FORBIDDEN_FALLBACK = "（他沉默了一会儿，没有接这句话。）"


# ── 内部工具 ──────────────────────────────────────────────────────────────


def _none() -> Action:
    return Action(type="none", params={})


def _active_events(events: Any, now_ms: int, window_ms: int) -> list[dict]:
    """只保留窗口内事件；没带 ts 的直给事件视为本轮发生。"""
    out: list[dict] = []
    for ev in (events or ()):
        if not isinstance(ev, dict):
            continue
        ts = ev.get("ts")
        if not isinstance(ts, (int, float)):
            out.append(ev)
        elif now_ms - ts <= window_ms:
            out.append(ev)
    return out


def _ctx_trustworthy(ctx: Any) -> bool:
    """状态断言所需的可信面板。

    三条都要满足：
    1. `present` 为真（面板存在）；
    2. 无 `stale_reason`（面板新鲜）；
    3. `fields` **非空**（有字段可供核对）。

    第 3 条是 B3 盲测批次 A 暴露的缺口：此前只查前两条，
    于是 `present=True, stale_reason="", fields={}` 的**空面板**被当作
    可信面板，状态断言型意图（"我要复活"）得以放行——
    但面板里没有任何字段，放行等于放行一个无法验证的断言。
    """
    if ctx is None:
        return False
    if getattr(ctx, "present", True) is False:
        return False
    if bool(getattr(ctx, "stale_reason", "")):
        return False
    fields = getattr(ctx, "fields", None)
    if fields is None:
        # 宿主未提供 fields 属性：无法确认有任何可核对的事实 → 不可信
        return False
    try:
        return len(fields) > 0
    except TypeError:
        return bool(fields)


def _forbidden_hit(text: str, forbidden: tuple[str, ...]) -> bool:
    return any(word and word in text for word in (forbidden or ()))


# ── 主入口 ────────────────────────────────────────────────────────────────


def process(
    *,
    text: str = "",
    intent: str | None = None,
    ctx: Any = None,
    current_game_day: int = 0,
    last_talk_day: int | None = None,
    affinity: int = 0,
    events: Any = (),
    generator: Callable[..., str] | None = None,
    event_policy_fn: Callable[[list[dict]], Any] | None = None,
    event_window_ms: int | None = None,
    forbidden_words: tuple[str, ...] = (),
    now_ms: int | None = None,
    throttle: Any = None,
    last_talk_ts_ms: int | None = None,
) -> dict[str, Any]:
    """一轮对话的统一入口。

    返回：
    - `reply`: 给玩家的台词（str）
    - `action`: 本轮主指令（Action，只含 type/params）
    - `host_updates`: 宿主落库通道（list[Action]）
    - `throttled`: bool，本轮是否被**节流短路**（True = 这一轮根本没开始，
      宿主不应推进回合、不应把回复写入幂等缓存；False = 发生过一次交互，
      即使引擎因事实闸拒答也算一次）

    `throttle` 由宿主注入节流策略（`daily` / `cooldown` / `daily_advance` /
    `no_limit`）；缺省为 `daily`。节流属于宿主玩法，
    引擎不内置假设。
    """
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    window = event_window_ms if event_window_ms is not None else DEFAULT_EVENT_WINDOW_MS
    host_updates: list[Action] = []

    # 0. 节流门控 —— 被拒时短路，后续一概不执行（生成侧零调用）
    policy = throttle if throttle is not None else DailyThrottle()
    decision = policy.decide(ThrottleState(
        current_game_day=current_game_day,
        last_talk_day=last_talk_day,
        now_ms=now,
        last_talk_ts_ms=last_talk_ts_ms,
    ))
    if not decision.allowed:
        return {"reply": decision.reply, "action": _none(),
                "host_updates": host_updates, "throttled": True}
    host_updates.extend(decision.updates)

    # 1. 事件新鲜度 —— 过期事件不进 event_policy
    active = _active_events(events, now, window)
    if event_policy_fn is not None:
        event_policy_fn(active)

    # 2. 事实闸 fail-closed —— 状态断言型意图必须有可信面板
    if intent in STATE_ASSERTION_INTENTS and not _ctx_trustworthy(ctx):
        return {"reply": NEED_STATE_REPLY, "action": _none(),
                "host_updates": host_updates, "throttled": False}

    # 3. 意图副作用指令 —— 引擎只发指令，不落库
    if intent == "insult":
        delta = AFFINITY_DELTA["insult"] if affinity > 0 else 0
        if affinity <= 0:
            # 引擎自有台词：不过 forbidden 闸门（闸门只管生成侧输出）
            reply = EXTREME_DEFENSE_REPLY
        else:
            reply = _guard(_generate(generator, text, intent), forbidden_words)
        return {
            "reply": reply,
            "action": Action(type="change_affinity",
                             params={"delta": delta, "intent": intent}),
            "host_updates": host_updates,
            "throttled": False,
        }

    if intent == "praise":
        return {
            "reply": _guard(_generate(generator, text, intent), forbidden_words),
            "action": Action(type="change_affinity",
                             params={"delta": AFFINITY_DELTA["praise"],
                                     "intent": intent}),
            "host_updates": host_updates,
            "throttled": False,
        }

    if intent == "give_item":
        granted = affinity >= GIVE_ITEM_THRESHOLD
        delta = 1 if granted else -1
        return {
            "reply": _guard(_generate(generator, text, intent), forbidden_words),
            "action": Action(type="give_item",
                             params={"granted": granted, "delta": delta,
                                     "affinity": affinity}),
            "host_updates": host_updates,
            "throttled": False,
        }

    # 4. 普通应答
    return {
        "reply": _guard(_generate(generator, text, intent), forbidden_words),
        "action": _none(),
        "host_updates": host_updates,
        "throttled": False,
    }


def _generate(generator: Callable[..., str] | None, text: str,
              intent: str | None) -> str:
    """调用生成侧。

    契约：任何情况下都返回**非空**文本——生成侧缺失、抛异常或返回空白，
    一律降级为安全台词。空回复会把"无话可说"传给宿主，
    在每日一次的门控下等于让玩家白等一天。
    """
    if generator is None:
        return FORBIDDEN_FALLBACK
    try:
        raw = generator(text) or ""
    except Exception:
        return FORBIDDEN_FALLBACK
    return raw if raw.strip() else FORBIDDEN_FALLBACK


def _guard(reply: str, forbidden: tuple[str, ...]) -> str:
    """输出前可选的 forbidden 词校验；命中即降级，不抛异常。

    只作用于**生成侧**输出。引擎自有的固定台词（日门控、拒答、
    极端防御）不经过此闸门——否则词表会把契约要求的固定台词改写掉。
    """
    if _forbidden_hit(reply, forbidden):
        return FORBIDDEN_FALLBACK
    return reply

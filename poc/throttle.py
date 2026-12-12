"""节流策略（Throttle）—— A1 实现。

职责边界：**节流判定属于"宿主玩法"，不属于"世界事实"**。
因此引擎不内置"一天一次"这一假设，而是提供三种现成策略，
由宿主按自己的玩法注入；引擎只负责按策略判定"这一轮该不该接"。

| 策略 | 语义 | 典型场景 |
|---|---|---|
| `daily` | 同一游戏日只允许一次，跨日放行 | 每日一次免费对话 |
| `cooldown` | 距上次对话满 N 毫秒放行 | 每 2–3 分钟一次 |
| `daily_advance` | 同一游戏日只允许一次，且对话本身推进游戏日 | 回合制剧情推进 |

判定纪律：
- **fail-closed**：日序倒退（时钟回拨）或时间戳在未来，一律拒答，不得放行；
- **短路优先**：节流判定位于生成侧之前，被拒时生成侧零调用；
- **引擎不落库**：只产出 `Action` 指令，由宿主执行。

对应设计约定。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .action import Action

# ── 文案常量 ──────────────────────────────────────────────────────────────

DAILY_REPLY = "今日因果已了，明日再来。"
COOLDOWN_REPLY = "（他侧过脸）还没到说话的时候。稍等。"

DEFAULT_COOLDOWN_MS = 120_000  # 2 分钟


# ── 输入 / 输出形状 ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class ThrottleState:
    """节流判定所需的宿主状态。

    `cooldown_ms` **不在此处**：冷却窗口是策略自身的配置，
    由宿主构造策略时给出，避免两个来源互相覆盖。
    """

    current_game_day: int
    last_talk_day: int | None
    now_ms: int
    last_talk_ts_ms: int | None = None


@dataclass(frozen=True)
class ThrottleDecision:
    """节流判定结果。

    - `allowed=False` → 本轮不接，宿主应直接返回 `reply`；
    - `updates` → 宿主需要落库的指令（引擎只发指令，不落库）。
    """

    allowed: bool
    reply: str = ""
    reason: str = ""
    updates: tuple[Action, ...] = field(default_factory=tuple)


# ── 策略实现 ──────────────────────────────────────────────────────────────


class ThrottlePolicy:
    """节流策略基类。"""

    name = "base"

    def decide(self, state: ThrottleState) -> ThrottleDecision:  # pragma: no cover
        raise NotImplementedError


class DailyThrottle(ThrottlePolicy):
    """同一游戏日只允许一次。"""

    name = "daily"

    def decide(self, state: ThrottleState) -> ThrottleDecision:
        # 日序倒退同样拒答（fail-closed）：current <= last 视为同一天或倒退
        if state.last_talk_day is not None and state.current_game_day <= state.last_talk_day:
            return ThrottleDecision(
                allowed=False,
                reply=DAILY_REPLY,
                reason="daily:same_or_regressed_day",
                updates=(),
            )
        return ThrottleDecision(
            allowed=True,
            reason="daily:cross_day",
            updates=(Action(type="update_last_talk_day",
                            params={"day": state.current_game_day}),),
        )


class CooldownThrottle(ThrottlePolicy):
    """距上次对话满 N 毫秒放行。

    冷却窗口由策略自身持有（`cooldown_ms`），宿主构造时指定。
    """

    name = "cooldown"

    def __init__(self, cooldown_ms: int = DEFAULT_COOLDOWN_MS):
        self.cooldown_ms = cooldown_ms

    def decide(self, state: ThrottleState) -> ThrottleDecision:
        last_ts = state.last_talk_ts_ms
        if last_ts is None:
            # 从未对话过 → 直接放行，但仍需记录时间戳
            return ThrottleDecision(
                allowed=True,
                reason="cooldown:first_talk",
                updates=(Action(type="update_last_talk_ts",
                                params={"ts": state.now_ms}),),
            )

        elapsed = state.now_ms - last_ts
        if elapsed < 0:
            # 时间戳在未来 → 时钟回拨，fail-closed
            return ThrottleDecision(allowed=False, reply=COOLDOWN_REPLY,
                                    reason="cooldown:clock_skew", updates=())
        if elapsed < self.cooldown_ms:
            return ThrottleDecision(allowed=False, reply=COOLDOWN_REPLY,
                                    reason="cooldown:within_window", updates=())
        return ThrottleDecision(
            allowed=True,
            reason="cooldown:window_elapsed",
            updates=(Action(type="update_last_talk_ts",
                            params={"ts": state.now_ms}),),
        )


class DailyAdvanceThrottle(ThrottlePolicy):
    """同一游戏日只允许一次，且对话本身推进游戏日。

    宿主收到 `advance_game_day` 后自行把游戏日 +1 并落库；
    引擎不保存任何状态。
    """

    name = "daily_advance"

    def decide(self, state: ThrottleState) -> ThrottleDecision:
        if state.last_talk_day is not None and state.current_game_day <= state.last_talk_day:
            return ThrottleDecision(
                allowed=False,
                reply=DAILY_REPLY,
                reason="daily_advance:same_or_regressed_day",
                updates=(),
            )
        return ThrottleDecision(
            allowed=True,
            reason="daily_advance:cross_day",
            updates=(
                Action(type="update_last_talk_day",
                       params={"day": state.current_game_day}),
                Action(type="advance_game_day",
                       params={"day": state.current_game_day + 1}),
            ),
        )


class NoLimitThrottle(ThrottlePolicy):
    """不限次。

    供"节流完全由宿主自理"的场景使用——引擎不预设立场，
    宿主若已在自己那层做了配额，就不需要引擎再拦一次。
    """

    name = "no_limit"

    def decide(self, state: ThrottleState) -> ThrottleDecision:
        return ThrottleDecision(allowed=True, reason="no_limit:always_allow",
                                updates=())


# ── 工厂与注册表 ──────────────────────────────────────────────────────────


def daily() -> DailyThrottle:
    return DailyThrottle()


def cooldown(minutes: float = 2.0) -> CooldownThrottle:
    return CooldownThrottle(cooldown_ms=int(minutes * 60_000))


def daily_advance() -> DailyAdvanceThrottle:
    return DailyAdvanceThrottle()


def no_limit() -> NoLimitThrottle:
    return NoLimitThrottle()


_REGISTRY: dict[str, type[ThrottlePolicy]] = {
    "daily": DailyThrottle,
    "cooldown": CooldownThrottle,
    "daily_advance": DailyAdvanceThrottle,
    "no_limit": NoLimitThrottle,
}


def get_throttle(name: str) -> ThrottlePolicy:
    """按名字取策略实例。未知名字抛 KeyError（不静默回退）。"""
    return _REGISTRY[name]()

"""宿主接入参考实现（A2）—— 游戏方照此接入即可，无需阅读引擎源码。

这是**接入样例**，不是引擎的一部分。引擎在 `poc/` 下，本文件只做三件事：
1. 持有游戏状态（存档 / 背包 / 好感度 / 游戏日）；
2. 把宿主状态映射成引擎看得懂的输入；
3. 执行引擎返回的 `Action` 指令并落库。

**职责边界（与引擎的分工）**：

| 宿主负责 | 引擎负责 |
|---|---|
| 存档、背包、好感度、游戏日的持久化 | 判断"这一轮能不能答" |
| 决定用哪种节流策略（daily / cooldown / daily_advance / no_limit） | 判断"能断言什么事实" |
| 提供游戏面板（血量 / 等级 / 存活） | 输出 `Action` 指令，不写任何状态 |
| 执行 `Action` 并落库 | 短路顺序：节流 → 事件窗 → 事实闸 → 指令 |

**引擎永远不写宿主的状态**。所有状态变化都来自宿主执行 `Action`。

接入步骤见 `docs/接入指南.md`。

本模块只用标准库，不 import 主仓，不使用数据库。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from poc.action import Action
from poc.adapters import AdapterError, ButtonMap, StateFieldMap
from poc.entry import process
from poc.throttle import NoLimitThrottle, ThrottleState

__all__ = [
    "Action",
    "AdapterError",
    "ButtonMap",
    "GameState",
    "HostGame",
    "PanelContext",
    "SaveCorruptError",
    "SaveStore",
    "StateFieldMap",
    "build_ctx",
    "execute_action",
]

DEFAULT_STALE_MS = 5_000

# 显式"未传"标记：区分"调用方没给 state_version"与"给了 None"
_UNSET = object()


# ── 宿主状态 ──────────────────────────────────────────────────────────────


@dataclass
class GameState:
    """一个存档的全部宿主状态。

    字段刻意与引擎解耦：引擎不认识这个类，只通过 `build_ctx()` 接收一个面板快照。
    """

    save_id: str = "default"
    game_day: int = 1
    last_talk_day: int | None = None
    last_talk_ts_ms: int | None = None
    affinity: int = 0
    inventory: dict[str, int] = field(default_factory=dict)
    state_version: int = 0
    panel_ts_ms: int | None = None
    alive: bool = True
    hp: int = 0
    max_hp: int = 0
    level: int = 0
    turn: int = 0
    last_reply: str = ""
    last_state_version: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GameState":
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in data.items() if k in known}
        return cls(**kwargs)


# ── 面板映射 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PanelContext:
    """宿主面板快照，交给引擎做事实核对。

    - `present=False` → 引擎对状态断言型意图一律 fail-closed（`need_state`）；
    - `stale_reason` 非空 → 同样视为不可信。
    """

    present: bool
    stale_reason: str = ""
    fields: dict[str, Any] = field(default_factory=dict)


def build_ctx(state: GameState, *, now_ms: int, stale_ms: int = DEFAULT_STALE_MS) -> PanelContext:
    """把宿主游戏状态映射成引擎的面板快照。

    三态映射：
    - 从未提供面板（`panel_ts_ms is None`）→ `present=False, stale_reason="no-state"`；
    - 面板过期（距今 > `stale_ms`）→ `present=False, stale_reason="stale"`；
    - 面板新鲜 → `present=True`，携带宿主字段。

    宿主必须如实提供时间戳：伪造新鲜度会让引擎对过期事实放行。
    """
    if state.panel_ts_ms is None:
        return PanelContext(present=False, stale_reason="no-state")
    if now_ms - state.panel_ts_ms > stale_ms:
        return PanelContext(present=False, stale_reason="stale")
    return PanelContext(
        present=True,
        stale_reason="",
        fields={
            "alive": state.alive,
            "hp": state.hp,
            "max_hp": state.max_hp,
            "level": state.level,
            "inventory": dict(state.inventory),
        },
    )


# ── Action 执行 ───────────────────────────────────────────────────────────


def execute_action(state: GameState, action: Action, *, item: str | None = None) -> dict[str, Any]:
    """执行一条 `Action` 指令并落库。

    引擎只发指令，**落库是宿主的事**。本函数是宿主侧的唯一写入口。

    未知指令类型抛 `ValueError`——静默忽略会让状态错乱且无人察觉。
    """
    kind = action.type
    params = action.params or {}

    if kind == "none":
        return {"none": {}}

    if kind == "change_affinity":
        delta = int(params.get("delta", 0))
        # 好感度下限 0：宿主是唯一持有者，底线必须在这里守
        state.affinity = max(0, state.affinity + delta)
        return {"change_affinity": {"delta": delta,
                                    "intent": params.get("intent"),
                                    "affinity": state.affinity}}

    if kind == "give_item":
        granted = bool(params.get("granted", False))
        delta = int(params.get("delta", 0))
        # 赠物指令同时携带好感度 delta（达到阈值 +1，未达到 -1）
        state.affinity = max(0, state.affinity + delta)
        if granted and item:
            state.inventory[item] = state.inventory.get(item, 0) + 1
        return {"give_item": {"granted": granted,
                              "delta": delta,
                              "item": item if granted else None,
                              "affinity": state.affinity,
                              "inventory": dict(state.inventory)}}

    if kind == "update_last_talk_day":
        day = int(params["day"])
        state.last_talk_day = day
        return {"update_last_talk_day": {"day": day}}

    if kind == "update_last_talk_ts":
        ts = int(params["ts"])
        state.last_talk_ts_ms = ts
        return {"update_last_talk_ts": {"ts": ts}}

    if kind == "advance_game_day":
        day = int(params["day"])
        state.game_day = day
        return {"advance_game_day": {"day": day}}

    raise ValueError(f"未知 Action 类型：{kind!r}")


# ── 存档 ──────────────────────────────────────────────────────────────────


class SaveCorruptError(RuntimeError):
    """存档损坏。必须由人显式修复，程序不得静默重置。"""


class SaveStore:
    """JSON 存档：原子写 + 读取失败即报错。

    - 写：先写临时文件再 `os.replace`，避免半截文件；
    - 读：文件不存在返回默认存档；文件存在但损坏 → `SaveCorruptError`。
    """

    def __init__(self, path: str | os.PathLike[str], save_id: str = "default"):
        self.path = Path(path)
        self.save_id = save_id

    def save(self, state: GameState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state.to_dict(), ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            # 失败不留残骸
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def load(self) -> GameState:
        if not self.path.exists():
            return GameState(save_id=self.save_id)
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise SaveCorruptError(
                f"存档损坏，拒绝静默重置（会丢玩家进度）：{self.path} — {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise SaveCorruptError(f"存档格式非法（期望 JSON 对象）：{self.path}")
        return GameState.from_dict(data)


# ── 宿主对话外壳 ──────────────────────────────────────────────────────────


class HostGame:
    """宿主侧的一次对话流程：调引擎 → 执行指令 → 落库。

    典型用法::

        game = HostGame(state, store=SaveStore("save.json"), throttle=daily())
        result = game.talk("你好", intent="greet")
        print(result["reply"])   # 给玩家看
        # 状态已由 execute_action 落库，宿主只需持久化

    节流策略缺省为 `no_limit`：节流属于宿主玩法，宿主若已在自己那层做了配额，
    就不需要引擎再拦一次。
    """

    def __init__(
        self,
        state: GameState,
        *,
        generator: Callable[..., str] | None = None,
        throttle: Any = None,
        store: SaveStore | None = None,
        now_ms: int | None = None,
        clock: Callable[[], int] | None = None,
        stale_ms: int = DEFAULT_STALE_MS,
        event_window_ms: int | None = None,
        buttons: ButtonMap | None = None,
        state_fields: StateFieldMap | None = None,
    ):
        self.state = state
        self.generator = generator
        self.throttle = throttle if throttle is not None else NoLimitThrottle()
        self.store = store
        self.now_ms = now_ms
        # 时钟来源：cooldown 等按时间判定的策略依赖宿主自己的时间。
        # 传入 callable 可精确控制（如测试、离线模拟、回合制推进）。
        self.clock = clock
        self.stale_ms = stale_ms
        self.event_window_ms = event_window_ms
        # 声明式映射（可选）：宿主填表即可，引擎不猜意图。
        self.buttons = buttons
        self.state_fields = state_fields

    # -- 内部 ---------------------------------------------------------------

    def _now(self) -> int:
        if self.clock is not None:
            return int(self.clock())
        if self.now_ms is not None:
            return self.now_ms
        import time
        return int(time.time() * 1000)

    def _persist(self) -> None:
        if self.store is not None:
            self.store.save(self.state)

    def _ctx_for(self, now: int, state_payload: Any) -> PanelContext:
        """面板来源：调用方逐轮推送 > 映射表从宿主状态构造 > 存档里的面板。

        **新鲜度判定只有一套**：无论走哪条路径，都先由 `build_ctx` 判定
        面板是否可信（新鲜 / 过期 / 从未提供），再叠加映射字段。
        早期实现里映射表路径直接构造 `present=True`，绕过了过期检查——
        过期面板被当作可信面板放行，这是防幻觉底线的漏判，已由
        `tests/test_host_reference.py` 的回归用例锁定。
        """
        if state_payload is not _UNSET:
            if state_payload is None:
                # 显式声明"本轮没有面板"
                return PanelContext(present=False, stale_reason="no-state")
            return PanelContext(present=True, stale_reason="", fields=dict(state_payload))

        # 统一走新鲜度判定：不可信面板一律不叠加任何字段
        base = build_ctx(self.state, now_ms=now, stale_ms=self.stale_ms)
        if not base.present:
            return base
        if self.state_fields is None:
            return base
        # 面板可信：用映射表把宿主字段名翻译成引擎字段名
        fields = self.state_fields.build(self.state.to_dict())
        merged = dict(base.fields)
        merged.update(fields)
        return PanelContext(present=True, stale_reason="", fields=merged)

    def talk_button(
        self,
        button_id: str,
        text: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """按按钮 ID 走一轮对话。

        按钮 → 意图的映射来自声明式映射表（`poc/adapters.py`），
        **引擎不猜意图**。未知按钮抛 `AdapterError`，不静默回退。
        """
        if self.buttons is None:
            raise AdapterError(
                "未配置按钮映射表；请传入 buttons=ButtonMap(...) "
                "或用 load_adapters() 从 JSON 装载"
            )
        binding = self.buttons.resolve(button_id)
        kwargs.setdefault("intent", binding.intent)
        if binding.item:
            kwargs.setdefault("item", binding.item)
        return self.talk(text, **kwargs)

    # -- 对外 ---------------------------------------------------------------

    def talk(
        self,
        text: str,
        *,
        intent: str = "greet",
        state_payload: Any = _UNSET,
        state_version: Any = _UNSET,
        item: str | None = None,
        events: Any = (),
        event_policy_fn: Callable[[list[dict]], Any] | None = None,
        forbidden_words: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """跑一轮对话，返回 `{"reply": str, "action": Action, ...}`。

        幂等：显式传入与上一轮相同的 `state_version` → 直接复用缓存回复，
        **不推进回合、不加好感、不落库**。不传 `state_version` 则每次都是新请求。

        `event_policy_fn`：宿主自己的事件策略回调，收到**窗口内**的事件
        （过期事件已被引擎过滤掉，不会传进来）。
        `forbidden_words`：宿主提供的禁用词表，命中即降级（默认空 = 不校验）。
        """
        # 幂等短路：同一 state_version 重复请求 → 复用上一轮应答
        if (state_version is not _UNSET
                and state_version is not None
                and self.state.last_state_version is not None
                and state_version == self.state.last_state_version
                and self.state.last_reply):
            return {"reply": self.state.last_reply,
                    "action": Action(type="none", params={}),
                    "idempotent": True,
                    "throttled": False,
                    "executed": {}}

        now = self._now()
        ctx = self._ctx_for(now, state_payload)

        out = process(
            text=text,
            intent=intent,
            ctx=ctx,
            current_game_day=self.state.game_day,
            last_talk_day=self.state.last_talk_day,
            last_talk_ts_ms=self.state.last_talk_ts_ms,
            affinity=self.state.affinity,
            events=events,
            generator=self.generator,
            event_policy_fn=event_policy_fn,
            event_window_ms=self.event_window_ms,
            forbidden_words=forbidden_words,
            now_ms=now,
            throttle=self.throttle,
        )

        # 被节流短路 → 这一切根本没开始：不落库、不推进回合、不入幂等缓存
        if out.get("throttled"):
            return {"reply": out["reply"],
                    "action": out["action"],
                    "idempotent": False,
                    "throttled": True,
                    "executed": {}}

        # 引擎只发指令，宿主执行并落库
        executed: dict[str, Any] = {}
        for act in out["host_updates"]:
            executed.update(execute_action(self.state, act, item=item))
        if out["action"].type != "none":
            executed.update(execute_action(self.state, out["action"], item=item))

        self.state.turn += 1
        self.state.last_reply = out["reply"]
        if state_version is not _UNSET and state_version is not None:
            self.state.last_state_version = state_version
        self._persist()

        return {"reply": out["reply"],
                "action": out["action"],
                "idempotent": False,
                "throttled": False,
                "executed": executed}

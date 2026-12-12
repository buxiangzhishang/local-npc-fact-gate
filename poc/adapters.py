"""声明式映射表（A3）—— 按钮 → 意图、宿主状态 → 引擎 ctx。

**为什么是数据而不是代码**：接入方要新增一个按钮、换一件赠品、改一个字段名，
不应该改引擎任何一行。本模块把这两类映射做成**可声明、可装载、可导出**的数据，
游戏方编辑 JSON 即可。

两条纪律（与引擎既有底线一致）：
1. **不猜**：按钮 ID 查不到 → 抛 `AdapterError`，不静默回退到"默认意图"
   （回退 = 玩家点了别的按钮却拿到错回应，且无迹可查）；
2. **不编**：意图名不在 `KNOWN_INTENTS` 内 → 构建期报错，不放行未知意图。

本模块纯标准库，不 import 主仓，不读写数据库（只读 JSON 配置文件）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

__all__ = [
    "AdapterError",
    "ButtonMap",
    "IntentBinding",
    "KNOWN_INTENTS",
    "StateFieldMap",
    "load_adapters",
]


class AdapterError(RuntimeError):
    """映射表配置错误（缺文件 / 非法 JSON / 未知意图 / 未知按钮）。"""


# ── 意图注册表 ────────────────────────────────────────────────────────────

#: 引擎认识的意图。状态断言型意图来自 `poc.entry.STATE_ASSERTION_INTENTS`
#: （此处复制一份以保持本模块零耦合；`tests/test_adapters.py` 锁定两者一致）。
_STATE_ASSERTION_INTENTS = frozenset({
    "player_revive", "player_death", "kill_enemy", "stat_change",
    "player_die", "boss_kill", "item_acquire",
})

#: 引擎支持的意图全集。
KNOWN_INTENTS: frozenset[str] = frozenset({
    # 状态断言型 —— 无可信面板一律 fail-closed
    *_STATE_ASSERTION_INTENTS,
    # 带副作用
    "insult", "praise", "give_item",
    # 纯应答
    "greet", "ask_status", "ask_help",
})

#: 需要可信面板才能应答的意图（状态断言型）。
STATE_ASSERTION_INTENTS: frozenset[str] = _STATE_ASSERTION_INTENTS


# ── 按钮 → 意图 ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class IntentBinding:
    """一条按钮绑定。

    - `intent`：引擎意图名，必须在 `KNOWN_INTENTS` 内；
    - `item`：`give_item` 用的物品名（宿主自己的物品 id）；
    - `requires_state`：该意图是否断言世界状态（需要可信面板）。
    """

    intent: str
    item: str | None = None
    requires_state: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"intent": self.intent}
        if self.item is not None:
            d["item"] = self.item
        if self.requires_state:
            d["requires_state"] = True
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IntentBinding":
        if not isinstance(data, Mapping):
            raise AdapterError(f"按钮绑定必须是对象，实际：{type(data).__name__}")
        intent = data.get("intent")
        if not isinstance(intent, str) or not intent:
            raise AdapterError(f"按钮绑定缺少 intent 字段：{dict(data)!r}")
        if intent not in KNOWN_INTENTS:
            raise AdapterError(
                f"未知意图 {intent!r}；引擎已知意图：{sorted(KNOWN_INTENTS)}"
            )
        item = data.get("item")
        if item is not None and not isinstance(item, str):
            raise AdapterError(f"item 必须是字符串，实际：{type(item).__name__}")
        requires = bool(data.get("requires_state", False))
        return cls(intent=intent, item=item, requires_state=requires)


@dataclass(frozen=True)
class ButtonMap:
    """按钮 / 交互 ID → 意图绑定表。"""

    bindings: Mapping[str, IntentBinding]

    def __post_init__(self) -> None:
        # 构建期校验：未知意图立即报错，不等到运行时才发现
        for key, binding in self.bindings.items():
            if binding.intent not in KNOWN_INTENTS:
                raise AdapterError(
                    f"按钮 {key!r} 绑定了未知意图 {binding.intent!r}；"
                    f"引擎已知意图：{sorted(KNOWN_INTENTS)}"
                )

    def resolve(self, button_id: str) -> IntentBinding:
        """查按钮绑定。未知按钮抛 `AdapterError`——不静默回退。"""
        try:
            return self.bindings[button_id]
        except KeyError:
            available = ", ".join(sorted(self.bindings)) or "（空表）"
            raise AdapterError(
                f"未知按钮 {button_id!r}；可用按钮：{available}"
            ) from None

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return {k: v.to_dict() for k, v in self.bindings.items()}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ButtonMap":
        if not isinstance(data, Mapping):
            raise AdapterError(
                f"buttons 必须是对象，实际：{type(data).__name__}")
        bindings = {
            str(k): IntentBinding.from_dict(v)
            for k, v in data.items()
        }
        return cls(bindings=bindings)


# ── 宿主状态 → 引擎 ctx ───────────────────────────────────────────────────


@dataclass(frozen=True)
class StateFieldMap:
    """宿主游戏状态字段 → 引擎 ctx 字段映射。

    键是宿主自己的字段名，值是引擎 ctx 里的字段名。
    宿主没提供的字段直接不进 ctx——**缺失 ≠ false**。
    """

    fields: Mapping[str, str]

    def __post_init__(self) -> None:
        for host_key, ctx_key in self.fields.items():
            if not isinstance(ctx_key, str) or not ctx_key:
                raise AdapterError(
                    f"状态字段 {host_key!r} 的目标字段名非法：{ctx_key!r}")

    def build(self, host_state: Mapping[str, Any]) -> dict[str, Any]:
        """按映射构造 ctx 字段。宿主未提供的字段不出现；容器字段做浅拷贝。"""
        ctx: dict[str, Any] = {}
        for host_key, ctx_key in self.fields.items():
            if host_key not in host_state:
                continue
            value = host_state[host_key]
            # 容器做拷贝：引擎拿到的是快照，宿主后续修改不会污染它
            if isinstance(value, (dict, list)):
                value = dict(value) if isinstance(value, dict) else list(value)
            ctx[ctx_key] = value
        return ctx

    def to_dict(self) -> dict[str, str]:
        return dict(self.fields)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StateFieldMap":
        if not isinstance(data, Mapping):
            raise AdapterError(
                f"state_fields 必须是对象，实际：{type(data).__name__}")
        return cls(fields={str(k): str(v) for k, v in data.items()})


# ── 装载 ──────────────────────────────────────────────────────────────────


def load_adapters(
    path: str | Path,
) -> tuple[ButtonMap, StateFieldMap]:
    """从 JSON 文件装载整套映射。

    文件格式::

        {
          "buttons": {
            "btn_talk":   {"intent": "greet"},
            "btn_gift":   {"intent": "give_item", "item": "lamp"},
            "btn_revive": {"intent": "player_revive", "requires_state": true}
          },
          "state_fields": {
            "alive": "alive", "hp": "hp", "bag": "inventory"
          }
        }
    """
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise AdapterError(f"映射表读取失败：{p} — {exc}") from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise AdapterError(f"映射表不是合法 JSON：{p} — {exc}") from exc
    if not isinstance(payload, Mapping):
        raise AdapterError(f"映射表顶层必须是对象：{p}")
    buttons = ButtonMap.from_dict(payload.get("buttons", {}) or {})
    fields = StateFieldMap.from_dict(payload.get("state_fields", {}) or {})
    return buttons, fields

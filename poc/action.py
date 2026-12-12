"""节流策略（Action 单一来源）。

`Action` 是引擎与宿主之间的唯一指令载体：只含 `type` 与 `params` 两个字段，
不携带自然语言、状态快照或引擎内部对象。

本模块是 Action 的**唯一定义处**。`poc.entry` 与 `poc.throttle` 都从这里导入，
避免出现两个语义相同但互不相识的 Action 类。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Action:
    """指令对象：只含 type / params 两个字段。"""

    type: str
    params: dict[str, Any]

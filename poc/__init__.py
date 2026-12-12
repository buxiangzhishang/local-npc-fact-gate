"""PoC · 输出端契约校验演示（隔离沙盒）。

与任何外部项目无代码/数据依赖：
本包只用 Python 标准库，不 import 主仓模块，不读写主仓数据库。

演示四件事：
1. 裁决侧从「能不能答」升级为「能答什么」——输出 allowed / assertable / forbidden；
2. 生成侧产出后，用同一份契约**回校验**，越界即拦截并降级；
3. 统一入口 `process()`：返回 reply + Action，引擎只判断并发出指令；
4. 节流策略由宿主注入（daily / cooldown / daily_advance）。
"""

from .action import Action
from .contract import (
    Assertion,
    Contract,
    Refusal,
    TurnResult,
    Verdict,
    check_output,
    claims_in,
    decide,
    rule,
)
from .entry import process
from .runtime import Generator, TurnEngine, build_prompt
from .state_machine import GENERIC_NAME, Node, Scene, StoryMachine, make_scenes
from .throttle import (
    COOLDOWN_REPLY,
    DAILY_REPLY,
    CooldownThrottle,
    DailyAdvanceThrottle,
    DailyThrottle,
    ThrottleDecision,
    ThrottlePolicy,
    ThrottleState,
    cooldown,
    daily,
    daily_advance,
    get_throttle,
)

__all__ = [
    "Assertion", "Contract", "Refusal", "TurnResult", "Verdict",
    "check_output", "claims_in", "decide", "rule",
    "Action", "process",
    "Generator", "TurnEngine", "build_prompt",
    "Node", "Scene", "StoryMachine", "make_scenes", "GENERIC_NAME",
    "COOLDOWN_REPLY", "DAILY_REPLY", "CooldownThrottle", "DailyAdvanceThrottle",
    "DailyThrottle", "ThrottleDecision", "ThrottlePolicy", "ThrottleState",
    "cooldown", "daily", "daily_advance", "get_throttle",
]

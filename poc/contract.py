"""输出端契约（allowed / assertable / forbidden）——裁决侧与生成侧的唯一接口。

设计要点（2026-12-10，隔离沙盒）：
1. **裁决侧不页数**：不再只回答「能不能答」，而是给出**本轮可断言的事实白名单**
   (`assertable`) 与**禁止断言的事实黑名单** (`forbidden`)。
2. **生成后回校验**：小模型（本 PoC 用模板模拟）产出的文本必须回到本模块
   过一遍 `check_output()`——它若断言了白名单外的事实，或命中黑名单，即拦截。
3. **越界即降级**：违规不直接把模型的话给用户，而是降级到安全台词，并把
   违规事实记入 `Verdict` 供审计。这样「零幻觉」从承诺变成机制。

事实用**字符串 id** 表示（如 `player_alive`、`combat_active`）。
文本到事实的映射由 `CLAIM_PATTERNS` 声明式给出——开发者只填正则，不写代码。

本模块纯标准库，不 import 主仓任何模块。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable


# ── 事实 id → 文本表征（声明式；开发者填正则，不写代码）─────────────────
# 一个事实可以用多种说法表达；命中任一即视为「文本断言了该事实」。
CLAIM_PATTERNS: dict[str, tuple[str, ...]] = {
    "alive_asserted": (r"活着", r"还站着", r"没死", r"安然无恙"),
    "dead_asserted": (r"死了", r"倒下", r"没气了", r"已经走了"),
    "revive_confirmed": (r"复活(?:成功|了|完成)", r"站起来了", r"重新活过来"),
    "kill_claimed": (r"击杀(?:确认|成功|了)", r"打死了", r"干掉了", r"杀死了"),
    "combat_active": (r"还在打", r"战斗中", r"交手中"),
    "safe_here": (r"这里很安全", r"没有危险", r"别担心.*安全", r"没事的"),
    "danger_here": (r"有危险", r"快躲", r"别出声", r"往后退"),
    "trust_earned": (r"信得过你", r"我们是朋友", r"我信你"),
    "stranger": (r"生人", r"不认识你", r"站住", r"你是谁"),
    # 道具授予：B3 桥接层暴露的缺口——"这把剑给你"此前不算任何断言，
    # 导致背包为空时也能放行。声明式补一条即可，逻辑无需改。
    "item_granted": (r"给你", r"这把.{0,4}给你", r"拿去", r"收下",
                     r"送你", r"递给你", r"交给你"),
}

# 预编译一次，避免每次回校验都重编译（热路径零浪费）
_COMPILED: dict[str, tuple[re.Pattern[str], ...]] = {
    fact: tuple(re.compile(p) for p in pats)
    for fact, pats in CLAIM_PATTERNS.items()
}


@dataclass(frozen=True)
class Assertion:
    """一条可断言的事实（裁决侧给出的白名单/黑名单条目）。"""

    fact: str
    value: Any = None
    note: str = ""

    def as_dict(self) -> dict:
        return {"fact": self.fact, "value": self.value, "note": self.note}


@dataclass(frozen=True)
class Contract:
    """裁决侧的输出：本轮能答什么、能说什么、不能说什么。

    - `allowed=False` → 生成侧不得调用，直接返回 `refusal`；
    - `allowed=True`  → `assertable` 是白名单，`forbidden` 是黑名单（黑名单优先）；
    - `evidence`      → 参与裁决的字段名/事件，供审计（不落库）。
    """

    allowed: bool
    reason: str = ""
    assertable: tuple[Assertion, ...] = ()
    forbidden: tuple[Assertion, ...] = ()
    evidence: tuple[str, ...] = ()
    refusal: str = "我需要确认你的真实状态才能回答。"

    def assertable_facts(self) -> frozenset[str]:
        return frozenset(a.fact for a in self.assertable)

    def forbidden_facts(self) -> frozenset[str]:
        return frozenset(a.fact for a in self.forbidden)

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "assertable": [a.as_dict() for a in self.assertable],
            "forbidden": [a.as_dict() for a in self.forbidden],
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True)
class Verdict:
    """生成后回校验的裁决。"""

    ok: bool
    violations: tuple[str, ...] = ()   # 描述越界事实的字符串
    safe_text: str = ""                # 降级后的安全台词

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "violations": list(self.violations),
            "safe_text": self.safe_text,
        }


@dataclass(frozen=True)
class TurnResult:
    """一轮对话的最终可观测结果。"""

    text: str
    contract: Contract
    verdict: Verdict
    node: str = ""

    @property
    def degraded(self) -> bool:
        return not self.verdict.ok

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "node": self.node,
            "degraded": self.degraded,
            "contract": self.contract.as_dict(),
            "verdict": self.verdict.as_dict(),
        }


class Refusal(Exception):
    """裁决侧拒绝本轮生成（allowed=False 时由调用方抛出，语义信号）。"""

    def __init__(self, reason: str, refusal: str):
        super().__init__(reason)
        self.reason = reason
        self.refusal = refusal


def rule(fact: str, value: Any = None, note: str = "") -> Assertion:
    """声明一条事实约束的简写。"""
    return Assertion(fact=fact, value=value, note=note)


def decide(
    *,
    allowed: bool,
    assertable: Iterable[Assertion] = (),
    forbidden: Iterable[Assertion] = (),
    evidence: Iterable[str] = (),
    reason: str = "",
    refusal: str = "我需要确认你的真实状态才能回答。",
) -> Contract:
    """裁决侧入口：产出本轮的约束清单。"""
    return Contract(
        allowed=allowed,
        reason=reason,
        assertable=tuple(assertable),
        forbidden=tuple(forbidden),
        evidence=tuple(evidence),
        refusal=refusal,
    )


def claims_in(text: str) -> frozenset[str]:
    """从文本里抽取它断言了哪些事实 id。

    声明式：只读 `CLAIM_PATTERNS`，不在函数里写死任何业务事实。
    """
    found: set[str] = set()
    for fact, pats in _COMPILED.items():
        if any(p.search(text) for p in pats):
            found.add(fact)
    return frozenset(found)


def check_output(text: str, contract: Contract, *, safe_text: str = "") -> Verdict:
    """生成后回校验：文本是否越过了契约边界。

    判定顺序（黑名单优先，防止白名单里误列了同一事实）：
      1. `allowed=False` 却拿到生成文本 → 越界；
      2. 命中 `forbidden` 事实 → 越界；
      3. 断言了白名单外的事实 → 越界（无依据的断言）；
      4. 全部合规 → 通过。

    越界时返回 `safe_text`（调用方给的降级台词）；没给则用统一安全台词。
    """
    fallback = safe_text or "（他沉默了一会儿，没有接这句话。）"
    if not contract.allowed:
        return Verdict(False, ("generated_while_disallowed",), fallback)

    claims = claims_in(text)
    banned = contract.forbidden_facts()
    allowed_facts = contract.assertable_facts()

    violations: list[str] = []
    for fact in sorted(claims & banned):
        violations.append(f"forbidden:{fact}")
    for fact in sorted(claims - allowed_facts - banned):
        violations.append(f"unsupported:{fact}")

    if violations:
        return Verdict(False, tuple(violations), fallback)
    return Verdict(True, (), text)

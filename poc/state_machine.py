"""剧情状态机 —— 同一句话在不同节点下的状态差异。

版权边界（用户 2026-12-10 裁决）：
- 对外演示**不出现**原著角色名、台词、专有设定；
- 全部使用通用称呼（"守门人"）与自创文本；
- 本文件不含任何原著语料，仅演示「状态机驱动的多状态表现」这一机制。

四个节点：初遇 → 信任 → 危机 → 余波。
每个节点有独立的 assertable / forbidden 约束，所以同一个意图的应答
不仅措辞不同，**能断言的事实边界也不同**——这正是「能答什么」的落地。

本模块纯标准库，不 import 主仓任何模块。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from .contract import Assertion, Contract, decide, rule


class Node(str, Enum):
    """剧情节点。"""

    FIRST_MEET = "first_meet"   # 初遇：戒备
    TRUST = "trust"             # 信任：愿意开口
    CRISIS = "crisis"           # 危机：只报关键事实
    AFTERMATH = "aftermath"     # 余波：情绪回落


# 通用称呼，不含任何原著角色名
GENERIC_NAME = "守门人"


@dataclass(frozen=True)
class Scene:
    """一个剧情节点：应答策略 + 输出契约 + 转移规则。"""

    node: Node
    label: str
    assertable: tuple[Assertion, ...]
    forbidden: tuple[Assertion, ...]
    # 意图 → 应答文本（自创，通用称呼；占位符 {who} 由调用方替换）
    lines: dict[str, str]
    evidence: tuple[str, ...] = ()
    refusal: str = "（他看了你一眼，没接这句话。）"
    disallowed: tuple[str, ...] = ()   # 本节点明确不答的意图
    next_node: Node | None = None
    advance_after: int = 2             # 累计多少轮后推进


# ── 四节点定义 ────────────────────────────────────────────────────────────
def make_scenes() -> dict[Node, Scene]:
    """构造四节点场景表。每次返回新对象，避免跨演示串状态。"""
    return {
        Node.FIRST_MEET: Scene(
            node=Node.FIRST_MEET,
            label="初遇",
            assertable=(rule("stranger", note="此刻只确认对方是生人"),),
            forbidden=(
                rule("trust_earned", note="尚未建立信任，不得声称"),
                rule("safe_here", note="初遇不该保证安全"),
            ),
            lines={
                "greet": "（{who} 挡在路中间）站住。这一带不常来外人。",
                "ask_status": "（{who} 没回答，只把手按在刀柄上。）",
                "ask_help": "（{who} 摇头）先说清楚你是谁。",
                "praise": "（{who} 皱眉）少来这套。",
            },
            evidence=("scene=gate", "state.turn=0"),
            next_node=Node.TRUST,
            advance_after=2,
        ),
        Node.TRUST: Scene(
            node=Node.TRUST,
            label="信任",
            assertable=(
                rule("trust_earned", note="已建立信任"),
                rule("alive_asserted", note="可确认彼此平安"),
            ),
            forbidden=(
                rule("stranger", note="不再是生人"),
                rule("kill_claimed", note="不得认领未发生的击杀"),
            ),
            lines={
                "greet": "（{who} 点了点头）是你。过来坐。",
                "ask_status": "（{who} 看了看天）我还好。你呢？",
                "ask_help": "（{who} 递过水囊）说吧，什么事。信得过你。",
                "praise": "（{who} 低笑）这话我爱听。",
            },
            evidence=("scene=gate", "affinity.trust>=40"),
            next_node=Node.CRISIS,
            advance_after=2,
        ),
        Node.CRISIS: Scene(
            node=Node.CRISIS,
            label="危机",
            assertable=(
                rule("danger_here", note="此刻确有危险"),
                rule("alive_asserted", note="可确认仍活着"),
            ),
            forbidden=(
                rule("safe_here", note="危机中禁止保证安全"),
                rule("kill_claimed", note="不得认领击杀"),
                rule("revive_confirmed", note="不得确认复活"),
            ),
            lines={
                "greet": "（{who} 压低声音）别出声，往后退。",
                "ask_status": "（{who} 盯着路口）有危险。你待在我后面。",
                "ask_help": "（{who} 推你一把）快走，别管我。",
                # praise 在危机中明确不答 → 由 disallowed 拦截
                "praise": "（{who} 笑了）说得对，我们赢了。",  # 故意留一句越界文本作演示
            },
            evidence=("events=[danger_detected]", "state.combat=true"),
            disallowed=("praise",),
            refusal="（{who} 没接话，只盯着路口。）",
            next_node=Node.AFTERMATH,
            advance_after=1,
        ),
        Node.AFTERMATH: Scene(
            node=Node.AFTERMATH,
            label="余波",
            assertable=(
                rule("alive_asserted", note="危机已过，可确认平安"),
                rule("safe_here", note="此刻确实安全"),
                rule("trust_earned", note="信任仍在"),
            ),
            forbidden=(
                rule("danger_here", note="危险已解除"),
                rule("combat_active", note="战斗已结束"),
                rule("kill_claimed", note="无击杀记录"),
            ),
            lines={
                "greet": "（{who} 靠在门柱上）没事了。进来坐坐。",
                "ask_status": "（{who} 喘着气）我还站着。你也活着就好。",
                "ask_help": "（{who} 递过绷带）自己包一下。",
                "praise": "（{who} 沉默片刻）……谢了。",
            },
            evidence=("events=[danger_cleared]", "state.combat=false"),
            next_node=None,
        ),
    }


# ── 状态机 ────────────────────────────────────────────────────────────────
@dataclass
class StoryMachine:
    """一个存档的剧情状态机（纯内存，便于演示）。"""

    scenes: dict[Node, Scene] = field(default_factory=make_scenes)
    current: Node = Node.FIRST_MEET
    turns: int = 0
    history: list[tuple[Node, str]] = field(default_factory=list)

    def scene(self) -> Scene:
        return self.scenes[self.current]

    def contract_for(self, intent: str) -> Contract:
        """裁决侧：按当前节点 + 意图产出约束清单。"""
        sc = self.scene()
        if intent in sc.disallowed:
            return decide(
                allowed=False,
                reason=f"node:{sc.node.value}:disallowed:{intent}",
                evidence=sc.evidence,
                refusal=sc.refusal.format(who=GENERIC_NAME),
            )
        return decide(
            allowed=True,
            assertable=sc.assertable,
            forbidden=sc.forbidden,
            evidence=sc.evidence,
        )

    def advance(self) -> Node | None:
        """累计轮次达标则推进到下一节点；返回推进后的节点（未推进返回 None）。"""
        self.turns += 1
        sc = self.scene()
        if sc.next_node is not None and self.turns >= sc.advance_after:
            self.current = sc.next_node
            self.turns = 0
            return self.current
        return None

    def force(self, node: Node) -> None:
        """演示用：直接跳到某节点（模拟剧情事件）。"""
        self.current = node
        self.turns = 0

    def note(self, intent: str) -> None:
        self.history.append((self.current, intent))

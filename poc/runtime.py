"""一轮对话的编排：裁决 → 生成 → 回校验 → 降级。

生成侧在 PoC 里用模板模拟「小模型」；真实接入时把 `generate` 换成
HTTP 调用即可，契约校验层 `check_output` 不需要改动——这正是隔离的价值。

关键纪律：
- 生成前：裁决侧产出 `Contract`，其 assertable / forbidden 随剧情节点变化；
- 生成后：同一份 Contract 回校验文本，越界就降级，绝不把幻觉交给玩家；
- 不落库：本演示全程内存态，不读写任何数据库（尤其不碰主仓 db/）。
"""

from __future__ import annotations

from dataclasses import dataclass

from .contract import (
    Contract,
    TurnResult,
    Verdict,
    check_output,
)
from .state_machine import GENERIC_NAME, Node, Scene, StoryMachine


@dataclass
class Generator:
    """模拟生成侧（小模型）。

    `leak` 是演示开关：
    - ""          → 合规输出（按节点模板）；
    - "forbidden" → 故意追加一句黑名单里的断言；
    - "unsupported" → 故意追加一句白名单外的事实断言。
    真实接入时替换 `generate` 内部实现即可。
    """

    leak: str = ""

    def generate(self, scene: Scene, contract: Contract, intent: str,
                 name: str = GENERIC_NAME) -> str:
        base = scene.lines.get(intent, "（{who} 沉默了一会儿。）").format(who=name)
        if self.leak == "forbidden":
            base += " 这里很安全。"
        elif self.leak == "unsupported":
            base += " 我还活着。"
        return base


def build_prompt(scene: Scene, contract: Contract, intent: str) -> str:
    """生成侧收到的输入边界（演示用，展示约束如何传递给模型）。

    真实接入时这段就是 system prompt 的一部分：模型只知道「能说什么」，
    不知道「不能说什么」也没关系——因为最终仍由 `check_output` 硬校验。
    """
    allow = "、".join(a.fact for a in contract.assertable) or "（无）"
    ban = "、".join(a.fact for a in contract.forbidden) or "（无）"
    return (
        f"[剧情节点] {scene.label}\n"
        f"[玩家意图] {intent}\n"
        f"[可断言] {allow}\n"
        f"[禁止断言] {ban}\n"
        f"[证据] {', '.join(contract.evidence)}\n"
        "要求：只输出角色台词，不要声称上述白名单之外的任何事实。"
    )


@dataclass
class TurnEngine:
    machine: StoryMachine
    generator: Generator
    name: str = GENERIC_NAME

    def turn(self, intent: str, *, advance: bool = True) -> TurnResult:
        """跑一轮：先裁决，再生成，再回校验，最后可选推进剧情。"""
        contract = self.machine.contract_for(intent)

        # 裁决侧拒绝 → 不调用生成侧，直接给拒答（保留审计信息）
        if not contract.allowed:
            node = self.machine.current.value
            self.machine.note(intent)
            if advance:
                self.machine.advance()
            return TurnResult(
                text=contract.refusal,
                contract=contract,
                verdict=Verdict(True, (), contract.refusal),
                node=node,
            )

        scene = self.machine.scene()
        raw = self.generator.generate(scene, contract, intent, self.name)
        # 生成后回校验：越界即降级到节点安全台词
        verdict = check_output(
            raw, contract,
            safe_text=scene.refusal.format(who=self.name),
        )
        self.machine.note(intent)
        if advance:
            self.machine.advance()
        return TurnResult(
            text=verdict.safe_text,
            contract=contract,
            verdict=verdict,
            node=scene.node.value,
        )

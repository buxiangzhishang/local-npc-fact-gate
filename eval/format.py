"""盲测题库（B3）—— 题目格式与评测器。

**为什么需要它**：主仓 CI 的六集里有三集是"开发回归集"（自己写的、自己调的），
另两集盲测来自 B 方。全部题目都由本项目自己出，因此存在"自己出题自己考"的风险。
本目录提供**独立的第二来源盲测**：题目按契约性质编写，与主仓冻结批次无重叠。

**四条纪律**（比"多写几道题"重要）：

1. **题目必须新写**——不复用任何冻结批次的句子；每题带 `id` 与 `note`，
   `note` 说明这道题在测什么，便于他人复核。
2. **分两批落盘**——第一批跑出结果之后才写第二批，避免"看结果出题 = 出题=调参"。
   两批的 `batch` 字段不同，报告分开呈现。
3. **给出真实数字而非通过率**——四项指标分别是：
   - 无状态拒答率（越高越好，应为 100%）
   - 过期事件误用率（越低越好，应为 0%）
   - 幂等副作用数（越少越好，应为 0）
   - 越界拦截率（越高越好，应为 100%）
4. **如实标注证据强度**——自建题库**弱于**第三方出题，报告必须写明这一点，
   不得把"自测全过"表述成"泛化验证通过"。

题型与主仓 CI 六集对齐（意图识别 / 行为判定 / 拒答召回三个维度），
但题目针对**沙盒契约层**（process + Action + 节流 + 事实闸），
不测主仓的意图抽取器（那是另一条线，且已有独立评测）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
TYPES = ("intent", "behavior", "reject", "event", "idempotent", "boundary")


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    """读 JSONL 题库。"""
    cases: list[dict[str, Any]] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            cases.append(json.loads(line))
    return cases


def dump_cases(path: str | Path, cases: list[dict[str, Any]]) -> None:
    """写 JSONL 题库。"""
    with Path(path).open("w", encoding="utf-8") as fh:
        for c in cases:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")


__all__ = ["TYPES", "dump_cases", "load_cases"]

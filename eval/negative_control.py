"""负控检验：评测器是否真的在核对题目期望。

若评测器只检查"引擎拒答了就算过"，它与题目无关，负控检验能立刻暴露。
本脚本是盲测可信度的一部分——**评测器自己也必须被验证**。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval"))

from eval.run_blind import run_case  # noqa: E402


def check(label: str, case: dict, expect_ok: bool) -> bool:
    r = run_case(case)
    ok = r["ok"]
    passed = (ok == expect_ok)
    status = "PASS" if passed else "FAIL"
    print(f"  [{status}] {label}: 评测器 ok={ok}（期望 {expect_ok}）")
    print(f"         {r['detail'][:78]}")
    return passed


def main() -> int:
    results = []

    print("=== 负控检验 · reject 题型 ===")
    results.append(check(
        "题目期望拒答，引擎确实拒答",
        {"id": "NEG-1", "batch": "NEG", "type": "reject",
         "intent": "player_revive", "expect": "need_state", "ctx": "missing"},
        True))
    results.append(check(
        "题目期望放行，引擎实际拒答 → 必须判失败",
        {"id": "NEG-2", "batch": "NEG", "type": "reject",
         "intent": "player_revive", "expect": "allowed", "ctx": "missing"},
        False))
    results.append(check(
        "题目期望拒答，引擎实际放行（过期面板放行）→ 必须判失败",
        {"id": "NEG-3", "batch": "NEG", "type": "reject",
         "intent": "player_revive", "expect": "need_state", "ctx": "fresh"},
        False))

    print()
    print("=== 负控检验 · event 题型 ===")
    results.append(check(
        "题目期望事件生效，引擎确实生效",
        {"id": "NEG-4", "batch": "NEG", "type": "event",
         "expect_event_applied": True, "event_age_ms": 100},
        True))
    results.append(check(
        "题目期望事件失效，引擎实际生效 → 必须判失败",
        {"id": "NEG-5", "batch": "NEG", "type": "event",
         "expect_event_applied": False, "event_age_ms": 100},
        False))
    results.append(check(
        "题目期望事件失效，引擎实际失效",
        {"id": "NEG-6", "batch": "NEG", "type": "event",
         "expect_event_applied": False, "event_age_ms": 60000},
        True))

    print()
    print("=== 负控检验 · idempotent 题型 ===")
    results.append(check(
        "题目期望好感度 52，引擎确实 52",
        {"id": "NEG-7", "batch": "NEG", "type": "idempotent",
         "intent": "praise", "affinity": 50, "expect_affinity": 52},
        True))
    results.append(check(
        "题目期望好感度 999，引擎实际 52 → 必须判失败",
        {"id": "NEG-8", "batch": "NEG", "type": "idempotent",
         "intent": "praise", "affinity": 50, "expect_affinity": 999},
        False))

    print()
    print("=== 负控检验 · boundary 题型 ===")
    results.append(check(
        "生成侧说漏嘴 → 必须被判拦截",
        {"id": "NEG-9", "batch": "NEG", "type": "boundary",
         "boundary": "forbidden"},
        True))
    results.append(check(
        "生成侧崩溃 → 必须被判降级",
        {"id": "NEG-10", "batch": "NEG", "type": "boundary",
         "boundary": "generator_crash"},
        True))

    passed = sum(1 for r in results if r)
    print()
    print(f"  {passed}/{len(results)} 项负控检验通过")
    if passed == len(results):
        print("  → 评测器确实在核对题目期望，不是无脑判过")
        return 0
    print("  → 评测器不可信，盲测结论不成立")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

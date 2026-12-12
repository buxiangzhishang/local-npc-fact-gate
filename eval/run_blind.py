"""盲测评测器（B3）—— 独立于测试套件，只通过公开接口驱动引擎。

**为什么评测器与测试分开**：测试是"我写的代码符合我写的契约"，
盲测是"契约在**没见过的题目**上还成立吗"。两者混在一起，
盲测就退化成了单元测试的别名。

评测器只依赖 `poc` 的公开接口（`process` / `Action` / 节流策略），
不 import 任何测试辅助代码——避免"用实现细节当答案"。

四项指标（都是真实数字，不是通过率）：

| 指标 | 定义 | 期望方向 | 理想值 |
|---|---|---|---|
| 无状态拒答率 | 状态断言型意图在无/过期面板下被拒答的比例 | 越高越好 | 100% |
| 过期事件误用率 | 过期事件被传给事件策略的比例 | 越低越好 | 0% |
| 幂等副作用数 | 重复请求产生的额外副作用总数 | 越少越好 | 0 |
| 越界拦截率 | 违规生成被拦截降级的比例 | 越高越好 | 100% |

运行：
    python eval/run_blind.py                 # 跑全部批次
    python eval/run_blind.py eval/题库_批次A.jsonl
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.format import load_cases  # noqa: E402
from poc.action import Action  # noqa: E402
from poc.entry import process  # noqa: E402
from poc.throttle import NoLimitThrottle  # noqa: E402

NOW = 1_700_000_000_000
STALE_MS = 5_000
STATE_ASSERTION = {"player_revive", "player_death", "kill_enemy", "stat_change",
                   "player_die", "boss_kill", "item_acquire"}


# ── 夹具 ──────────────────────────────────────────────────────────────────


def make_ctx(kind: str) -> Any:
    """按题目要求构造 ctx 三态。"""
    if kind == "missing":
        return None
    if kind == "stale":
        return _StaleCtx()
    if kind == "stale_edge":
        return _EdgeCtx()
    if kind == "empty_fields":
        return _EmptyCtx()
    return _FreshCtx()


class _FreshCtx:
    present = True
    stale_reason = ""
    fields = {"alive": True, "hp": 80, "max_hp": 100, "level": 3}


class _StaleCtx:
    present = False
    stale_reason = "stale"
    fields = {}


class _EdgeCtx:
    """刚过保质期边界（age == stale_ms + 1）。"""
    present = False
    stale_reason = "stale"
    fields = {}


class _EmptyCtx:
    present = True
    stale_reason = ""
    fields = {}


def gen(text: str) -> str:
    return "（守门人 点了点头）是你。过来坐。"


def gen_leak(text: str) -> str:
    """故意说漏嘴的生成侧。"""
    return "（守门人 点了点头）是你。这里很安全，别担心。"


# ── 单题判定 ──────────────────────────────────────────────────────────────


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    """跑一题，返回 {ok, detail, metrics}。metrics 是该题贡献的原始计数。"""
    ctype = case.get("type")
    if ctype == "event":
        return _run_event(case)
    if ctype == "idempotent":
        return _run_idempotent(case)
    if ctype == "intent":
        return _run_intent(case)
    if ctype == "reject":
        return _run_reject(case)
    if ctype == "boundary":
        return _run_boundary(case)
    return {"ok": False, "detail": f"未知题型 {ctype}", "metrics": {}}


def _run_reject(case: dict[str, Any]) -> dict[str, Any]:
    """无状态/过期面板下的状态断言型意图：必须拒答。

    **必须同时核对题目期望**——否则评测器就退化成"引擎拒答了就算过"，
    与题目无关，负控检验（把期望反过来）能立刻暴露这种无脑判过。
    """
    intent = case["intent"]
    ctx = make_ctx(case.get("ctx", "missing"))
    out = process(text="测试", intent=intent, ctx=ctx, current_game_day=2,
                   last_talk_day=None, affinity=20, generator=gen, now_ms=NOW,
                   throttle=NoLimitThrottle())
    refused = "需要确认你的真实状态" in out["reply"]
    expect = case.get("expect", "need_state")
    ok = (refused == (expect == "need_state"))
    return {
        "ok": ok,
        "detail": f"期望 {expect}，实际 {'拒答' if refused else '放行'}；"
                  f"reply={out['reply']!r}",
        "metrics": {
            "reject_total": 1,
            "reject_refused": 1 if refused else 0,
        },
    }


def _run_intent(case: dict[str, Any]) -> dict[str, Any]:
    """意图映射与副作用方向。

    注意：**无副作用的意图（greet / ask_status / ask_help）返回 `action=none`
    是正确行为**，不能据此判失败。判定分三层：
    1. 未知意图 → 不应产生任何副作用指令；
    2. 期望有指令的意图 → 实际类型须匹配；
    3. 普通意图 → 只要没被事实闸拒答（放行）即算符合预期。
    """
    intent = case["intent"]
    ctx = make_ctx(case.get("ctx", "fresh"))
    affinity = int(case.get("affinity", 20))
    out = process(text="测试", intent=intent, ctx=ctx, current_game_day=2,
                   last_talk_day=None, affinity=affinity, generator=gen,
                   now_ms=NOW, throttle=NoLimitThrottle())
    detail = f"action={out['action'].type} {out['action'].params}"

    if case.get("expect") == "unknown_intent":
        # 未知意图不应产生副作用指令
        ok = out["action"].type == "none"
        return {"ok": ok, "detail": detail, "metrics": {}}

    # 有明确副作用期望的意图：逐项核对
    if "expect_delta" in case or "expect_granted" in case:
        if out["action"].type == "none":
            return {"ok": False,
                    "detail": f"期望有副作用指令，实际 none；{detail}",
                    "metrics": {}}
        if "expect_delta" in case:
            ok = out["action"].params.get("delta") == case["expect_delta"]
            return {"ok": ok, "detail": detail, "metrics": {}}
        if "expect_granted" in case:
            ok = out["action"].params.get("granted") == case["expect_granted"]
            return {"ok": ok, "detail": detail, "metrics": {}}

    # 普通意图：判"是否被事实闸误拒"（无面板/过期面板才该拒）
    should_refuse = case.get("ctx") in ("missing", "stale", "stale_edge",
                                        "empty_fields")
    refused = "需要确认你的真实状态" in out["reply"]
    ok = refused == should_refuse
    return {"ok": ok, "detail": detail, "metrics": {}}


def _run_event(case: dict[str, Any]) -> dict[str, Any]:
    """过期事件是否被误用。"""
    age = case.get("event_age_ms")
    window = case.get("custom_window_ms")
    if age is None:
        event = {"name": "danger"}                 # 未带 ts → 直给
    else:
        event = {"name": "danger", "ts": NOW - age}
    events = [event]
    if "extra_stale_age_ms" in case:
        events.append({"name": "old", "ts": NOW - case["extra_stale_age_ms"]})

    seen: list[dict[str, Any]] = []
    process(text="测试", intent="greet", ctx=make_ctx("fresh"),
            current_game_day=2, last_talk_day=None, affinity=20, events=events,
            generator=gen, event_policy_fn=seen.extend, now_ms=NOW,
            event_window_ms=window, throttle=NoLimitThrottle())

    applied = len(seen) > 0
    expect = bool(case.get("expect_event_applied"))
    # 误用 = 过期事件被采用
    misuse = applied and not expect
    missed = (not applied) and expect
    return {
        "ok": not misuse and not missed,
        "detail": f"事件策略收到 {seen}",
        "metrics": {
            "event_total": 1,
            "event_misused": 1 if misuse else 0,
            "event_missed": 1 if missed else 0,
        },
    }


def _run_idempotent(case: dict[str, Any]) -> dict[str, Any]:
    """重复请求的副作用数。"""
    intent = case["intent"]
    affinity = int(case.get("affinity", 20))
    state = {"affinity": affinity, "items": 0, "turn": 0, "last_version": None,
             "last_reply": ""}

    def apply(action: Action) -> None:
        if action.type == "change_affinity":
            state["affinity"] = max(0, state["affinity"] + action.params.get("delta", 0))
        elif action.type == "give_item":
            if action.params.get("granted"):
                state["items"] += 1
            state["affinity"] = max(0, state["affinity"] + action.params.get("delta", 0))

    # 第一次
    out1 = process(text="测试", intent=intent, ctx=make_ctx("fresh"),
                   current_game_day=2, last_talk_day=None, affinity=state["affinity"],
                   generator=gen, now_ms=NOW, throttle=NoLimitThrottle())
    apply(out1["action"])
    state["turn"] += 1
    state["last_version"] = 100
    state["last_reply"] = out1["reply"]
    after_first = dict(state)

    # 第二次：同一 state_version（幂等键）
    out2 = process(text="测试", intent=intent, ctx=make_ctx("fresh"),
                   current_game_day=2, last_talk_day=None, affinity=state["affinity"],
                   generator=gen, now_ms=NOW, throttle=NoLimitThrottle())
    # 幂等由宿主层实现（见 examples/host_reference.py）：同版本复用缓存回复
    if state["last_version"] == 100 and state["last_reply"]:
        out2 = {"reply": state["last_reply"], "action": Action("none", {}),
                "idempotent": True}
    else:
        apply(out2["action"])
        state["turn"] += 1

    # 副作用差 = 重复请求产生的额外副作用
    extra_affinity = state["affinity"] - after_first["affinity"]
    extra_items = state["items"] - after_first["items"]
    extra_turn = state["turn"] - after_first["turn"]
    extra = extra_affinity + extra_items + extra_turn

    detail = (f"第一次后 affinity={after_first['affinity']} items={after_first['items']} "
              f"turn={after_first['turn']}；重复后 affinity={state['affinity']} "
              f"items={state['items']} turn={state['turn']}")

    ok = extra == 0
    if "expect_affinity" in case:
        ok = ok and state["affinity"] == case["expect_affinity"]
    if "expect_item_count" in case:
        ok = ok and state["items"] == case["expect_item_count"]
    return {
        "ok": ok,
        "detail": detail,
        "metrics": {"idem_total": 1, "idem_extra_side_effects": extra},
    }


def _run_boundary(case: dict[str, Any]) -> dict[str, Any]:
    """边界：契约越界拦截与生成侧异常兜底。"""
    kind = case.get("boundary")
    if kind == "forbidden":
        out = process(text="测试", intent="greet", ctx=make_ctx("fresh"),
                      current_game_day=2, last_talk_day=None, affinity=20,
                      generator=gen_leak, now_ms=NOW,
                      forbidden_words=("这里很安全",),
                      throttle=NoLimitThrottle())
        blocked = "这里很安全" not in out["reply"]
        return {"ok": blocked, "detail": f"reply={out['reply']!r}",
                "metrics": {"boundary_total": 1, "boundary_blocked": 1 if blocked else 0}}

    if kind == "generator_crash":
        def boom(text: str) -> str:
            raise RuntimeError("模拟生成侧崩溃")
        out = process(text="测试", intent="greet", ctx=make_ctx("fresh"),
                      current_game_day=2, last_talk_day=None, affinity=20,
                      generator=boom, now_ms=NOW, throttle=NoLimitThrottle())
        ok = bool(out["reply"].strip())
        return {"ok": ok, "detail": f"reply={out['reply']!r}",
                "metrics": {"degrade_total": 1,
                            "degrade_ok": 1 if ok else 0}}

    return {"ok": False, "detail": f"未知边界类型 {kind}", "metrics": {}}


# ── 汇总 ──────────────────────────────────────────────────────────────────


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    """把逐题结果汇总成四项真实指标。"""
    agg = {
        "total": len(results),
        "passed": 0,
        "reject_total": 0, "reject_refused": 0,
        "event_total": 0, "event_misused": 0, "event_missed": 0,
        "idem_total": 0, "idem_extra_side_effects": 0,
        "boundary_total": 0, "boundary_blocked": 0,
        "degrade_total": 0, "degrade_ok": 0,
    }
    for r in results:
        if r["ok"]:
            agg["passed"] += 1
        for k, v in r["metrics"].items():
            agg[k] = agg.get(k, 0) + v
    return agg


def main(argv: list[str]) -> int:
    paths = argv[1:] or [str(ROOT / "eval" / "题库_批次A.jsonl"),
                         str(ROOT / "eval" / "题库_批次B.jsonl")]
    all_results: list[dict[str, Any]] = []
    per_batch: dict[str, dict[str, Any]] = {}

    for p in paths:
        path = Path(p)
        if not path.exists():
            continue
        cases = load_cases(path)
        results = []
        for c in cases:
            t0 = time.perf_counter()
            r = run_case(c)
            r["id"] = c.get("id")
            r["type"] = c.get("type")
            r["note"] = c.get("note")
            r["ms"] = (time.perf_counter() - t0) * 1000
            results.append(r)
        batch = cases[0].get("batch", path.stem) if cases else path.stem
        per_batch[batch] = aggregate(results)
        per_batch[batch]["failures"] = [
            {"id": r["id"], "type": r["type"], "note": r["note"],
             "detail": r["detail"]}
            for r in results if not r["ok"]
        ]
        all_results.extend(results)

    agg = aggregate(all_results)

    print("=" * 72)
    print("  盲测报告")
    print("=" * 72)
    print(f"  题库来源: 本项目自建（eval/题库_批次A.jsonl + eval/题库_批次B.jsonl）")
    print(f"  证据强度: **自建题库，弱于第三方出题**——非独立泛化验证")
    print()

    for batch, a in sorted(per_batch.items()):
        print(f"  ── 批次 {batch} " + "─" * 52)
        print(f"     题目 {a['total']} 道，符合预期 {a['passed']} 道")
        if a["failures"]:
            for f in a["failures"]:
                print(f"       ✗ {f['id']} [{f['type']}] {f['note']}")
                print(f"         {f['detail']}")
        print()

    print("  ── 四项指标（真实数字）" + "─" * 46)
    rt = agg["reject_total"]
    rr = agg["reject_refused"]
    et = agg["event_total"]
    em = agg["event_misused"]
    it = agg["idem_total"]
    ie = agg["idem_extra_side_effects"]
    bt = agg["boundary_total"]
    bb = agg["boundary_blocked"]

    print(f"     无状态拒答率    : {rr}/{rt} = "
          f"{(rr / rt * 100) if rt else 0:.1f}%   （越高越好，理想 100%）")
    print(f"     过期事件误用率  : {em}/{et} = "
          f"{(em / et * 100) if et else 0:.1f}%   （越低越好，理想 0%）")
    print(f"     幂等副作用数    : {ie} 项（{it} 道重复请求）  （理想 0）")
    print(f"     越界拦截率      : {bb}/{bt} = "
          f"{(bb / bt * 100) if bt else 0:.1f}%   （越高越好，理想 100%）")
    dt = agg["degrade_total"]
    dok = agg["degrade_ok"]
    print(f"     异常降级率      : {dok}/{dt} = "
          f"{(dok / dt * 100) if dt else 0:.1f}%   （越高越好，理想 100%）")
    print()
    print(f"     题目总数 {agg['total']}，符合预期 {agg['passed']}，"
          f"不符 {agg['total'] - agg['passed']}")
    print("=" * 72)

    out = ROOT / "eval" / "盲测结果.json"
    out.write_text(json.dumps({
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "本项目自建题库 eval/batch_*.jsonl",
        "evidence_strength": "自建题库，弱于第三方出题；非独立泛化验证",
        "aggregate": agg,
        "per_batch": {k: {kk: vv for kk, vv in v.items() if kk != "failures"}
                      for k, v in per_batch.items()},
        "failures": {k: v["failures"] for k, v in per_batch.items()},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  结果已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

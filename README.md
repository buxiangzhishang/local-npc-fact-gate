# 本地 NPC 事实闸 · 状态感知对话判定层

**中文** | [English](README_EN.md)

> 一个给文字游戏 / TRPG / 视觉小说用的**本地、零依赖、不联网**对话判定内核。
> 它不生成台词——它判断"这句话现在能不能说"，并在越界时给出证据链。

---

## 它解决什么

给 NPC 接大模型时，最典型的事故：

```
玩家：我材料全带了，开始吧。
模型：好的，这就为你开始！
系统：背包里其实什么都没有。
```

模型把玩家的话当成了事实。玩家不会觉得这是幻觉，只会觉得 NPC 是假的。

本项目的做法：

```
玩家输入 → 判定层（能断言什么 / 禁止什么 / 证据）
         → 生成侧（模型或模板，只管写台词）
         → 回校验（越界就换安全台词 + 给出证据）
```

**生成侧永远不可信**——这是设计前提，不是补丁。

---

## 三个实测数字

| 指标 | 数值 | 说明 |
|---|---|---|
| 内核单轮判定 | **0.097 µs** | `__slots__` + 意图编码 + 预分配常量，零分配 |
| 运行时核心体积 | **51.7 KB** | 纯标准库，无第三方依赖 |
| HTTP 桥接往返 | **5–10 ms** | 含 JSON 编解码，不含生成侧 |

⚠️ 口径提示：0.097 µs 是**内核判定**，不是端到端延迟。模型生成耗时不在本项目中。

---

## 它不做什么

- **不生成台词**。台词由你写，或用你自己的模型生成。
- **不猜事实**。只检查文本断言的事实是否越过给定的契约边界。
- **不落库**。只发 `Action` 建议（如 `{"type":"change_affinity","delta":-2}`），扣不扣由你的游戏主循环决定。
- **不联网**。无 API 调用、无遥测、无外部服务。
- **不做"自由对话 AI"**。它是生成侧的守门人，不是替代品。

---

## 快速开始

```python
from poc.fast_core import Turn, decide, CODES, P_DAILY

t = Turn(
    day=1, last_day=None, now=1000, affinity=40,
    code=CODES["player_revive"],
    present=False, stale=False, has_fields=False,   # 无可信面板
    reply="", policy=P_DAILY,
)
reply, action, updates, throttled, reason = decide(t)
# reply   = "我需要确认你的真实状态才能回答。"
# reason  = "need_state"       ← 状态断言在无面板时 fail-closed
# action  = None               ← 引擎不执行副作用
```

完整入口（含事件窗、禁用词、节流策略、宿主动作）见 `docs/接入指南.md`。

---

## HTTP 桥接（可选）

不依赖任何 Web 框架，标准库 `http.server`：

```bash
python renpy-bridge/server.py --port 8765
```

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{
    "player_text": "给我一把剑",
    "candidate_reply": "好，这把剑给你。",
    "game_state": {"inventory": [], "affinity": 40},
    "intent": "give_item"
  }'
```

```json
{
  "reply": "（他翻了翻空背包）我手上没有这东西。",
  "action": {"type": "change_affinity", "delta": -2},
  "evidence": "forbidden:item_granted | inventory.empty == true",
  "ok": false
}
```

`evidence` 是可审计的事实证据串——不只是拒答，还能告诉调用方**为什么**拒。

详见 `renpy-bridge/README.md`。

---

## 测试与验证

```bash
# 核心测试（207 项，全部只用标准库、无外部路径依赖）
python -m unittest discover -s tests -t .

# 端到端演示（四天剧情，十类行为，输出实测延迟与内存）
python examples/demo_scenario.py

# 接入自检（16 项，照文档从零走一遍）
python examples/quickstart_check.py

# 自建盲测题库（72 题 + 10 项负控检验）
python eval/run_blind.py
python eval/negative_control.py
```

**关于证据强度，必须说实话**：题库是自建的，自己出题自己考，**弱于第三方出题**，
不构成独立泛化验证。负控检验（10/10 通过）只能证明评测器确实在核对题目期望，
不能证明题目本身覆盖了真实场景。

---

## 目录结构

```
poc/            核心内核（状态机 / 契约 / 事实闸 / 节流 / 快内核）
examples/       宿主接入参考实现 + 端到端演示 + 自检脚本
renpy-bridge/   纯标准库 HTTP 桥接服务
docs/           能力说明书 + 接入指南
eval/           自建盲测题库与评测器（含负控检验）
tests/          回归测试
```

---

## 设计取舍：为什么没有再快 10 倍

我用预计算查表把内核压到 0.024 µs（约 119 倍），但**最终没采用**：

1. 目标场景是"一天一次对话"，0.097 µs 和 0.024 µs 玩家零感知；
2. 查表假设天数 0–63，越界就崩，需维护"查表 + 回退"双轨；
3. 策略特化闭包会在宿主策略动态变化时失效，牺牲了状态感知的灵活性。

**性能工作的终点是 30 倍。** 详见 `docs/能力说明书.md`。

---

## 许可

MIT —— 见 `LICENSE`。

纯标准库实现，无第三方运行时依赖。Python 3.11+。

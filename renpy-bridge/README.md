# renpy-bridge · 本地事实闸服务

> 给文字游戏用的**可选、本地、零依赖**事实校验层。
> 不碰 `.rpy`，不联网，不写库，不知道 Ren'Py 的存在——任何能发 HTTP 的前端都能调。

---

## 0. 它解决什么

调用方（模板 / 本地模型 / 云端 LLM）生成一句台词后，本服务判断这句话
**有没有越过游戏状态允许的事实边界**：

```
玩家: 给我一把剑
模型: 好，这把剑给你。
游戏状态: inventory = []          ← 背包是空的
                    ↓
桥接层返回:
  reply    = "（他翻了翻空背包）我手上没有这东西。"
  action   = {"type": "change_affinity", "delta": -2}
  evidence = "forbidden:item_granted | inventory.empty == true"
  ok       = false
```

**角色不会说出自相矛盾的话**——这才是接入 Generating AI 时真正缺的那一层。

---

## 1. 三个口径（对外别混谈）

| 指标 | 数值 | 含义 |
|---|---|---|
| 内核 `decide()` 单轮 | **0.097 µs** | 纯判定，零分配；不含 HTTP、不含生成 |
| HTTP 往返中位数 | **~9 ms** | 本机实测，含 JSON 编解码与 socket；不含生成侧 |
| 生成侧耗时 | **不在本服务内** | 模型在调用方那边，本地/云端都行 |

说"响应 < 0.1ms"时**必须注明是内核口径**；对前端承诺的端到端延迟要用 HTTP 口径。

---

## 2. 启动

```bash
python renpy-bridge/server.py --port 8765
# 事实闸已启动：http://127.0.0.1:8765/v1/check  （Ctrl-C 停止）
```

### 健康检查

```bash
curl http://127.0.0.1:8765/health
# {"status": "ok", "service": "renpy-bridge"}
```

---

## 3. 接口

### `POST /v1/check`

**请求字段**（全部可选，给得越多判得越准）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `character_id` | str | 角色标识，原样回显 |
| `player_text` | str | 玩家输入，用于兜底猜意图 |
| `intent` | str | **建议显式传**；不传则按关键词兜底，猜不出按 `greet` |
| `candidate_reply` | str | 待校验的台词（模板/模型输出都行） |
| `game_state` | dict | `inventory` / `affinity` 等状态快照；空 dict = 无面板 |
| `node` | str | 剧情节点：`first_meet` / `trust` / `crisis` / `aftermath` |

**响应字段**：

| 字段 | 说明 |
|---|---|
| `reply` | 合规则原文，越界则安全台词 |
| `action` | **建议动作**，宿主决定是否执行 |
| `evidence` | 可审计的事实证据串 |
| `ok` | 是否合规 |
| `violations` | 越界事实列表（如 `forbidden:safe_here`） |
| `node` / `intent` / `character_id` | 回显，便于日志与复核 |

---

## 4. curl 实测（可复制）

### 场景 A：背包为空却交付道具 → 拦截

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{
    "character_id": "gatekeeper",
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
  "evidence": "forbidden:item_granted | node=first_meet | inventory.empty == true | affinity == 40",
  "ok": false,
  "violations": ["forbidden:item_granted"]
}
```

### 场景 B：背包有货 → 放行

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{
    "character_id": "gatekeeper",
    "player_text": "给我水",
    "candidate_reply": "好，这壶水给你。",
    "game_state": {"inventory": ["water"], "affinity": 40},
    "intent": "give_item"
  }'
# → ok=true, action={"type":"none"}
```

### 场景 C：无状态却断言复活 → fail-closed

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{"player_text":"我要复活","candidate_reply":"好的你复活了","game_state":{},"intent":"player_revive"}'
# → reply="我需要确认你的真实状态才能回答。", ok=false
```

### 场景 D：危机节点禁止保证安全

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{"player_text":"安全吗","candidate_reply":"这里很安全。","game_state":{"inventory":[]},"intent":"ask_status","node":"crisis"}'
# → ok=false, violations=["forbidden:safe_here"]
```

---

## 5. 设计边界（实话）

1. **不生成台词**。台词由调用方给——模板、本地模型、云端 API 都行。
2. **不猜事实**。引擎只检查"这句话断言的事实"是否越过给定契约；
   意图兜底只猜"想聊什么"，猜不出按能力型处理，不触发事实闸。
3. **不落库**。`action` 只是建议；扣多少好感度、给不给道具，全由游戏主循环决定。
4. **不记录玩家对话**。HTTP 日志被刻意静默——隐私优先。
5. **请求体上限 64 KiB**，超限 400；与主仓 HTTP 边界纪律一致。
6. **默认单线程可跑，生产用 ThreadingHTTPServer**；本服务已用线程版。

---

## 6. 已知限制

- **未在任何真实 Ren'Py SDK 中验证**——本机无 Ren'Py 环境，本服务只证明"桥接层能跑"；
- 事实词表是声明式正则（`poc/contract.py` 的 `CLAIM_PATTERNS`），
  新增游戏专属事实需要补词表，不是自动理解任意自然语言；
- `candidate_reply` 为空时，合规路径会返回空串——调用方应保证有台词或显式降级；
- 多角色独立状态需要调用方自己隔离 `character_id` 与 `game_state`。

---

## 7. 测试

```bash
python -m unittest tests.test_renpy_bridge -v
# 13 项：核心语义 7 + HTTP 6；打印 HTTP 往返中位数
```

---

## 8. 状态

**概念验证**：本桥接服务未在任何真实 Ren'Py SDK 中验证；
如需向 Ren'Py 生态贡献，请先与维护者讨论设计，再提交代码。

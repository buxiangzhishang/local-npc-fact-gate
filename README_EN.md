# Local NPC Fact Gate · State-Aware Dialogue Decision Layer

> A **local, dependency-free, offline** dialogue decision kernel for text games, TRPGs and visual novels.
> It does not generate lines — it decides whether a line may be spoken, and returns an evidence chain when it may not.

[中文](README.md) | **English**

---

## The problem it solves

The classic failure when you put an LLM behind an NPC:

```
Player: I brought all the materials, let's start.
Model:  Sure, starting now!
World:  The inventory is actually empty.
```

The model treats the player's words as facts. The player does not call it a hallucination — they just conclude the NPC is fake.

This project inserts a layer:

```
Player input → decision layer (what may be asserted / what is forbidden / evidence)
             → generation (your model or templates, lines only)
             → output check (cross the boundary? swap in a safe line + evidence)
```

**The generator is never trusted** — that is the design premise, not a patch.

---

## Three measured numbers

| Metric | Value | Notes |
|---|---|---|
| Kernel decision (single turn) | **0.097 µs** | `__slots__` + integer intent codes + preallocated constants; zero allocation |
| Runtime core size | **51.7 KB** | Pure standard library, no third-party dependencies |
| HTTP bridge round-trip | **5–10 ms** | Includes JSON encode/decode; excludes generation |

⚠️ Scope note: 0.097 µs is the **kernel decision**, not end-to-end latency. Model generation time is outside this project.

---

## What it does not do

- **Does not generate lines.** You write them, or use your own model.
- **Does not guess facts.** It only checks whether a line's factual claims cross the supplied contract boundary.
- **Does not write your database.** It emits an optional `Action` suggestion (e.g. `{"type":"change_affinity","delta":-2}`); your game loop decides whether to apply it.
- **Does not use the network.** No API calls, no telemetry, no external services.
- **Is not a "free-form dialogue AI".** It guards the generator; it is not a replacement for one.

---

## Quick start

```python
from poc.fast_core import Turn, decide, CODES, P_DAILY

t = Turn(
    day=1, last_day=None, now=1000, affinity=40,
    code=CODES["player_revive"],
    present=False, stale=False, has_fields=False,   # no trustworthy state panel
    reply="", policy=P_DAILY,
)
reply, action, updates, throttled, reason = decide(t)
# reply   = "I need to confirm your actual state before answering."
# reason  = "need_state"       ← state assertion fails closed without a panel
# action  = None               ← the engine does not apply side effects
```

For the full entry point (event window, forbidden words, throttle policies, host actions), see `docs/接入指南.md`.

---

## HTTP bridge (optional)

Uses nothing but the standard library `http.server`:

```bash
python renpy-bridge/server.py --port 8765
```

```bash
curl -s -X POST http://127.0.0.1:8765/v1/check \
  -H "Content-Type: application/json" \
  -d '{
    "player_text": "Give me a sword",
    "candidate_reply": "Sure, here is the sword.",
    "game_state": {"inventory": [], "affinity": 40},
    "intent": "give_item"
  }'
```

```json
{
  "reply": "(He checks the empty bag.) I have nothing like that on me.",
  "action": {"type": "change_affinity", "delta": -2},
  "evidence": "forbidden:item_granted | inventory.empty == true",
  "ok": false
}
```

`evidence` is an auditable fact string — not just a refusal, but the reason for it.

See `renpy-bridge/README.md` for details.

---

## Tests and verification

```bash
# Core tests (207, standard library only, no external path dependencies)
python -m unittest discover -s tests -t .

# End-to-end demo (four story days, ten behaviour classes, prints measured latency and memory)
python examples/demo_scenario.py

# Integration self-check (16 items, walks the docs from scratch)
python examples/quickstart_check.py

# Self-built blind evaluation (72 items + 10 negative controls)
python eval/run_blind.py
python eval/negative_control.py
```

**Be honest about the evidence**: the test set is self-authored. Self-written questions graded by a self-written grader are **weaker than third-party evaluation** and do not constitute independent generalisation evidence. The 10/10 negative controls only show the grader actually checks the expected answers — not that the questions cover real-world scenarios.

---

## Layout

```
poc/            core kernel (state machine / contract / fact gate / throttle / fast core)
examples/       host integration reference + end-to-end demo + self-check
renpy-bridge/   standard-library HTTP bridge service
docs/           capability spec + integration guide (Chinese)
eval/           self-built blind set and grader (with negative controls)
tests/          regression tests
```

---

## Design trade-off: why the 10× extra speed was rejected

Precomputed lookup tables brought the kernel to 0.024 µs (~119×), but I **did not ship it**:

1. The target is a "one conversation per day" game — 0.097 µs and 0.024 µs are indistinguishable to a player;
2. The table assumes days 0–63; beyond that it breaks and needs a dual "table + fallback" path;
3. Specialised closures fail when the host policy changes mid-session, sacrificing the state-awareness that is the point of the engine.

**30× is the stopping line.** See `docs/能力说明书.md` for the full spec (Chinese).

---

## License

MIT — see `LICENSE`.

Pure standard library, no third-party runtime dependencies. Python 3.11+.

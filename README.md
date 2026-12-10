# A2UILite

**A mobile-native, self-hosted A2UI subset — a real phone-form app, not a chat window.**

 A2UILite is a complete vertical implementation of a minimal [A2UI](https://a2ui.org/)
 (Agent-to-UI) subset: a local model server, a host server that turns agent output
 into **streamed component intents + incremental patches**, and a macOS app in
 phone form (390x844, bottom tab bar, native SwiftUI) that materializes the stream
 with its own component catalog. Zero WebView, zero HTML, zero cloud.

| | |
|---|---|
| Protocol | A2UI subset (22 components, patch-by-id, L0-L3 approvals) |
| Server | Python, WebSocket, diff produced server-side |
| Client | SwiftUI, phone-form macOS app, native rendering only |
| Model | Any localhost OpenAI-compatible endpoint (tested: `mlx_lm.server` + Qwen3-4B-4bit) |
| Trust | Server refuses non-localhost model endpoints, enforced in code |

## Why

A2UI 1.0 (Google, Nov 2026) targets **chat surfaces**: agents streaming component
cards into a conversation. A2UILite answers a different question: **what does A2UI
look like when the client is a real app?**

- Page/tab navigation instead of a chat transcript
- Tabs map 1:1 to harness-session lifecycle (open / switch / pause / close / resume)
- Approvals are first-class native components with a 4-level taxonomy (L0 auto -> L3 confirm + revoke)
- The whole stack runs self-hosted on a 4B local model and keeps working when the model is slow, dead, or lying

## Verified numbers

Every claim is enforced by a probe, not a narrative. Full gate table:
[reports/FINAL.md](reports/FINAL.md).

| Gate | Measured |
|---|---|
| Full-tree replacement after initial frame | **0** (patch-by-id only) |
| Reflow frames on late component injection | **0** (skeleton-first, slot-stable) |
| Interaction while streaming | 20/20 delivered |
| Token ratio: A2UI path vs equivalent chat prose | **0.37** (median, fair-prompt methodology) |
| Patch apply, main thread p95 | **2.37 ms** (1,007 ops on a 1,000-row tree) |
| Scroll on a 10,000-row tree (30,004 nodes) | 60 fps |
| Cold launch (proc -> first frame) | 254-269 ms median |
| Non-localhost connections during sessions | 0 (lsof-audited) |
| Survives: model outage mid-stream, 5 s TTFT, malformed input fuzz (177 cases), MITM-injected bad frames/patches, reconnect storms, registry cap (310 sessions) | yes, all probed |

## The demo app: Kitchen Pass (清灶)

The agent designing this repo chose the concept itself: a **local task stovetop**.
Long-running tasks are "pots" simmering on a stove; each pot is a tab and a harness
session; you watch the fire (streaming progress), and destructive actions (L2) pop
a native approval card before anything moves.

| Shell | Session detail | Approval card |
|---|---|---|
| ![Shell](docs/screenshots/01_shell.png) | ![Detail](docs/screenshots/02_dir_detail.png) | ![Approval](docs/screenshots/08_approval_l2.png) |

More: [docs/screenshots/](docs/screenshots/) (13 self-rendered snapshots: resume-after-kill, token ledger, badge notifications, model-outage degradation).

## Architecture

```
mlx_lm.server / llama-server (localhost:8800, OpenAI-compatible)
   |  model emits component intents, never raw data values
   v
host server  (server/,  ws://localhost:8900/a2ui)
   - session registry (cap 300, TTL sweeper, resume replay)
   - template scripts: skeleton-first, model results patched in async
   - intent parse -> validate -> repair -> degrade (never breaks the stream)
   - server-side diff: client only ever applies patches
   v
KitchenPass  (app/,  SwiftUI,  phone form 390x844)
   - 20-component native catalog, bottom tabs = sessions
   - A2Tree.apply mirrors proto semantics (indexed, O(N+ops))
   - L0-L3 approval components, outbox offline queue, auto-reconnect
```

## Repo layout

```
proto/     the A2UI subset protocol: single source of truth (components, ops, ids)
server/    host server: sessions, templates, model client (localhost-only, failover)
app/       SwiftUI phone-form client (swiftc build, no Xcode project)
probes/    90+ verification probes + 96-step regression suite
context/   protocol notes (A2UI.md) and 20 hard-won pitfalls (PITFALLS.md)
docs/      APP_CONCEPT.md, screenshots
reports/   FINAL.md + key evidence (token ledger, gates, regression)
```

## Quickstart

Requirements: macOS 14+ with swiftc (Xcode CLT), Python 3.12+.

```bash
# 1. local model (any OpenAI-compatible localhost server works)
pip install mlx-lm
mlx_lm.server --model ~/models/Qwen3-4B-4bit --port 8800

# 2. host server (deps: websockets)
pip install websockets
A2UI_MODEL_ID="$HOME/models/Qwen3-4B-4bit" python -m server

# 3. app
cd app && ./build.sh && open build/KitchenPass.app
```

Run the verification suite:

```bash
python -m pytest proto/ server/ -q        # 80+ unit tests
python probes/regression.py               # 96-step x 3 rounds
```

## Relation to A2UI 1.0

Not a competing protocol. A2UILite pins a minimal subset and extends it in three
directions that chat-surface implementations don't need:

1. **App-native consumption model** - tab <-> session lifecycle mapping,
   pause/resume semantics for backgrounded tabs, resume-after-reconnect.
2. **Approval taxonomy as components** - L0 auto / L1 first-grant / L2 every-time /
   L3 confirm-and-revoke, riding the bidirectional function-call channel.
3. **Conformance probes** - `probes/` is a reusable witness suite (incrementalism,
   reflow stability, token ledger, cloud egress audit, chaos drills) that can
   score any A2UI-style implementation, not just this one.

## How it was built

Unattended. An autonomous coding agent ran the goal for 8+ days across relayed
sessions (STATE.md / AUDIT_LOG.md handoff discipline), produced 100 milestones
under a red-test-first rule, and never announced a gate it couldn't measure.
The full audit trail lives with the source repo; this snapshot preserves the
code, the protocol, the probes, and the evidence.

## License

MIT

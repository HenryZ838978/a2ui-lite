# A2UILite

![A2UI 1.0 vs A2UILite](docs/figures/a2ui-vs-a2uilite.gif)

**A mobile-native, self-hosted A2UI subset.**

Left: upstream A2UI 1.0 generated component surface. Right: A2UILite as a real
phone app. Same protocol, different consumption model.

![Fixed vocabulary beats chat prose](docs/figures/token-ledger.png)

![Boundary probes](docs/figures/boundary-probes.png)

A2UILite pins a minimal [A2UI](https://a2ui.org/) subset and adds:

- Page/tab navigation instead of a chat transcript
- Native approvals instead of prompt-text confirmations
- A reusable conformance suite for incrementalism, token cost, and failure boundaries

| Gate | Measured |
|---|---|
| Fixed vocabulary vs chat prose | **63% fewer completion tokens** |
| Full-tree replacement after initial frame | **0** |
| 30,004-node scroll | **60 fps** |
| Patch apply, main thread p95 | **2.37 ms** |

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
docs/      APP_CONCEPT.md, screenshots, figures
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

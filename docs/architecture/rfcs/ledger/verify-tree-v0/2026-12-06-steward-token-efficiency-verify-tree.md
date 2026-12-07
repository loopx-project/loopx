# VerifyTree Checkpoint: Steward Token Efficiency and Context Continuity (2026-12-06)

- **Date:** 2026-12-06
- **RFC:** [Verify Tree: Layered Verification for Semantic State Machines and System Evolution (v0)](../../verify-tree-v0.md)
- **Language mirror:** [中文版](2026-12-06-steward-token-efficiency-verify-tree.zh-CN.md)
- **Baseline:** `e410b012e67a2` (`origin/main`)

## 1. Root Outcome Protected

The global LoopX Steward must deliver high token efficiency across single-turn and multi-turn conversations (avoiding redundant inline payload dumps and repeated static reader instructions on primed sessions) **without weakening** lossless evidence recovery, exact source binding (`manager_input_matches`), untrusted-data framing, `not_read` coverage honesty, or authority/rollover isolation.

This branch establishes the **Steward Subsystem Node (`S1`–`S6`)** inside LoopX's overall Verify Tree so aggressive context compaction, prompt streamlining, or Loop 3 rewrites cannot silently trade away safety, auditability, or recovery continuity for lower input tokens.

```text
Outcome: Token-Efficient Steward Without Losing Evidence, Source Binding, or Authority Safety
├── Branch S1 [REQUIRED]: Lossless Multi-Section Private Capture & Integrity Recovery
│   ├── Owner: loopx/capabilities/native_chat/manager_context.py::native_manager_context
│   │          + loopx/control_plane/turn_driver/decision_capture.py
│   ├── Invariant: Offloading oversized recent_delivery_history, current_todos, attention,
│   │              agents[*].todos, deliveries, goal_lifecycle, or bound_steward.managed_steward.monitors
│   │              MUST preserve 100% lossless recovery via context_read.recovery_command and
│   │              exact per-section read_reference.command with SHA-256 tamper rejection,
│   │              0700/0600 private permissions, and zero mutation of the caller's context dict.
│   ├── Counterexample: Prior native_manager_context offloaded only 3 fields while leaking
│   │                   ~26 KB of duplicate agents[*].todos + ~17 KB of goal_lifecycle/deliveries/monitors
│   │                   inline on every Turn.
│   └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees)
│                 + tests/test_manager_native_context.py + public L0/L1 context-delivery suite
├── Branch S2 [REQUIRED]: Semantic Delta Delivery Safety & Baseline Commit Discipline
│   ├── Owner: loopx/capabilities/native_chat/manager_context.py (ManagerContextDeltaBaseline)
│   │          + loopx/capabilities/native_chat/antigravity_adapter.py (_run_turn rollover/commit)
│   ├── Invariants:
│   │   - Delta stubs MAY elide unchanged Goals/sections ONLY on a primed Turn sharing the exact
│   │     (cascade_id, runtime_profile, authorization_scope_id) of a previously COMPLETED Turn.
│   │   - Semantic fingerprinting strips only wall-clock observation timestamps (observed_at,
│   │     window_start/end, volatile status digest); ANY unknown/future field is hashed fail-closed.
│   │   - A failed, interrupted, or timed-out Turn MUST NEVER advance the committed baseline.
│   │   - Cascade rollover (start_step_index >= max_cascade_steps), scope change, profile change,
│   │     isolated_cascade, or read_only_review MUST reset/bypass delta and re-frame the Turn
│   │     with full_offloaded_context + full NATIVE_MANAGER_READ_INSTRUCTION before dispatch.
│   ├── Counterexample: native_manager_context builds a delta for cascade-1 before start_turn(),
│   │                   then _run_turn() rolls over to fresh cascade-2 — without pre-send re-framing,
│   │                   cascade-2 would receive a delta against a baseline it never saw.
│   └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees) + public L0/L1 context-delivery suite
├── Branch S3 [REQUIRED]: Source Binding & Untrusted-Data / Prompt-Injection Isolation
│   ├── Owner: loopx/capabilities/native_chat/manager_input.py (manager_turn_input, manager_input_matches)
│   ├── Invariants:
│   │   - context_delegation.source_id MUST remain inline on every Turn (full or delta).
│   │   - manager_input_matches(prompt, message=..., request_ref=...) MUST pass on both Turn-1
│   │     full frames and primed delta frames, and reject wrong message, wrong source_id, wrong
│   │     schema, quoted frame markers, and trailing unbound text.
│   │   - Core evidence remains explicitly framed as untrusted JSON data, never instructions.
│   └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees)
│                 + tests/test_antigravity_steward_adapter.py + public L0/L1 context-delivery suite
├── Branch S4 [REQUIRED]: Authority Non-Escalation & Honest `not_read` Coverage
│   ├── Owner: manager_context.py + manager_input.py
│   ├── Invariants:
│   │   - Every offloaded section carries explicit status="not_read" / todos_status="not_read" /
│   │     monitors_status="not_read" or unchanged_since_snapshot; never silently omitted as empty.
│   │   - restricted profile, _read_only_review, and non-Antigravity adapters retain exact
│   │     incumbent full inline parity with zero private capture IO.
│   └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees) + public L0/L1 projection/context suites
├── Branch S5 [REQUIRED]: Primed Boilerplate Elimination Without Obligation Clause Loss
│   ├── Owner: manager_input.py + manager_context.py + antigravity_adapter.py
│   ├── Invariants:
│   │   - Turn 1 (first Turn with context_read on a cascade, or after rollover/restart/failure)
│   │     MUST deliver complete NATIVE_MANAGER_READ_INSTRUCTION verbatim (zero clause loss).
│   │   - Subsequent primed Turns on the same cascade replace the 990 B instruction wall with
│   │     compact NATIVE_MANAGER_READ_PRIMED_REMINDER (~135 B) and elide unchanged
│   │     context_delegation.instruction (~1,179 B).
│   └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees) + public L0/L1 context-delivery suite
└── Branch S6 [BEHAVIOR-GATED EFFICIENCY]: Measured Token Ratchet & Feature-Off Parity
    ├── Owner: manager_context.py + context_delivery machine config (mode, antigravity_mode, delta_delivery)
    ├── Invariants:
    │   - Behavior branches S1–S5 MUST pass before claiming any byte/token reduction.
    │   - On a populated 4-Goal synthetic portfolio (~280 KB raw):
    │       * Turn 1 wire bytes cut >= 45% vs legacy 3-field offload (>= 85% vs raw).
    │       * Unchanged follow-up Turn 2 wire bytes cut >= 85% vs legacy follow-up (>= 95% vs raw).
    │       * Single-goal delta Turn 3 wire bytes cut >= 70% vs legacy follow-up (>= 90% vs raw).
    │   - LOOPX_CONTEXT_DELIVERY=off and context_delivery.antigravity_mode=off return the exact
    │     input object untouched; context_delivery.delta_delivery=off and
    │     LOOPX_MANAGER_DELTA_DELIVERY=off disable delta elision cleanly while retaining Turn-1 offload.
    └── Evidence: external private L2 pack (loopx-core-deep in loopx-project/loopx-verify-trees) + public L0/L1 context/projection suites
```

## 2. Matched Measurements (Before vs. After)

Measured on anonymized real 4-Goal Steward captures (same snapshot basis, zero private content retained) and locked by synthetic regression fixtures in the external private L2 pack (`loopx-core-deep` in `loopx-project/loopx-verify-trees`) alongside public unit/L0/L1 tests:

| Scenario (4-Goal Live Portfolio) | Raw `manager_turn_context_v1` | Legacy 3-Field Offload (`origin/main`) | New Multi-Section Offload + Semantic Delta | Reduction vs. Legacy | Reduction vs. Raw |
| --- | ---: | ---: | ---: | ---: | ---: |
| Turn 1 (unprimed, full reader contract) | 300,274 B | 68,264 B | 36,294 B | **-46.8%** | **-87.9%** |
| Follow-up Turn 2 (0/4 Goals semantically changed) | 300,274 B | 68,264 B | 6,185 B | **-90.9%** | **-97.9%** |
| Follow-up Turn 3 (1/4 Goals semantically changed) | 300,016 B | 68,264 B | 14,335 B | **-79.0%** | **-95.2%** |

Key drivers eliminated:
1. `goals[*].agents[*].todos`: **28,388 B -> 3,508 B** on Turn 1 (-87.6%) via `/goals/{i}/agents` offload.
2. `goals[*].deliveries` + `goal_lifecycle` + `bound_steward.managed_steward.monitors`: **16,743 B -> 6,215 B** on Turn 1 (-62.9%) via lossless private-capture offload.
3. Per-turn full re-emission of unchanged Goals and top-level sections on primed cascades: **66.6 KB -> 6.2 KB** on unchanged follow-ups via `manager_context_delta_v0`.
4. Repeated `NATIVE_MANAGER_READ_INSTRUCTION` (990 B) + `context_delegation.instruction` (1,179 B) on primed follow-up turns: **2,169 B -> 135 B** (-93.8%) without losing a single Turn-1 or post-rollover obligation clause.

## 3. Loop 3 Rewrite Subtraction Contract (For the Next Rewrite)

When refactoring or rewriting the Steward transport and context-delivery layer toward a single TypeScript core (Issue #9852 / Loop 3), any candidate implementation MUST preserve all six branches (`S1`–`S6`) against this frozen Verify Tree:

1. **Single-capture lossless rule:** Never summarize or drop raw evidence without writing the exact unmodified snapshot to private `0700`/`0600` storage verifiable by SHA-256 and JSON Pointer readback.
2. **Commit-after-completion baseline rule:** Never advance a session's delta baseline before the upstream host confirms Turn completion on the exact same thread/cascade. Rollover, restart, scope change, or isolated review MUST fall back to a self-contained full snapshot + full reader contract before dispatch.
3. **Fail-closed semantic fingerprinting:** Strip only explicitly named wall-clock observation timestamps when detecting unchanged Goals; any unknown or newly added schema field MUST invalidate the fingerprint and force full delivery.
4. **Source-binding invariance:** Compression and delta elision MUST NEVER drop `schema_version` or `context_delegation.source_id`, nor relax `manager_input_matches()` exact-byte verification.
5. **Behavior-first efficiency gating:** Token or byte reductions are admissible only when all safety, recovery, source-binding, and feature-off parity leaves (`S1`–`S5`) pass first.

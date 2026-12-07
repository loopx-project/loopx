# VerifyTree Consolidation Checkpoint for `v2.4.2`

- **Date:** 2026-12-05
- **RFC:** [Verify Tree: Layered Verification for Semantic State Machines and System Evolution (v0)](../../verify-tree-v0.md)
- **Language mirror:** [中文版](2026-12-05-v2-4-2-consolidation-checkpoint.zh-CN.md)
- **Baseline:** `b184aad7e588b` (`origin/main` heading into `v2.4.2`).

## Scope and consolidated assets

Against baseline `b184aad7e588b`, the cross-machine invariant suite
[test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py)
consolidates executable release checks across real File and SQLite backends
(without fake stores or persistence mocks) alongside the existing formal assets:

- **Formal proofs and bounded models:**
  - Lean 4 proofs under [regression/](../../../../../regression/) covering Turn
    settlement readback (`TurnSettlementEvidence.lean`), monitor poll successor
    identity (`MonitorPollSuccessorIdentity.lean`), delivery journal routing
    (`OperationDeliveryJournalRoute.lean`), and Steward exact-head review,
    link correlation, pagination, and return recovery (`Steward*.lean`).
  - Delegated Host lease deadline Lean 4 model in
    [tests/models/host_lease/](../../../../../tests/models/host_lease/README.md)
    (`Deadline.lean`).
  - Bounded TLA+/TLC model in
    [tests/models/turn_recovery/](../../../../../tests/models/turn_recovery/README.md)
    (`TurnRecovery.tla`, single-step settlement abstraction).
- **Executable cross-machine release invariants (`test_verify_tree_release_invariants.py`):**
  1. **Boundary Todo text validation (`File` + `SQLite`):** `normalize_new_todo`
     and `update_goal_todo` reject non-string and whitespace-only inputs without
     mutating canonical Todo state, while preserving valid whitespace-normalized
     `str` edits.
  2. **Stale `task-lease` generation isolation (`File` + `SQLite`):** after CAS
     `acquire`/`renew`/`transfer` advances version and `lease_epoch`, protected
     `renew`, `update_goal_todo`, and `complete_goal_todo` calls carrying prior
     stale generations fail closed while historical readback and replay remain
     accessible.
  3. **Basis-consistency fold guard (`KeepRaw`):** matched `Stage-then-Swap`
     anchor/prefix/epoch/source basis and `VerifiedClose` (`candidate_sha`,
     `acceptance_digest`, `verifier_version`) admit `FoldToReceipt`, whereas
     mismatched or stale basis inputs fail closed to `KeepRaw` while preserving
     raw state and prefix KV invariance.
  4. **Turn settlement and `quota_spend` idempotent replay (`File` + `SQLite`):**
     replaying an already-committed Turn (`--resume-turn-key`) and replaying
     `spend_quota_slot` with the identical `effect_ref` preserve original
     settlement receipts with zero duplicate Host launch or quota debit, while
     actor mismatch fails closed.

## Explicit open items retained for M2/M3

Full cross-domain composition, PostgreSQL authority-store qualification, default
production cutover of live context folding from completion receipts to
`VerifiedClose`, successor scheduling and original-context App/Lark delivery,
and Loop 3 subtractive slice gates remain staged/open rather than closed by
this checkpoint.

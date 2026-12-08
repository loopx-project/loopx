# VerifyTree Checkpoint: Multi-Agent Replan Liveness and Execution Readiness (2026-12-06)

- **Date:** 2026-12-06
- **RFC:** [Verify Tree: Layered Verification for Semantic State Machines and System Evolution (v0)](../../verify-tree-v0.md)
- **Language mirror:** [中文版](2026-12-06-multi-agent-replan-liveness-verify-tree.zh-CN.md)
- **Baseline:** `b6ed93e6890db` (`origin/main`)

## 1. Root Outcome Protected

In a shared multi-agent Goal, an idle peer lane must wake and replan whenever it has eligible deferred resume work, an unacknowledged goal/vision gap, or an unowned work transition, while remaining quiet when its own explicit wait or anti-spin acknowledgement genuinely holds. This Verify Tree branch pins the exact invariants, counterexamples, positive controls, and Loop 3 rewrite contracts derived from recurring multi-agent quiet-stall incidents.

```text
Outcome: Multi-Agent Goal-Oriented Liveness Without Spin-Loops
├── Branch 1 [REQUIRED]: Presentation-Budget Independence (Deferred Resume Fairness)
│   ├── Owner: summary_projection.ts::laneFairVisibility
│   │          + project_asset_todo_summary.py::_claimant_fair_bounded_dict_items
│   │          + resume_planning.ts::deferredVisibility
│   ├── Invariant: ready_by_agent[agent] > 0  ==>  current_agent_deferred_resume_count >= 1
│   ├── Counterexample: 10+ ready deferred todos from peers fill global cap=8; peer at #11 drops to 0
│   └── Evidence: resume_planning.test.ts + test_project_asset_contract.py
│                 + test_verify_tree_release_invariants.py (File + SQLite)
├── Branch 2 [REQUIRED]: Peer-Lane Isolation in Blocked-Successor Waits
│   ├── Owner: resume_planning.ts::successorWaits
│   ├── Invariant: unclaimed todo waiting on todo_done:<X> where owner(X) != agent
│   │              MUST NOT enter blocked_successor_items or park agent in agent_scope_wait
│   ├── Positive Control: claimed_by == agent waiting on peer B's <X> REMAINS a valid wait;
│   │                     unclaimed wait on user gate / unclaimed / self-owned non-blocked target stays valid
│   ├── Counterexample: unclaimed historical deferred todos waiting on peer B parked unrelated idle peer A
│   └── Evidence: resume_planning.test.ts + test_verify_tree_release_invariants.py (File + SQLite)
├── Branch 3 [REWRITE CONTRACT]: Vision ACK Anti-Spin vs. Unclosed-Vision Liveness
│   ├── Owner: replan_semantics.ts::acknowledgeVisionEvidence + replan_rules.py
│   ├── Protected Tradeoff: same-timestamp fresh_vision_path_outcome ACK prevents 3m spin loops
│   │                       on as_needed visions (replan_semantics.test.ts)
│   ├── Counterexample: vision_patch_proposed + as_needed + prose-only replan_trigger_summary
│   │                   + same-timestamp fresh_vision_path_outcome ACK silences VISION_ACCEPTANCE_GAP
│   │                   indefinitely unless a typed trigger fires
│   └── Loop 3 Rewrite Gate: separate bounded anti-spin cooldown from permanent gap silencing;
│                            require typed observable triggers instead of prose-only trigger summaries
└── Branch 4 [CROSS-LAYER READINESS]: Executor Readiness != Liveness (Account Entitlement)
    ├── Owner: packages/loopx-codex-provider-routing/src/.../native_policy.ts + native_host.py
    ├── Invariant: used_percent == 0 on plan_type == "free" (no credits) MUST classify as plan_ineligible,
    │              never available; active slots removed from policy.slots MUST rotate off
    ├── Counterexample: expired subscription downgraded to free reported 0% used and trapped all traffic
    └── Evidence: packages/loopx-codex-provider-routing/smoke/native-policy.test.mjs
                  + test_plan_entitlement_health.py (PR #10267)
```

## 2. Executable Cross-Machine Invariants Added

In [test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py) (exercising real `File` and `SQLite` authority stores with zero persistence mocks):

1. **Invariant 5 — Multi-agent deferred-resume presentation-budget independence (`File` + `SQLite`):**
   - **Setup:** 10 overdue `resume_at` deferred Todos claimed by peer agents (`operations`, `value-scout`) precede 1 overdue `resume_at` deferred Todo claimed by `agent-a` at slot #11 (beyond the global display cap of 8).
   - **Verified through production CLI (`quota should-run --agent-id agent-a`):** `deferred_work_counts.ready_by_agent["agent-a"] == 1`, `current_agent_deferred_resume_count == 1`, `effective_action == "successor_replan_required"`, and `should_run is True`.
2. **Invariant 6 — Peer-lane isolation against cross-peer unclaimed blocked successors (`File` + `SQLite`):**
   - **Setup:** `value-scout` owns open `todo_peer_c1`; an unclaimed deferred Todo `todo_unclaimed_c4` waits on `todo_done:todo_peer_c1`; `agent-a` has an open unacknowledged `vision_acceptance_gap` and zero open Todos of its own.
   - **Verified through production CLI (`quota should-run --agent-id agent-a`):** `blocked_successor_wait_candidates == []`, `effective_action == "autonomous_replan_required"`, `should_run is True`, and `autonomous_replan_obligation` carries `vision_acceptance_gap`.
   - **Positive control (TS owner `resume_planning.test.ts`):** When `agent-a` explicitly claims a dependent successor waiting on `todo_peer_c1`, `blocked_successor_items` retains that successor.

An acknowledged open Vision with `as_needed` or an omitted advancement
policy gets a one-hour recheck deadline from the accepted review's timestamp
when it has no causal wait. Explicit `repeat_until_closed` keeps its existing
handling. During this window the
scheduler can wait for the deadline or an earlier known transition, without
opening a model Turn for the unchanged Vision. At the deadline an outstanding
gap can again require replan. A linked wait keeps its original condition, and
independent ready work and newer evidence remain available earlier. File and
SQLite coverage exercises the Codex entrypoint before and after the deadline,
including an unrelated monitor, an exact wait, and original Turn replay.

## 3. Loop 3 Rewrite Subtraction Contract (For the Next Rewrite)

When refactoring or rewriting the control plane toward a single TypeScript core (Issue #9852 / Loop 3), any candidate implementation MUST preserve these four properties against the frozen Verify Tree before deleting legacy Python projections:

1. **Query-before-display-cap rule:** Never slice a shared multi-agent lane (`deferred_resume_candidates`, `claimed_*`, `resume_blocked_items`) to a fixed global display count before per-agent admission or wakeup evaluation. Presentation limits may bound display serialization only after per-lane completeness or claimant-fair retention (`>= 1` per distinct bucket) is guaranteed.
2. **Causal ownership rule for quiet waits:** An agent may enter `agent_scope_wait` ONLY for waits causally bound to that agent (explicitly `claimed_by == agent`, or an unclaimed wait on an unclaimed/user-gate/self-owned target). Unclaimed backlog dependencies waiting on another peer's work are diagnostic visibility, never quiet-wait authority for unrelated peers.
3. **Typed trigger rule for unclosed visions:** Anti-spin cooldowns and unclosed-vision wake triggers must remain separate state dimensions. A prose-only `replan_trigger_summary` on an `as_needed` vision must not be mistaken for a live external trigger; external conditions (PR merge, review decision, regression watch) must attach typed observable conditions or monitors.
4. **Readiness-over-liveness rule for execution adapters:** Every model/account/proxy adapter must separate process/network liveness from serving readiness (entitlement/plan eligibility, policy membership, transport reachability), ensuring failed/ineligible nodes fail closed and rotate rather than masquerading as 100%-free healthy capacity.

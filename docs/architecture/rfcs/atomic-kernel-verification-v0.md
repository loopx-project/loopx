# RFC: Atomic Kernel Verification (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial
- **Authors / owners:** LoopX control-plane maintainers
- **Created:** 2026-12-30
- **Last normative revision:** 2026-12-30
- **Implementation baseline:** `a505d89f2c`
- **Tracking issue:** [#12734](https://github.com/loopx-project/loopx/issues/12734)
- **Language mirror:** [中文版](atomic-kernel-verification-v0.zh-CN.md)

Section 4 records baseline behavior. Sections 1–3 and 5–11 define the proposed verification contract.
Section 12 defines the legacy upgrade boundary. Keep both languages aligned and phase timings in the [kernel ledger](ledger/atomic-kernel-verification-v0/2026-12-30-kernel-registration.md).

## 1. Decision

Judge each command by four observations. State the invariant and a falsifying example before inspecting the implementation.
The existing typed TypeScript owner decides the effect. Providers persist it. Lean checks an independent model in development and CI.
A smaller kernel may change locks, intermediate states and call order while preserving the observable contract.

## 2. Problem

A Turn writes an export, spends two slots and crashes before the settlement receipt reaches the log.
A user adds a requirement while recovery is pending. Retrying from the old plan could debit twice or erase the requirement.
A successful final response alone detects neither error.

## 3. Scope

Start with Turn, Quota, Todo and Acceptance recovery. Apply the same checks to later handoff and context folding.
Keep the [Effect Interpreter](agent-loop-effect-interpreter-v0.md) and the
[small-kernel distribution boundary](monorepo-distribution-split-v0.md) tracked by [#5072](https://github.com/loopx-project/loopx/issues/5072).
This adds no scheduler, permission source, production Lean dependency or distribution change.

## 4. Current behavior

- The legacy Goal registry advances its authority generation on effective stop. Resume preserves the advanced value.
  Local Turn publication checks the caller binding. This covers calls carrying that binding.
- A prepared writeback can still be refused at the final registry check. An already admitted debit for a committed write can finish.
- Local File and SQLite regressions exercise interrupted publication, competing receipt repair and sync failures.
  See `test_turn_interruption_recovery.py`, `test_settlement_receipt_race.py` and `test_quota_rollout_sync.py` in `tests/control_plane/`.
  `Lifetime.lean` models lifetime-scoped storage. Production-wide historical partitioning remains unqualified.

## 5. Proposed command contract

Compare **admitted inputs → decided effect → durable business record → independently observed receipt** for one operation.

| Observation | Required evidence |
| --- | --- |
| Admitted inputs | Exact Goal lifetime, Agent, Todo, Turn, command step, applicable admission versions and original terms such as slots and source. |
| Decided effect | The typed owner's decision to apply, reuse, repair or hold, with the original effect identity. |
| Durable business record | Reopen the authoritative store and verify identity, content and amount. A prepared journal cannot establish whether a write occurred. |
| Independently observed receipt | Read the matching acknowledgement from storage independently of the reply. Check identity, physical count and the provider's durability condition. |

Use the same logical key across retries. Reject changed terms under that key.
At the owner's commit boundary, recheck the applicable versions and serialize the decision with the mutation or use an equivalent conditional write.
An index conflict requires a fresh read and another decision. A refreshed index alone grants no authority.

### Independent versions

These names describe logical comparisons. Providers may implement them with opaque tokens.

| Dimension | What changes it | What a stale observation cannot do |
| --- | --- | --- |
| Auth Generation | Revocation or a change in applicable authority, even if original values return | Admit fresh work from an old preview |
| Goal Lifetime | Delete and recreate, including under the same name | Attach old writes, debits or receipts to the new Goal |
| Task Lease Epoch | A new task grant, even to the same Agent | Commit fresh task work as the prior holder |
| Context Fold Epoch | Replacement of the accepted fold or its source basis | Reuse an obsolete summary as proof of completion |

A lease transfer cannot cancel a fixed settlement. A context fold grants no lease.
Keep historical audit records attributable to the original lifetime. Never infer continuity from a reused name.

### Recovery under uncertainty

| Evidence for this effect | Allowed next step |
| --- | --- |
| Confirmed absence | A complete authoritative lookup establishes no record or receipt. Retry only with valid admission for the step. |
| Unknown | A read failed, the index is stale or sync is unconfirmed. Hold and repeat the authoritative read or durability check. |
| Contradictory | A complete read finds a receipt without its debit, mismatched terms or duplicate identities. Preserve evidence, block execution and reconcile. |
| Exact match | Reuse the result. Repair only a demonstrably absent receipt for a verified record, under the same identity. |

**Unknown ≠ absence.** A single provider may expose one hold result for both unknown and contradictory evidence.
When stop wins before admission, refuse the new effect. A prepared journal cannot override a final writeback refusal. After debit admission for an already committed write,
settle only the fixed identity and terms. This permits neither another Host invocation nor new work after stop.

## 6. Design trade-off

A single transaction can enforce the contract when all records share a store.
Across stores, use the existing journal, idempotent commits and independent readback. This permits partial progress and costs extra reads.
Both an optimistic retry and a serialized lookup can qualify. A specific lock name or interleaving is a test fixture detail.

For two completed retries with no other writer or deletion, count physical receipts for the same effect before and after.
If the API reports who appended, the number of successful append claims must equal the increase.
For serial calls reopen after each reply. For overlapping calls allow either writer to win.

## 7. Safety and privacy

For a fixed effect, require at most one debit, exactly the admitted amount when debited and no unrelated changes.
Every successful revision advances the logical version and retains every unresolved obligation and its evidence lineage
unless an authorized transition explicitly discharges it. Re-read before merging concurrent revisions.
Handoff must bind the intended receiver and revision. Folding must retain unresolved work and invalidate stale evidence.

## 8. Migration and rollback

Start with read-only comparisons over synthetic fixtures. Keep the runtime and stored formats unchanged.
Remove a failing comparison independently, record the gap and withhold the affected claim.
Any storage cutover needs its own compatibility, backfill and rollback decision.

## 9. Acceptance

| Minimal counterexample | Required result |
| --- | --- |
| Crash between ledger commit and receipt, then race two retries | One original debit, one matching durable receipt after repair, no new Host call. Either retry may observe the other's repair. |
| One ledger row still exists, but two slots became one | Reject the amount mismatch even when the count passes. |
| Two revisions add requirements during recovery, then replay an old snapshot | Keep both additions and the original Todo. Reject a stale publication or recompute against the new head. |
| Stop and resume, then delete and recreate while an old child remains alive | Reject the old preview and isolate the replacement Goal from the delayed write. |

Run Lean on `CrashRecovery.lean`, `TurnSettlementEvidence.lean`, `RolloutDurability.lean` and `ReplanObligations.lean` under `regression/`.
Weaken the relevant guard and require a failing proof or counterexample. Run the real CLI against reopened File and SQLite stores.
A projected trace checks a selected schedule. A theorem covers its modeled schedules under its stated assumptions.

## 10. Operating conditions

Safety must hold after every finite interruption prefix. Progress needs stable identity, serialized commits, truthful durable reads
and at least one uninterrupted matching retry. Endless crashes or physical loss of committed data fall outside that guarantee.
Report passed, failed and unobserved cases separately.

## 11. Delivery

First qualify the missing-receipt case against both backends, then combine revision changes with restart, handoff and folding.
Follow [Verify Tree](verify-tree-v0.md). Logical depth L0–L4 and beyond is independent of delivery tier.
Publish contracts, Lean proofs, TypeScript comparisons and minimal synthetic counterexamples.
Keep dense journeys in `L2_private_deep`, independent holdouts in `L3_private_eval` and raw private traces out of Git.
Report unmounted packs as skipped.

Register leaves only in [Verify Tree](verify-tree-v0.md). Section 5 specifies four observations per command. Verify those independently of the execution phases of Turn settlement.

## 12. Legacy upgrade and cutover criteria

On the first authoritative open, activation or load of a legacy Goal, the TypeScript
store must fill only missing `goal_instance_id` and `lifetime` fields in one write
transaction. Derive the initial identity from durable provenance. Reopening must
return the same pair. Historical reads stay read-only. Reject writes on ambiguous
provenance. Recreating a deleted name must advance the retained generation.

Both File and SQLite must compare the pair atomically with the ledger commit.
A stale writer must leave no business record. Test concurrent first loads,
same-name recreation, mixed-version readback and rollback before cutover.
An isolated prototype cannot qualify production migration.

# RFC: Measured Spend Admission (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Owners:** Quota and usage-ledger maintainers
- **Created / last normative revision:** 2026-12-05
- **Implementation baseline:** `14a63ddb0`
- **Language mirror:** [中文版](measured-spend-admission-v0.zh-CN.md) is the semantic mirror.
- **Related contracts:** [roadmap](loopx-overall-roadmap-v0.md), [quota](../../quota-allocation.md), [automatic execution admission](automatic-execution-admission-v0.md), [per-goal usage/token/cost](goal-usage-token-cost-v0.md), [usage summary](../../status-data-contract.md#usage-summary), [architecture convergence P1-2](https://github.com/loopx-project/loopx/issues/9852)

Sections 1–12 are the design and acceptance contract. Appendices are
non-normative. Accepting this RFC does not approve a default change, a second
ledger, or any paid execution.

## 1. Decision summary

Give the existing quota admission boundary an optional **measured-spend
ceiling** expressed in tokens or USD over a rolling window. When a ceiling is
configured, a controlled new launch must prove that observed spend plus the
launch's bounded worst case stays within the ceiling; otherwise admission is
denied with a typed reason. The measurement is read from the existing
`run_usage_v0` rows through the existing usage read model. No second usage
ledger, pricing service, or provider-specific admission owner is added.

Decisions:

1. One policy owner (quota) stores ceilings; one measurement owner (the usage
   read model over run history) supplies observed spend. Admission reads both
   under the same lock it already uses for interval policy and slot accounting.
2. A ceiling is only claimed as *hard* when the launch presents an
   executable, same-unit upper bound for that specific launch: a
   provider-enforced token budget, or an equivalent host-managed stop that the
   launcher applies and reads back. The bound belongs to the Host launcher of
   this exact Turn: the launcher writes it into the Turn's Host request and the
   Host result must echo the readback id LoopX derived for that Turn, or the
   result is rejected. The selected Host must also ship, beside its launcher,
   a capability declaration bound to this exact command; that declaration is
   checked before any reservation or Host launch, and an operator command line
   cannot supply it or raise the amount above its declared unit ceiling. An
   operator estimate is not a bound; soft mode keeps it as an advisory figure,
   while a hard ceiling admits no launch without the launcher's executable
   bound and denies with `spend_launch_bound_unavailable`.
3. Unmeasured or corrupt spend is not zero. If a ceiling is configured and
   observed spend cannot be proven, admission denies with
   `spend_measurement_unreadable` (partial token history denies with
   `spend_measurement_incomplete`). Only a soft scope may record
   `unknown_spend: "admit_with_warning"` to admit with a visible warning; hard
   mode never honors that override, because a bound on the next launch says
   nothing about spend that was never measured.
4. USD ceilings require an observed `cost_usd`. Where a provider does not
   report cost, a USD ceiling denies with `spend_price_unknown`; it never
   assumes zero and never substitutes an operator-retrofitted price.
5. An outstanding reservation is not observed spend, but it occupies
   headroom until authoritative terminal evidence. Window rollover ages out
   settled spend only; it never frees a reservation that may still spend.
6. No ceiling configured means byte-identical behavior to today, on File and
   SQLite providers.

This RFC does not approve provider-side hard caps enforced after the model
starts, a per-tool meter, a billing system, a new daemon, or replacing slot
accounting. Those remain open.

## 2. Problem and motivation

Quota today meters integer slots. An original Turn settles exactly one slot
regardless of whether it burned two thousand or thirty million tokens; a failed, timed-out or silently-skipped turn can book no
slot at all. An always-on Goal that keeps retrying therefore has no owner-set
money or token stop. The only brakes are a human, a compute share, or the
provider account running dry.

This is the gap the repository's own architecture roadmap records as P1-2:
`quota/` "only deducts integer slots" and "does not meter tokens or money at
all". It is amplified by the intended product shape — a 24/7 control plane that
wakes itself — where one runaway loop, an autocompaction retry storm or a
provider that starts billing per cached token can consume an owner's budget
before any human sees the status page.

The data needed to close this already exists. [`run_usage_v0`](../../status-data-contract.md#usage-summary)
captures input, output and cache tokens, duration and `cost_usd`; the usage
read model already aggregates 24h and 7d buckets. What is missing is the
decision that this measurement is allowed to *stop* work, and the contract for
how a stop is proven without introducing a second spend authority.

Concrete example: an owner asks for a research Goal to spend at most two
million tokens per day. Today the only enforceable knob is slots, so the Goal
either starves on minute accounting or runs until the human notices a large
bill. With this RFC the same Goal admits launches whose measured tokens plus
bounded per-turn worst case fit under two million, denies the next launch with a
typed reason, and resumes automatically when the rolling window releases
headroom.

### Invariants

- A configured ceiling never authorizes work; it only removes eligibility.
- Denial is typed, bounded, public-safe, and names the ceiling, observed spend,
  window and the launch bound that was compared.
- Observed spend is durable and replay-safe: the same run is never counted
  twice and a replayed admission returns the original decision.
- Missing measurements stay unknown; they are never coerced to zero.
- Slot accounting, interval admission, settlement and receipts keep their
  existing owners and semantics.

## 3. Scope and non-goals

### In scope

- An additive, opt-in quota policy record for token and USD ceilings, scoped to
  Goal and optionally narrowed to an agent.
- Admission-time comparison of observed spend plus bounded worst case against
  the ceiling, with a durable reservation released or finalized at settlement.
- Readback in the existing quota status/CLI projections.
- File and SQLite provider parity.

### Non-goals

- A second token or cost ledger, a pricing service, currency conversion, or
  billing-grade invoices.
- Mid-turn enforcement after the model starts. That needs provider-side hooks
  and belongs with [automatic execution admission](automatic-execution-admission-v0.md)
  and the pre-model gate work, which stays separate.
- Per-tool or per-subprocess metering.
- Replacing or redefining slot accounting, compute share, focus waits, or
  health gates.
- Cross-host distributed ceilings.

## 4. Current-system contract

Audited on `14a63ddb0`.

| Fact | Owner | Observation |
| --- | --- | --- |
| Spend unit is the slot | quota | `settlement_readback.ts` fixes `ORIGINAL_TURN_SPEND_SLOTS = 1` for an original Turn; `run_decision.ts` declares exhaustion when `spent_slots >= allowed_slots`. |
| Slots are minutes | quota docs | [`quota-allocation.md`](../../quota-allocation.md) states one slot means one minute at the default granularity and that it "does not need to count exact tokens yet"; "later versions can replace slots with real runtime, token spend, or cost". |
| Usage is captured | usage ledger | `usage_collector.py` defines `run_usage_v0`; `codex_session_usage.py` is the shipped Codex producer; cumulative snapshots become non-negative deltas bound to `source_snapshot_id`. |
| Usage is displayed only | status | `runtime_summaries.py` calls `build_usage_summary` for the `usage_summary` status field. No admission path reads tokens or cost. |
| Interval admission is separate | quota | `automatic-execution-admission-v0` owns the minimum-interval policy and explicitly lists "exact provider token caps" as a non-goal. |

So the measurement seam and the admission seam both exist, are typed, and are
currently unconnected. This RFC connects them; it does not create either.

## 5. Proposed architecture

### Ownership and authority

| Boundary | Responsibility | Does not establish |
| --- | --- | --- |
| Quota policy store | Ceiling amounts, scope, window, unknown-spend policy, revision | Observed spend |
| Usage read model (run history) | Observed tokens/cost over the window | Permission or admission |
| Quota admission | Pure decision: observed + bound vs ceiling | Actual spend or success |
| Reservation record | Headroom held for one admitted launch | Spend until finalized |
| Settlement | Finalizes reservation against the usage row | A second measurement |

The quota owner keeps its existing atomic file mutation and cross-runtime
locking; the ceiling record is additive to the same store used for interval
policy. The usage read model stays where it is. Admission is one pure function
plus one durable write, so File and SQLite providers share the decision.

### State model and schema

Policy record (`spend_ceiling_v0`), additive:

- `schema_version`, `revision`
- `scope`: `goal_id` and optional `agent_id`
- `unit`: `"tokens"` or `"usd"`
- `window`: `"24h"` or `"7d"` — the two windows the usage read model already
  aggregates; no new aggregation is introduced
- `amount`: positive integer for tokens, positive decimal for USD
- `mode`: `"hard"` or `"soft"`, required at configure. `"hard"` requires the
  launch to present a same-unit executable bound; `"soft"` never claims to stop
  a running launch
- `worst_case_tokens_per_turn`: soft-mode reservation estimate and reporting
  input only; it never satisfies the hard-bound requirement
- `unknown_spend`: `"deny"` (default) or `"admit_with_warning"`. This choice
  applies to soft mode only. Hard mode always denies unreadable or partial
  measurement (`spend_measurement_unreadable` or
  `spend_measurement_incomplete`), regardless of this field.
- `owner_reference`, `created_at`

Admission record:

- `request_id`, `scope`, `decision` (`admit`, `deny`, `replay`), `reason_code`
- `mode`
- `observed`: `{tokens?, cost_usd?, coverage}`
- `ceiling`, `headroom_before`
- `launch_bound`: `{unit, amount, source, readback_id}` when admitted in hard
  mode; `unit` must equal the ceiling unit and `amount` is the executable bound
  for this one launch
- `reservation`: `{amount, state}` where state is `reserved`, `settled`,
  `released` or `breached`
- `created_at`, `terminal_evidence_at` only when a state change is proven

Absent optional fields mean unknown, never zero. Corrupt records fail closed.
Reductions are not implicit: raising a ceiling is a normal configure; lowering
one below current observed spend requires explicit owner authorization, mirroring
the interval-policy reduction rule.

### Command or event lifecycle

1. **Preview** — compute observed spend, headroom, bound and the resulting
   decision without writing.
2. **Admit** — write the reservation under the existing quota lock; return the
   typed decision and remaining headroom.
3. **Launch** — the existing turn path starts; admission grants no other
   authority.
4. **Settle** — the usage row is appended (or confirmed absent) and the
   reservation converts to observed spend. Settlement remains the single
   commit point for the measurement.
5. **Release** — only authoritative terminal evidence releases a reservation:
   the host proves the launch never started, or proves it can no longer spend,
   or settlement books its usage. Time alone is not evidence. An operator
   release requires an explicit cannot-spend attestation and is recorded in the
   decision log; an ambiguous launch keeps its reservation indefinitely.
6. **Replay** — the same `request_id` returns the original decision without
   writing or double-counting. A replay must repeat the first admission's
   launch binding: the same unit, amount and readback id. A larger or otherwise
   different binding is denied before the Host starts, and the original
   reservation stays as it was. Only a replay whose reservation is still
   reserved may launch again; a settled, released or breached reservation is
   returned as history and refuses another launch. One reservation authorizes
   one Host launch: the quota owner hands out that permit atomically before the
   launch, and a replay whose permit was already issued is refused with
   `spend_launch_already_issued` while the hold stays reserved until settlement
   or release evidence. Before handing out the permit, the quota owner re-reads
   the current applicable rules under the same lock and compares their scope
   set, revisions, windows, units, amounts and modes with the snapshot saved by
   the original admission. Any change refuses the launch with
   `spend_launch_policy_changed` while replay still returns the original
   admission receipt; a historical pending hold with no policy snapshot is
   refused the same way.

Window rollover ages out settled spend only. A reservation attached to an
in-flight or unknown launch continues to consume headroom across windows until
terminal evidence arrives; otherwise a launch admitted near a boundary could
spend in the old window while a fresh launch consumes the same headroom in the
new one. A late settlement books its usage under the run's own timestamp, so
already-incurred spend is never double-counted and never silently dropped.

Hard mode also requires complete evidence of prior spend. An unknown or partial
measurement is not a zero, and an `admit_with_warning` policy cannot turn it into
one. At settlement, actual usage above the
recorded `launch_bound` records `spend_reservation_breach`, recomputes headroom
from the actual amount, and disqualifies the launcher profile that applied the
bound for hard mode in that unit until an owner requalifies it. The profile is an
opaque digest of the resolved launcher path, so the record keeps the affected
executable's identity without storing a local path. It keeps the breached
reservation id, run id, bound, actual amount and timestamp, and is re-checked
under the state lock before a pending permit dispatches, so a permit admitted
before the breach cannot start a Host afterward. A hard bound that carries no
launcher profile is rejected while any requalification-pending breach exists in
its unit, so an older client cannot bypass the disqualification. A bound that
cannot be checked after the launch is not executable and is rejected at admission.

### Provider or extension contract

A host profile declares its hard-bound capability per unit (`tokens`, `usd`),
the launcher path that applies the bound, and the readback that proves it was
applied; it also declares whether it reports `cost_usd`. A host without a
hard-bound capability in the ceiling's unit is admissible only in soft mode.
Providers that do not report cost are supported for token ceilings, not USD
ceilings. Historical cost is not a dollar bound for the next launch: a USD hard
ceiling requires a host-enforced dollar or token-price bound, otherwise it
denies. The declaration is data, not a policy exception: a host cannot relax a
ceiling by claiming inability.

The M1 declaration is a `loopx_host_bound_capability_v0` JSON file that ships
beside the launcher as `<launcher>.loopx-host-bound.json`. It names the resolved
launcher path, the digest of the exact argv it covers, one bounded
`{unit, max_amount}` entry per unit it can enforce, and the
`spend_launch_bound_readback` field it echoes. LoopX derives the path from the
launcher it is about to spawn and never accepts an operator-supplied path. A
missing, unreadable, mistyped, differently-bound or unit-exceeding declaration
denies the hard launch before admission, with no reservation and no Host start;
an ordinary adapter that merely accepts the request protocol therefore cannot
claim hard mode. The admitted bound carries an opaque `launcher_profile:
{id, unit}` so settlement and the next admission attribute the same executable.

## 6. Alternatives and design choices

| Alternative | Why not |
| --- | --- |
| Per-turn token budget only | Bounds one launch but not the aggregate; a retry loop still drains the window. It complements this RFC but cannot replace it. |
| New billing ledger fed by adapters | Creates a second authority for spend, risks double counting with `run_usage_v0`, and needs its own replay, corruption and migration contracts. |
| Mid-turn hard kill | Needs provider hooks and pre-model enforcement; promising it here would overstate what LoopX can enforce today. |
| Advisory warning only | Does not stop an autonomous loop overnight, which is the failure this exists for. |
| Retrofit an operator price table | Invents numbers the provider did not report; violates the "unknown stays unknown" contract in the usage read model. |

The chosen design reuses the shipped measurement row and the shipped admission
owner, which keeps one commit point per fact.

## 7. Safety, privacy, and compatibility

- Default off: without a ceiling record, admission and settlement behave as
  they do today on both providers.
- The decision artifact contains aggregate counters only — no prompts,
  completions, tool output or provider payloads.
- Hard-mode denial is fail-closed for unreadable or partial measurement,
  malformed policy and USD ceilings without observed cost. Only a soft-mode
  scope may explicitly choose `admit_with_warning`.
- Mixed versions: older readers ignore the additive record and keep slot
  behavior, which is the documented default; the new admission path is
  inert on a store with no ceiling record.
- Lowering a ceiling below observed spend requires explicit authorization so a
  shared or automated caller cannot silently strand a Goal.

## 8. Migration and rollback

Admission is purely additive: create or disable a scope's ceiling rule. A
disabled rule stops new admission but does not erase reservations that may still
represent spend.

- **Admission:** preview on the target provider, then write the record. No
  schema migration and no rewrite of run history.
- **Rollback:** disable the scope by removing its rule. Keep the reservation
  store while any reservation is outstanding; disablement, re-enablement and
  window rollover do not release it. Release only under the terminal-evidence
  rules above, and delete the record only after no reservation can still spend.
  No usage rows are removed.
- **Downgrade:** an older binary ignores the record and continues slot-only
  behavior; the RFC documents this as a conscious compatibility choice.

## 9. Validation and acceptance

| ID | Claim | Test or evidence | Required result | Boundary |
| --- | --- | --- | --- | --- |
| PARITY | Unconfigured parity | Existing quota/settlement suites plus a File and SQLite fixture with no ceiling | Identical decisions, state bytes and receipts | Does not prove performance |
| STOP-NEXT | Token ceiling stops the next launch | Two readable turns under a 24h token ceiling, then a third preview | Third decision is `deny` with `spend_ceiling_exceeded`, remaining headroom reported | Uses synthetic usage rows |
| CONCURRENCY | Reservation prevents concurrent overshoot | Two concurrent admissions against one remaining bound | Exactly one admits; the other denies or replays | Single host |
| UNREADABLE | Unknown measurement fails closed | A corrupt `run_usage_v0` row inside the window | `deny` with `spend_measurement_unreadable`; no state write beyond the decision record | Does not cover provider-side loss |
| HARD-WARNING | Hard mode ignores the warning override | A hard scope with `admit_with_warning`, unreadable history and a valid launch bound | `deny` with `spend_measurement_unreadable`; partial token history denies with `spend_measurement_incomplete` | Uses synthetic usage rows |
| HARD-BOUND | Hard mode requires an executable bound | Hard scope whose launcher presents only a configured estimate; the same scope with an ordinary adapter that ships no capability declaration; a declared launcher that applies a per-Turn bound without echoing its readback id | Operator estimate alone denies with `spend_launch_bound_unavailable` and the Host never starts; an ordinary adapter without the declaration denies before admission with zero reservation and no Host start, while a declaration for another command, another unit or a smaller ceiling denies the same way; an applied bound is admitted only when the exact Host request carries it and the Host result reads it back; a rejected echo, a crashed result, a truncated result or no result keeps the hold reserved even when a usage row already landed; soft mode with the same estimate previews as advisory | Uses a synthetic declared launcher and Host on File and SQLite |
| BREACH | Bound breach is detected | Admit with a 60-token bound, settle 75 tokens of usage, then admit a new Turn with the same launcher | `spend_reservation_breach` recorded; headroom recomputed from 75; the launcher profile is disqualified for hard tokens until owner requalification; the new Turn denies with `spend_launch_launcher_unqualified`; a pending permit cannot dispatch after the breach | Synthetic usage row and declared launcher on File and SQLite |
| IN-FLIGHT | In-flight reservation survives window rollover | Reserve 60 of 100, advance the window, request a second launch | Second launch denies; the reservation still occupies headroom | Clock is trusted |
| ROLLBACK | Rollback preserves in-flight headroom | Reserve 60 of 100, disable and re-enable after the window rolls, then request another 60 | Second launch still denies until terminal evidence releases the first reservation | Clock and policy revision are trusted |
| LATE-SETTLE | Late settlement is not double counted | Settle the in-flight launch after the rollover | Usage booked once under the run timestamp; reservation becomes `settled` | — |
| USD-COST | USD ceiling requires observed cost | Scope with `unit = "usd"` and a provider that omits `cost_usd` | `deny` with `spend_price_unknown` | Codex cost coverage only |
| ROLLOVER | Window rollover restores headroom | Advance the clock past `window` | Prior spend stops counting; the launch admits | Clock is trusted |
| REPLAY | Replay is idempotent | Repeat one admit with the same `request_id` | Same decision, no second reservation, no extra spend event | — |
| SOFT-WARNING | Explicit override is visible | Soft scope with `admit_with_warning` and unreadable spend | Admits and the warning appears in the typed result | Not a default; hard mode still denies |

All rows must pass on File and SQLite with real CLI entrypoints, not mocks.

## 10. Operational contract

- `loopx quota status` gains a `spend_ceiling` block: configured ceiling,
  observed spend, headroom, window, coverage and the last denial reason.
- Typed reason codes: `spend_ceiling_exceeded`,
  `spend_measurement_unreadable`, `spend_price_unknown`,
  `spend_launch_bound_unit_mismatch`, `spend_launch_bound_unavailable`,
  `spend_launch_already_issued`, `spend_launch_policy_changed`,
  `spend_launch_launcher_unqualified`, `spend_reservation_terminal`,
  `spend_reservation_breach`, `spend_ceiling_conflict`.
- Operator actions: configure, preview, read, release a reservation with a
  recorded cannot-spend attestation, and requalify a launcher after an owner
  revalidates it with a reference and evidence. No action releases a reservation
  by age.
- Denials are idempotent and visible in the existing decision projection so
  the next wake does not retry blindly into the same wall.
- A measured breach removes the launcher from hard eligibility; the read
  projection's `unqualified_launchers` lists the profile, unit and breach until
  an owner requalifies it.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 | Policy record, preview and status readback; no admission effect | RFC accepted | Additive schema and CLI readback tests on both providers | Disable scope; delete only with no outstanding reservation |
| M1 | Token ceiling admission for the managed turn, hard mode only with a provider-enforced bound and settlement check | M0 | `PARITY`, `STOP-NEXT`, `CONCURRENCY`, `UNREADABLE`, `SOFT-WARNING`, `HARD-WARNING`, `HARD-BOUND`, `BREACH`, `IN-FLIGHT`, `ROLLBACK`, `LATE-SETTLE`, `ROLLOVER`, `REPLAY` | Disable scope |
| M2 | USD ceiling where cost is observed and a USD or token-price bound is enforceable | M1 | `PARITY`, `STOP-NEXT`, `CONCURRENCY`, `UNREADABLE`, `HARD-WARNING`, `HARD-BOUND`, `BREACH`, `USD-COST`, `ROLLBACK`, `LATE-SETTLE`, `ROLLOVER`, `REPLAY` | Disable scope |
| M3 | Host profile declarations and stale-reservation recovery | M1 | `CONCURRENCY`, `IN-FLIGHT`, `ROLLBACK`, `LATE-SETTLE` | Disable scope; delete only with no outstanding reservation |

Promotion beyond M0 requires a default-off parity run and maintainer approval;
accepting this RFC does not authorize a default.

## 12. Open decisions

1. **Reservation release evidence.** Options: host terminal proof; an
   operator cannot-spend attestation; a bounded TTL with automatic release.
   Recommendation: host terminal proof plus audited operator attestation, with
   no time-based release, because a released in-flight reservation can overshoot
   the ceiling. A TTL could reopen only with evidence that a host cannot ever
   prove termination.
2. **Where `worst_case_tokens_per_turn` lives.** Options: per scope, per host
   profile, or both with scope winning. Recommendation: host profile default
   that the scope may lower. Requires the M3 host survey.
3. **Whether agent-scoped ceilings inherit from Goal.** Recommendation: yes,
   with the effective ceiling being the minimum, consistent with interval
   policy. Awaiting the settings-surface design.
4. **Cost coverage gap.** Recommendation: keep USD ceilings opt-in until a
   provider reports cost on the main path; do not backfill prices.

---

## Appendix A: Execution ledger (non-normative)

No measured slices yet. Dated entries will live in
[`ledger/measured-spend-admission-v0/`](ledger/README.md).

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Sections changed |
| --- | --- | --- | --- | --- |
| 2026-12-05 | Propose measured-spend ceilings on the existing admission and usage seams | RFC author, pending maintainer review | Separate billing ledger; per-turn budget only | 1–12 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline | Artifact or command | Result |
| --- | --- | --- | --- | --- |
| E1 | Admission uses slots only | `14a63ddb0` | `loopx/control_plane/quota/settlement_readback.ts`, `run_decision.ts` | verified |
| E2 | Usage capture is shipped and displayed only | `14a63ddb0` | `usage_collector.py`, `runtime_summaries.py` | verified |
| E3 | Interval RFC excludes token caps | `14a63ddb0` | `automatic-execution-admission-v0.md` §3 | verified |
| E4 | Roadmap records the gap as P1-2 | #9852 | issue body | verified |

## Appendix D: Rejected or superseded alternatives

The rejected alternatives in §6 are recorded there because each still
constrains the design. A billing-ledger approach could reopen if the usage
ledger ever stops being the single measurement source.

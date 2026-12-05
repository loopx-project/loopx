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
2. A ceiling is only claimed as *hard* when the launch carries a bounded
   per-turn spend. Hosts that can enforce a token bound (provider
   `tokenBudget` or equivalent) may admit with a reservation equal to that
   bound. A launch with no bound is denied under a hard ceiling.
3. Unmeasured or corrupt spend is not zero. If a ceiling is configured and
   observed spend cannot be proven, admission denies with
   `spend_measurement_unreadable` unless the scope explicitly records
   `unknown_spend: "admit_with_warning"`.
4. USD ceilings require an observed `cost_usd`. Where a provider does not
   report cost, a USD ceiling denies with `spend_price_unknown`; it never
   assumes zero and never substitutes an operator-retrofitted price.
5. No ceiling configured means byte-identical behavior to today, on File and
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
- `worst_case_tokens_per_turn`: required when `unit = "tokens"` and the host
  cannot present a provider-enforced bound; it is the reservation size
- `unknown_spend`: `"deny"` (default) or `"admit_with_warning"`
- `owner_reference`, `created_at`

Admission record:

- `request_id`, `scope`, `decision` (`admit`, `deny`, `replay`), `reason_code`
- `observed`: `{tokens?, cost_usd?, coverage}`
- `ceiling`, `headroom_before`, `reservation`
- `created_at`, `expires_at` (window rollover or explicit release)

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
5. **Release** — a launch that provably never started releases its reservation;
   an ambiguous launch keeps it (conservative), and an operator can release a
   stale reservation explicitly.
6. **Replay** — the same `request_id` returns the original decision without
   writing or double-counting.

Window rollover releases headroom for spend that falls out of the window. The
rolling-window note already documented for slots applies unchanged: visible
totals may fall without undoing a past settlement.

### Provider or extension contract

A host profile declares whether it can present a provider-enforced per-turn
token bound and whether it reports `cost_usd`. Hosts that cannot present a
bound are admissible only when the scope configures
`worst_case_tokens_per_turn`. Providers that do not report cost are supported
for token ceilings, not USD ceilings. The declaration is data, not a policy
exception: a host cannot relax a ceiling by claiming inability.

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
- Denial is fail-closed for unreadable measurement, malformed policy and USD
  ceilings without observed cost; the only fail-open path is an explicit
  per-scope `admit_with_warning`.
- Mixed versions: older readers ignore the additive record and keep slot
  behavior, which is the documented default; the new admission path is
  inert on a store with no ceiling record.
- Lowering a ceiling below observed spend requires explicit authorization so a
  shared or automated caller cannot silently strand a Goal.

## 8. Migration and rollback

Admission is purely additive: create or delete a scope's ceiling record.

- **Admission:** preview on the target provider, then write the record. No
  schema migration and no rewrite of run history.
- **Rollback:** delete the scope's ceiling record; in-flight reservations are
  released explicitly or expire at window rollover. No usage rows are removed.
- **Downgrade:** an older binary ignores the record and continues slot-only
  behavior; the RFC documents this as a conscious compatibility choice.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary |
| --- | --- | --- | --- |
| Unconfigured parity | Existing quota/settlement suites plus a File and SQLite fixture with no ceiling | Identical decisions, state bytes and receipts | Does not prove performance |
| Token ceiling stops the next launch | Two readable turns under a 24h token ceiling, then a third preview | Third decision is `deny` with `spend_ceiling_exceeded`, remaining headroom reported | Uses synthetic usage rows |
| Reservation prevents concurrent overshoot | Two concurrent admissions against one remaining bound | Exactly one admits; the other denies or replays | Single host |
| Unknown measurement fails closed | A corrupt `run_usage_v0` row inside the window | `deny` with `spend_measurement_unreadable`; no state write beyond the decision record | Does not cover provider-side loss |
| USD ceiling requires observed cost | Scope with `unit = "usd"` and a provider that omits `cost_usd` | `deny` with `spend_price_unknown` | Codex cost coverage only |
| Window rollover restores headroom | Advance the clock past `window` | Prior spend stops counting; the launch admits | Clock is trusted |
| Replay is idempotent | Repeat one admit with the same `request_id` | Same decision, no second reservation, no extra spend event | — |
| Explicit override is visible | Scope with `admit_with_warning` and unreadable spend | Admits and the warning appears in the typed result | Not a default |

All rows must pass on File and SQLite with real CLI entrypoints, not mocks.

## 10. Operational contract

- `loopx quota status` gains a `spend_ceiling` block: configured ceiling,
  observed spend, headroom, window, coverage and the last denial reason.
- Typed reason codes: `spend_ceiling_exceeded`,
  `spend_measurement_unreadable`, `spend_price_unknown`,
  `spend_ceiling_conflict`, `spend_reservation_stale`.
- Operator actions: configure, preview, read, release a stale reservation.
- Denials are idempotent and visible in the existing decision projection so
  the next wake does not retry blindly into the same wall.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 | Policy record, preview and status readback; no admission effect | RFC accepted | Additive schema and CLI readback tests on both providers | Delete record |
| M1 | Token ceiling admission for the managed turn with a provider-enforced or configured bound | M0 | Rows 1–4, 6–8 | Disable scope |
| M2 | USD ceiling where cost is observed | M1 | Rows 1, 4, 5 | Disable scope |
| M3 | Host profile declarations and stale-reservation recovery | M1 | Concurrency and recovery rows | Delete record |

Promotion beyond M0 requires a default-off parity run and maintainer approval;
accepting this RFC does not authorize a default.

## 12. Open decisions

1. **Reservation TTL owner.** Options: window rollover only; a fixed TTL with
   explicit release; host-provided start proof. Recommendation: window rollover
   plus explicit release, with host start proof as a later refinement. Needs a
   real ambiguous-launch incident to settle.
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

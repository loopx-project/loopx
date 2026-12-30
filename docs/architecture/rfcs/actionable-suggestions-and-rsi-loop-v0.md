# RFC: Actionable Suggestions and Trajectory-Driven Self-Improvement Loop (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX Maintainers
- **Created:** 2026-12-27
- **Last normative revision:** 2026-12-27
- **Implementation baseline:** `76ca8af63f`
- **Related contracts:** [Dreaming Exploration Lane](../../product/roadmaps/dreaming-exploration-lane.md), [Intelligent Review and Dynamic Presentation Surfaces v0](intelligent-review-presentation-surfaces-v0.md), [RSI-Harness Adoption Assessment v0](../../research/agent-workflow-audits/rsi-harness-adoption-v0.zh-CN.md), [TypeScript Control-Plane Migration v0](typescript-control-plane-migration-v0.md)
- **Language mirror:** [中文版](actionable-suggestions-and-rsi-loop-v0.zh-CN.md) (semantic mirror)

## Document map and maintenance contract

This document and its Chinese counterpart ([中文版](actionable-suggestions-and-rsi-loop-v0.zh-CN.md))
are semantic mirrors; keep both synchronized whenever normative sections change.

- Sections 1–9 are the durable design and acceptance contract.
- Section 10 is the normative delivery plan.
- Section 11 records open decisions; proposed defaults do not grant approval.
- Delivery maturity is `Proposal`: no runtime behavior, schema, or default changes until implementation slices pass independent verification and maintainer review.

---

## 1. Decision summary

1. **Sidecar proposal queue, not a new Goal lifecycle stage.** LoopX Core owns a typed, persistent per-Goal `SuggestionProposal` queue and a companion suppression memory (`dismissed` patterns) without adding a new mandatory stage to the Goal lifecycle state machine.
2. **Unified multi-source intake including endogenous trajectory mining.** External signals (community feedback, metrics, acceptance gaps, open-source teardowns, registered authority docs) and endogenous recursive self-improvement (RSI) signals (offline, local-only mining of repeated manual user patterns and friction/error spikes) compile into the same proposal contract.
3. **Root-cause and visible draft required.** Every surfaced proposal must go beyond a raw link or symptom summary: it carries an audited root cause, a bounded concrete draft (visual before/after or component preview for UI work; change blueprint and verification plan for engineering work), and explicit falsification criteria.
4. **Explicit authority cut with one-click adoption.** Background exploration is strictly read-only and emits proposals only. Execution authority transfers only when the owner explicitly invokes `adopt`, which atomically creates a canonical LoopX Todo and returns readback state; `defer` retains the item; `dismiss` records a suppression entry so equivalent low-value noise is filtered in subsequent cycles.
5. **Visual-first presentation and falsifiable 7-day Reflect verification.** Workbench AUI projects at most 3–5 high-signal proposals per cycle using visual-first draft cards (graphic preview + single-line root cause + one-click start; full details inside a single-layer sheet). Effectiveness is evaluated against real post-delivery trajectory telemetry rather than qualitative summaries.

## 2. Problem and motivation

Long-running Goals accumulate two distinct categories of improvement opportunities:

- **Endogenous friction and repeated manual patterns:** Users repeatedly nudge Agents for the same missing capability (checking whether a running process matches the latest build, relaying PR review comments between sessions, reporting recurring UI crowding or self-inflicted recovery modals). High frequency of these turns does **not** mean the user enjoys those conversations—it signals compensatory manual labor caused by a missing product feature or unfixed root cause.
- **Exogenous inspiration and signals:** Community discussions, metric regressions, acceptance gaps, and relevant open-source mechanisms regularly reveal high-leverage upgrades, but dropping raw URLs into a flat list leaves the owner to do the diagnosis, scoping, and drafting manually.

Today, these insights either evaporate in chat history or stall inside passive read-only evidence lists. Owners lack a governed, visual, low-friction bridge that turns verified observations into reviewable drafts they can launch in one click—while strictly preventing autonomous background processes from silently mutating code or flooding the workspace with noise.

### Invariants

1. **Read-only exploration cannot execute.** Signal collection, trajectory mining, root-cause probing, and draft generation never mutate tracked repository files, push commits, merge PRs, or create active execution Todos without an explicit owner `adopt` action.
2. **Single canonical execution path.** Adopting a proposal always writes a canonical LoopX Todo through the existing control-plane owner; Suggestions never introduce a parallel task runner or duplicate state machine.
3. **Private trajectories stay local.** Raw user conversation logs and local paths remain strictly inside machine-private storage; only redacted, structured proposal summaries may enter shared views or public repositories.
4. **Bounded attention budget.** Each review cycle surfaces at most 3–5 active proposals per Goal. When no proposal clears the root-cause and draft bar, the surface stays quiet.
5. **Suppression actually suppresses.** Dismissed proposals write a normalized fingerprint to suppression memory; future mining runs must skip matching fingerprints unless materially new severity/evidence crosses a re-open threshold.
6. **Subtractive preference.** Proposals prioritize eliminating root causes and building durable controls/tests over appending new prompt rules (`fix root cause > productize capability > add automated check > add prompt/lesson`).

## 3. Scope and non-goals

### In scope

- TypeScript-first Core contract for `SuggestionProposal`, `SuggestionDraft`, and `SuggestionSuppression` under `loopx/control_plane/`.
- Idempotent `adopt`, `defer`, and `dismiss` operations with canonical Todo linkage and readback receipts.
- Read-only source adapter interface supporting both external signals and local endogenous trajectory friction mining.
- Visual-first, bounded AUI presentation contract for Workbench desktop and 390px narrow viewports.
- 7-day post-adoption Reflect measurement model and falsification thresholds.

### Non-goals

- Adding a mandatory `suggestion` state to the Goal lifecycle state machine.
- Automatically writing code, opening PRs, or merging changes without explicit owner `adopt`.
- Turning raw private chat history into shared fixtures, public telemetry, or cross-user memory.
- Replacing existing `VerifyTree`, `GoalAcceptance`, or `steward_monitor_presets` owners.

## 4. Current-system contract

Audited on implementation baseline `76ca8af63f`:

- **LoopX Core (`loopx/control_plane/`):** Owns canonical Goals, Todos (`user` / `agent` / `continuous_monitor`), authority gates, and the design roadmap for a governed read-only [Dreaming Exploration Lane](../../product/roadmaps/dreaming-exploration-lane.md). Core currently has **no** persistent `SuggestionProposal` entity, no suppression store, and no `adopt` / `dismiss` transitions. The existing [Dreaming decision path](../../../loopx/dreaming.py) already resolves recorded proposals and promotes approvals via `add_goal_todo`, recording `promoted_todo_id`.
- **Workbench Daemon (`apps/workbench/packages/daemon/src/product-loops.ts`):** Maintains a single ephemeral `cycle.suggestion` (`title`, `hypothesis`, `expectedImpact`, `findings`, `sources`) and `ingestSignal()` scoped to legacy `ProductLoop` records rather than canonical Core Goals.
- **Workbench Web AUI (`apps/workbench/packages/web/`):** Renders read-only evidence cards with source category and evidence level metadata, without embedded UI/engineering drafts, root-cause structure, or one-click Todo adoption.

## 5. Proposed architecture

### Ownership and authority

- **Queue adapter:** `loopx/control_plane/work_items/suggestions.ts` validates, deduplicates, filters suppression and caps active cards at five per Goal. It projects decisions from the shared Core owner below.
- **Storage boundary:** Proposals and suppression records persist alongside Goal control-plane state through the active state provider (File / SQLite / PostgreSQL) without inventing a separate Workbench-only database of record.
- **Forbidden alternate authorities:** Workbench Daemon and Web AUI act strictly as typed projection and action-forwarding layers; neither may fabricate adoption success before Core readback confirms the created `todo_id`.

### State model and schema

```ts
export type SuggestionSourceKind =
  | "trajectory_friction"   // Endogenous RSI: repeated manual patterns & friction spikes
  | "community"             // Community / channel feedback
  | "metric"                // Telemetry or latency/error regression
  | "oss_teardown"          // Relevant open-source mechanism analysis
  | "doc_registry"          // Registered authority source update
  | "acceptance";           // Unmet acceptance or verification gap

export type SuggestionTargetLayer =
  | "root_cause_fix"
  | "product_capability"
  | "automated_check"
  | "lesson_or_rule";

export type SuggestionStatus = "open" | "deferred" | "adopted" | "dismissed";

export interface SuggestionDraft {
  kind: "visual_preview" | "artifact_draft" | "workflow_change" | "hybrid";
  /** Bounded public-safe visual artifact (structured SVG/wireframe descriptor or verified preview asset). */
  visual_preview?: {
    format: "inline_svg_safe" | "before_after_spec";
    title: string;
    payload: string;
  };
  /** Concise summary of impacted artifacts (files, docs, templates, schedules, or workflows), steps, and verification. */
  affected_artifacts: string[];
  verification_plan: string;
  falsification_criterion: string;
}

export interface SuggestionProposal {
  proposal_id: string;
  goal_id: string;
  fingerprint: string;            // Stable dedup & suppression key
  source_kind: SuggestionSourceKind;
  evidence_level: "verified" | "observed" | "community" | "teardown";
  frequency_count?: number;       // Observed occurrence count in window (with denominator in evidence_summary)
  title: string;
  problem_summary: string;
  root_cause: string;             // Required concrete diagnosis, never a symptom restatement
  proposed_solution: string;
  target_layer: SuggestionTargetLayer;
  draft: SuggestionDraft;
  status: SuggestionStatus;
  adopted_todo_id?: string | null;
  created_at: string;
  updated_at: string;
}
```

### Command and transition lifecycle

```text
[Read-Only Exploration Lane]
  External sources (community / metric / oss_teardown / doc_registry / acceptance)
  + Endogenous RSI source (local redacted trajectory pattern & friction miner)
        │
        ▼  1. Root-cause probe against repo/logs   2. Generate visual/engineering draft
        ▼  3. Filter against suppression table & cap to Top 3-5
[Core SuggestionProposal Queue (status: open)]
        │
        ▼  Projected to Workbench AUI Visual Suggestion Cards
  Owner in-place decision:
    ├─ adopt(proposal_id, idempotency_key)
    │    -> transactional write: status="adopted" + create Canonical Todo (carrying root_cause + draft)
    │    -> readback returns { proposal_id, adopted_todo_id } -> enters normal isolated worktree delivery
    ├─ defer(proposal_id)
    │    -> status="deferred" (quiet until explicitly reopened or next review window)
    └─ dismiss(proposal_id, reason?)
         -> status="dismissed" + write SuppressionEntry(fingerprint) -> future mining skips equivalent noise
```

- **Idempotency:** Repeating `adopt` with the same `idempotency_key` (or on an already `adopted` proposal) returns the existing `adopted_todo_id` without creating duplicate Todos.
- **One decision per proposal.** Before enabling adoption, route both cards and `dreaming decide` through one Core transition. Map adopt/defer/dismiss to approve/defer/reject under the same authority checks. Reuse the recorded `(goal_id, proposal_id)` across surfaces and retries, independent of request keys and suppression fingerprints. Import prior decisions and project `promoted_todo_id` as `adopted_todo_id`. Block ambiguous mappings.
- **Concurrency and recovery.** Compare the expected revision and atomically commit either approval with one uniquely keyed Todo and receipt, rejection with suppression, or deferral without promotion. Only a reopened deferral may change again. Reject stale conflicting actions. After a timeout show unconfirmed and allow only lookup or replay of the original request against that revision. Recover the committed receipt before reporting success. Disable writes on providers lacking these guarantees. Test simultaneous approvals across both surfaces, adoption racing dismissal and lost readback after commit on each provider.

### Provider and source adapter contract

Source miners implement a narrow read-only interface returning candidate observations with explicit `source_kind`, `observed_window`, `sample_denominator`, and `redacted_evidence`:

- **Local RSI miner.** Keep this read-only adapter outside Core, off by default and manually invoked after opt-in. Before reading any session, turn metadata or repository evidence, use the [scoped retrieval contract](worker-session-retrieval-v0.md) or an equivalent authorized projection. Bind caller, Goal, work unit and allowlisted sources before locating and reading. Deny missing bindings and cross-Goal access. Exclude private reasoning before classification. Never fall back to raw logs. Classify friction separately from decisions and emit redacted observations only.
- Test denied reads with zero content delivered to the classifier. Scheduling requires separate approval after isolation tests and measured cost against a declared budget.
- **External adapters (optional):** Consume community digests, metric probes, or open-source teardowns without coupling Core to any specific chat vendor or web scraper.

## 6. Alternatives and design choices

| Design question | Chosen option | Rejected alternative & rationale |
| --- | --- | --- |
| Goal lifecycle integration | Sidecar `SuggestionProposal` queue projecting into the existing `Suggestions` tab | Adding a mandatory `suggestion` phase to Goal state machine would complicate every simple task and duplicate Todo lifecycle rules. |
| Card visual density | Visual-first cards (~60% structured visual draft + 1-line root cause + one-click start; prose in single-layer sheet) | Multi-paragraph text cards create reading fatigue on both desktop and 390px mobile and bury the concrete before/after change. |
| Trajectory privacy boundary | Local-only mining with strict redaction before persisting proposal summaries | Uploading raw transcripts to shared state violates public/private safety boundaries and risks leaking credentials or personal context. |

## 7. Safety, privacy, and compatibility

- **Privilege separation:** Exploration workers run strictly read-only; no proposal may grant merge, deployment, external messaging, or live-service restart authority.
- **Redaction gate:** Before persisting any `trajectory_friction` proposal, strip absolute local paths, tokens, emails, and raw verbatim private conversations, retaining only aggregate counts (with denominator) and public-safe problem/root-cause statements.
- **Default-off parity:** When no suggestion sources are enabled, or when a Goal has zero `open` proposals, existing Goal overview, Todos, and execution workflows remain completely unchanged and visually quiet.
- **Unknown literal fail-closed:** Daemon and Web validators reject unknown `source_kind`, `target_layer`, `draft.kind`, or unsanitized markup (no raw arbitrary HTML/JS execution in AUI).

## 8. Visual-first Workbench AUI contract

To satisfy [design.md](../../development/design.md#earn-the-users-attention) and 390px mobile-first usability:

- **Default card anatomy:** Visual draft canvas (before/after comparison SVG, proportion/flow graphic, or mechanism curve, auto-adapting to Light/Dark CSS tokens) + category/frequency chip + title + single-line `Root cause` + primary `Start` (`adopt`), secondary `Full draft` (single-layer sheet), and quiet `Dismiss`.
- **On-demand detail:** Clicking the visual canvas or `Full draft` opens a single-layer sheet containing full problem/root-cause/solution context, affected file paths, verification plan, falsification criterion, and interactive before/after view toggles.
- **Responsive layout:** Desktop displays a bounded 3-card visual gallery (or compact focus stream); 390px narrow screens stack cleanly to a single column with zero horizontal overflow and single-tap action reach.

### Cross-domain examples (domain-neutral parity)

Because LoopX governs arbitrary long-horizon Goals rather than coding alone, the same `SuggestionProposal` schema and visual-first card contract serve non-engineering and engineering domains identically:

| Domain | Observed friction / signal | Diagnosed root cause | Concrete visual draft (`SuggestionDraft`) | 7-day Reflect verification |
| --- | --- | --- | --- | --- |
| **Operations / Event coordination** | Owner manually pings collaborators 9 times on deadline day asking whether artwork/licensing is ready | Cross-team dependencies are not grouped against the cutoff window, causing fragmented nudges on every minor update | Timeline diagram contrasting 9 fragmented pings vs. a single `T-4h` consolidated decision card with ready proofs | Manual status-check messages on deadline day drop to `<= 1` |
| **Research & content writing** | Weekly industry briefs get sent back an average of 3.2 rounds to add primary sources and comparison charts | Draft template lacks mandatory structured slots for source citations and visual comparisons | Side-by-side before (text wall) vs. after (embedded comparison chart + inline citation anchor) layout mockup | Review rework rounds drop from `3.2` to `<= 1` |
| **Personal productivity / Meetings** | Owner manually copies commitments from chats into tasks and discovers calendar overlaps 3 times per week | Chat commitments and calendar availability are disconnected with no weekly consolidation pass | Weekly calendar conflict map highlighting double-booked slots + pre-sorted "my actions / waiting on others" checklist draft | Weekly manual task-triage time drops by `>= 50%` and missed conflicts drop to `0` |
| **Software engineering** | Owner repeatedly asks whether the running service matches `main` or manually relays PR comments across sessions | No startup-frozen runtime revision surface and existing PR monitor presets only watch 24h stalls | Before/after Diagnostics card mockup + staggered hourly review/fix alternation diagram | Compensatory status/version turns decline monotonically from baseline |

## 9. Evaluation, Reflect verification, and falsification

Every proposal cycle is treated as a falsifiable hypothesis evaluated over the following 7–14 days:

| Metric | Definition | Target direction |
| --- | --- | --- |
| **Compensatory-turn share** | `(manual status checks + version checks + bug/UI friction turns) / total human turns` | Monotonic decrease from Goal baseline |
| **7-day friction recurrence** | Count of repeat reports for an adopted & merged friction category within 7 days | Approaches `0` |
| **Proposal adoption rate** | `adopted / (adopted + dismissed)` across surfaced Top 3–5 cards | Sustained `>= 30%` without attention spam |
| **Decision coverage** | `decided / eligible` | Always display beside adoption |
| **Subtractive ratio** | Share of adopted proposals resolved via root-cause fix / product capability vs. prompt-only additions | Majority resolved in code/product/tests |

For each Goal, source and week, count distinct surfaced proposals once at close. Eligible includes open and deferred cards. Decided counts confirmed adoptions and dismissals only. One adoption and four deferrals give 100% adoption at 20% coverage. Publish counts. A zero denominator means N/A and cannot qualify a source or count toward a threshold streak. Keep observations, owner decisions and independently verified outcomes separate. Reflect cannot replace SessionBench verification.

**Falsification / stop conditions:** If 2 consecutive weeks of mining yield `< 30%` adoption, fail to reduce compensatory-turn share, or repeatedly surface symptom-only prose instead of verified root causes, halt automatic surfacing for that source and tighten its extraction and root-cause filters before re-enabling.

## 10. Normative delivery plan

1. **Slice 1 — Core TS proposal contract (`loopx/control_plane/`):** Add `SuggestionProposal` & `SuggestionSuppression` schema, provider-neutral persistence, idempotent `adopt` (creating a Canonical Todo) / `defer` / `dismiss` commands, and unit/state-machine regression tests.
2. **Slice 2 — Workbench visual-first AUI surface (`apps/workbench/`):** Upgrade the Suggestions projection to render bounded visual-first draft cards, single-layer full-draft sheet, and fail-closed `adopt`/`dismiss` readback across 390px and 1440px Light/Dark viewports.
3. **Slice 3.** Qualify the manual adapter under §5 and report 7-day Reflect comparisons.
4. **Slice 4 — External source adapters (optional):** Connect structured open-source teardown and community digest producers into the same Core proposal contract.

## 11. Unresolved decisions

1. **Default Workbench layout:** Choose between the 3-column visual card gallery (recommended for rapid visual scanning) vs. accordion focus stream (top-1 expanded, rest collapsed to single lines).
2. **Suppression cooldown.** Decide whether to allow a new review after escalation. Proposed trigger for the same fingerprint across comparable consecutive 7-day windows is a doubling of repeat reports per human turn from a positive baseline. Counts alone or missing exposure never lift suppression. Preserve the original rejection.

## Appendix A: Execution ledger

No dated execution entries exist yet (`Delivery maturity: Proposal`). Future milestone entries will be recorded under `docs/architecture/rfcs/ledger/actionable-suggestions-and-rsi-loop-v0/`.

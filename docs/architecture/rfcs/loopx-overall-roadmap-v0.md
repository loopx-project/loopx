# LoopX Overall Roadmap v0: Product, Collaboration, Technology and Delivery

- Status: Accepted
- Supersedes / closes: none
- Scope baseline: architecture audit at 2026-09-16, `0aa6179de`; RFC inventory
  updated through 2026-10-11 against `5c62c5c03`; controller/contract refinement
  uses `08e290fb5` on 2026-10-27. Steward reproduction baseline is preserved
  separately in Section 8. The history working-set RFC inventory addition uses
  `701795db2` on 2026-11-09; goal-oriented slice selection, zero-ceremony
  progressive entry, structural moats, and selected priority/RFC boundaries are
  reconciled through 2026-11-11 against `bf8a66eb9c`, with Bitter-Lesson
  subtraction discipline and six compounding structural moats refined against
  `e235cde9c8`. On 2026-12-02, this roadmap was reconciled against `main@255aef4da`
  and the `#9852` audit (`0950cea5`) to elevate **Verify Tree-centered evolution
  & subtraction** (`#9664` design, `#9262`, `#9508`, `#9570`) and **#9852
  Architecture Convergence & Stabilization** (P0-1–P2-2, including refined
  KV-cache-first / VerifyTree-gated P1-1 Context Delivery and VerifyTree-backed
  P0-3 Two-Tier CI) as first-class portfolio pillars, without re-auditing every
  historical subsystem or promoting unmerged proposals as shipped defaults.
- Ownership: overall product outcomes, cross-domain dependencies, priorities and portfolio acceptance here; concrete rules in domain RFCs/stable protocols; execution state in canonical Todos.
- Language: [中文版](loopx-overall-roadmap-v0.zh-CN.md) is the semantic mirror.

**Local authority checkpoint (2026-10-23).** Contributor-led #6396 completed
the 2.0 normal-writer cutoff; [#7032](https://github.com/loopx-project/loopx/pull/7032)
also ended ordinary unmigrated-Goal read fallback. Reuse canonical creation and
explicit backup/migration/recovery; do not recreate the retired compatibility
path or treat these completed changes as outstanding implementation. Continue
[R5's post-merge sequence](#post-6396-delivery-plan) for applicable installed
upgrade, complete recovery/lifetime integration and remaining D2/D3 evidence.
Preserve source-pinned failures, contributor credit and the compatible 1.4.2
route. An integrated source or one working installation does not qualify every
platform, full CI, elapsed-storage evidence or long-horizon benefit.

Conversational preparation from [PR #4376](https://github.com/loopx-project/loopx/pull/4376)
is integrated under R1/GQ01 through the existing Chat draft and reviewed Goal
creation path; see the [absorption map](app-conversation-and-async-inbox-v0.md#conversational-goal-preparation-integrating-the-team-workspace-proposal).
Its separate workspace/executor is not adopted. This draft-creation entry improvement does not
close GQ01 execution/return or R2 small-team acceptance.

**S2/S12 startup diagnostic checkpoint (2026-10-04)** moved to
[`ledger/loopx-overall-roadmap-v0/2026-10-04-s2-s12-startup-diagnostic.md`](ledger/loopx-overall-roadmap-v0/2026-10-04-s2-s12-startup-diagnostic.md).
**Goal-oriented focus and progressive governance checkpoint (2026-11-11)** is recorded in
[`ledger/loopx-overall-roadmap-v0/2026-11-11-goal-oriented-focus-and-progressive-governance.md`](ledger/loopx-overall-roadmap-v0/2026-11-11-goal-oriented-focus-and-progressive-governance.md).

## 1. Overall Objective and Product Routes

LoopX aims to let people express, revise and accept complex goals in Workbench or Lark. A persistent steward coordinates long-running Agents with independent commitments across local and cloud runtimes. They can work in existing host sessions or under LoopX supervision. Single-Agent long-horizon reliability is the foundation. Multi-Agent collaboration, handoff, recovery and convergence on shared goals are core capabilities. Hundred-Agent scale is a separate system qualification.

Product success means **accepted outcomes within constraints, human attention cost and recovery capability**. Online counts, generated text, tool calls and PR counts are process signals. Models, runtimes, storage providers, IM and memory services can change; Goal/Todo/claim/lease/quota/effect and acceptance rules retain explicit, traceable single owners.

The optimization objective is **long-horizon effectiveness and efficiency**:
better independently accepted outcomes within comparable budgets, or comparable
accepted outcomes with less total cost and human attention. Reliability,
recovery and collaboration support that objective. LoopX pursues it through:

- **Structured state:** preserve accepted goals, constraints, evidence provenance,
  open questions, dependencies and decisions across compaction, restart and handoff.
- **Closed-loop feedback:** connect execution, artifact validation and permitted
  task/user feedback to the current state and next decision, retaining negative
  results, uncertainty and evidence that supports staying the course.
- **Evidence-driven replan process supervision:** inspect whether relevant
  feedback reaches the responsible Agent, informs its decision and is adopted
  in subsequent execution; then validate the resulting outcome. A justified
  continuation is valid, and a forced pivot can discard useful work.

Qualify this chain separately from storing a checkpoint, adding graph edges,
acknowledging a read or completing a replan. Compare task-native outcomes and
complete costs under aligned source, starting state, feedback, budget and
observation windows. Include model/context processing, tools, control overhead,
evaluation, recovery and human attention where measured; preserve unknown costs
and count newly processed context after a restore. Use the existing
[measurement model](long-horizon-harness-benchmark-research-program-v0.md#6-measurement-model)
and [evidence-conditioned replan studies](long-horizon-harness-benchmark-research-program-v0.md#82-evidence-stall-detection-and-semantic-replan).
These mechanisms and study hypotheses do not by themselves establish a measured
benefit, change production defaults or grant additional execution authority.

| User and work | Shortest value path | Required accepted outcome |
| --- | --- | --- |
| Individual developer/researcher | Connect a project→existing or managed Agent→continued work→interruption recovery | Reproducible installation/first useful action; visible work, artifacts, cost and next step without learning every RFC |
| Project owner/steward operator | Goal and constraints→small team→dependent artifacts→direction correction→aggregate acceptance | Understand responsibility, blockers and decisions; direct worker conversations remain available |
| Multi-project/multi-host operator | Scoped parent/child goals→local/cloud division→shared authority/budget→overall return | Peer work, isolation, fairness and recovery hold; coordination roles do not grant global administrator authority |
| Adopter with existing agent systems | L1 passive diagnostics→L2 advice→authorized L3 seams→optional L4 control plane | Prove non-interference and diagnostic value before control effects; support adoption without replacing the native runtime |
| Capability/host/provider developer | Minimal adapter→compatibility/permission checks→qualification→install/uninstall | Extensions do not copy kernel truth, off-state preserves core behavior, versions and supported capabilities are discoverable |

Product scope includes reusable engineering delivery, research, material/knowledge work and office/content workflows. First prove transfer through one engineering and one knowledge/research journey. Domain behavior belongs to capabilities/packages; scenario scoring, stages and private semantics cannot become generic kernel rules. Protected external effects, including finance, qualify through separate domain contracts and simulated adapters; a general steward gains no such execution permission.

Two adoption routes share engineering assets but qualify independently: **native LoopX long-horizon coordination** prioritizes G1/G2; **observer-first reliability diagnostics** can demonstrate value without waiting for hundred-Agent scale or a shared service. Paid deployments, enterprise offerings and hosted services remain product hypotheses, not demonstrated market fit or operating commitments.

### One Workbench, two execution modes

[Workbench](../../../apps/workbench/README.md) is the default LoopX.app workspace.
A user can follow a Goal, inspect work, handle approvals and review evidence
in one place. The [Workbench roadmap](../../product/roadmaps/digital-worker-workbench-feishu-paths.md)
tracks the remaining migration from the legacy dashboard.

| User choice | Who drives execution today | What to verify as support expands |
| --- | --- | --- |
| Attached · LoopX Quota (`attached_host`) | An explicitly bound external host keeps its session and execution loop. A plugin or heartbeat checks `loopx quota should-run`. | After a disconnect, report the original session as unavailable until verified. Reconnect without launching a second executor. |
| Managed · LoopX Turn (`managed_runtime`) | LoopX starts and supervises an authorized runtime. A [bounded Turn](../../reference/protocols/loopx-turn-v0.md) covers admission, execution, validation and settlement. | A pause must survive restart. Recover the original Turn and verify its effects before retrying. |

Both paths share Core's Goal, Todo, quota, approval and evidence records.
Test them against the same outcome and return the result to the original
conversation. Opening Workbench does not switch [session ownership](agent-session-execution-modes-v0.md).

### Heavy kernel, zero-ceremony progressive entry

LoopX keeps a strict, single-owner typed kernel (`AuthorityStore`, CAS,
`claim/lease`, `receipt`, `Turn` fences and `Stride/Yardstick` decision records)
while requiring **zero upfront governance ceremony** on external user onboarding
and routine uncontested single-Agent turns:

- **Lightweight entry:** starting work should feel like `git init`—one natural-language
  goal, silent single-owner claim/lease handling on routine uncontested tasks,
  and direct progress toward a checkable artifact without learning Goal/Todo/Turn
  vocabulary first.
- **Trigger-driven progressive disclosure:** governed controls (`Vision`
  amendments, `Quota` gates, multi-lane plans, `Yardstick/Stride` attachments and
  cross-host leases) surface **only when real triggers fire**: interruption or
  session recovery, local-to-cloud handoff, multi-Agent contention, an explicit
  owner approval gate, a multi-Turn evidence stall, or a proxy-versus-native
  yardstick reversal.
- **Control-plane tax is part of complete cost:** every control token, tool call,
  RPC round trip and human-attention prompt counts against the task's budget.
  Mandatory per-Turn schema forms, extra RPC round trips, or verbose governance
  prompts when nothing material changed degrade net long-horizon efficiency and
  must be rejected.
- **Bitter-Lesson subtraction discipline:** as frontier base models strengthen,
  reject brittle hand-written prompt micro-scheduling, speculative compatibility
  shims, and mid-trajectory dynamic prompt surgery that stronger models absorb
  natively or that induce context gravity
  ([Subtraction Gate](controller-executor-unified-contract-v0.md#subtraction-gate)).
  Invest only in verifiable deterministic invariants outside a single model
  forward pass, and retire superseded wrappers and unreferenced adapters when a
  single typed owner replaces them.

<a id="three-compounding-structural-moats"></a>

### Six compounding structural moats

As frontier base models strengthen, LoopX applies the Bitter-Lesson subtraction
discipline above—avoiding brittle hand-written prompt micro-scheduling,
prescribed tool sequences, rigid per-Turn checklists or verbose tactical
reminders that stronger models absorb natively
([Research Bitter-Lesson boundary](long-horizon-harness-benchmark-research-program-v0.md#22-bitter-lesson-boundary-raw-artifact-resets-versus-governed-control)).
Engineering and research focus concentrates on **six compounding structural
moats** outside a single model forward pass:

1. **Non-scalar Yardstick calibration (`S3/S6/S11`, `T01–T04`):**
   co-discovering `Target/Yardstick/Stride` decisions (`grow / switch / verify`)
   backed by multi-evidence, decision-local neighborhood fidelity rather than
   uncalibrated scalar proxies, and compounding verified trajectory outcomes
   into closed-loop recall and calibrated allocation
   (`current-model pilot -> calibrated estimates -> learned allocation`;
   [Joint decisions](target-yardstick-stride-decisions-v0.md)).
2. **Out-of-tree deterministic Merge, Visual, and Boundary gates (`S5/S8/S11/S12`):**
   enforcing host- and process-isolated verification outside the solver's
   write boundary—`benchmark_integrity_audit_v0` verifier/mount isolation,
   out-of-tree BYOC Domain Verifier trees (`#9570`), `VerifiedClose` Oracle
   receipts (`#9262`), public/private boundary scans, exact-head
   `loopx pr-review` and merge-readiness contracts, and populated first-screen
   visual/behavioral evidence anchored on **Verify Tree** constraints and
   `VerifiedScopeIdentity` receipts that an agent cannot rewrite, spoof, or
   self-certify in prose.
3. **Single-owner `AuthorityStore` + CAS + default-deny ACL (`S2/S3/S9`, `R4/R5/R6`):**
   anchoring Goal/Todo/effect truth in transactional event, projection and
   receipt commits with conditional revision `CAS`, exclusive `claim/lease` and
   generation fencing, explicit ambiguous-commit handling, once-only idempotent
   settlement, and default-deny audience, credential and capability ACL
   boundaries across File/SQLite/NoKV/PostgreSQL providers.
4. **Steward async inbox closure (`S1/S3/S4/S5`, `R1–R3`):**
   delivering cross-Agent delegation and original-route return via scoped
   `collaboration_brief_v0` payloads, bounded `remaining_work` projections and
   typed `resume_when` continuation predicates, keeping steward and controller
   sessions asleep until verified wake triggers fire (**zero polling loops**).
5. **Prefix-KV-cache-preserving, VerifyTree-gated context delivery (`S2/S6/S7`, `T02`):**
   maintaining a frozen Static System Prefix plus `<4KB` append-only
   `TurnDirective` and grouped `--select` (`#9763`, `#9833`/`#9843`), while
   retaining and slimming receipt-gated `KeepRaw` / `FoldToReceipt` /
   `EpochReset (Stage-then-Swap)` (`#9213`, `#9262`, `#9503`;
   [History working sets](history-working-set-context-policy-v0.md#51-one-projection-owner))
   so folding only fires on leaf `VerifiedScopeIdentity` receipts and net-positive
   token savings, avoiding mid-trajectory KV-cache thrashing and separating
   cached versus uncached input tokens.
6. **Durable state vs. ephemeral sandbox separation (`S2/S4/S10/S11`, `R5/R6`):**
   isolating persistent `AuthorityStore`, capture and quiescent checkpoint
   state—restorable at elapsed budget $t_0$ for heterogeneous local/cloud
   continuity and same-state counterfactual continuation ($\tau_B(s; a, a_0, \pi)$)
   rather than confounded observational logs—from disposable worker sandboxes
   and worktrees (`--worker turn-resume`, isolated containers, normalized patch
   delivery) so sandbox resets or failures never corrupt control authority or
   expose host credentials.

### Harness-neutral kernel and three-level harness co-design

LoopX keeps its core authority and decision substrate (`AuthorityStore`, `CAS`,
`claim/lease`, `Turn` fences, once-only `receipt` settlement, and
`Target/Yardstick/Stride` records) **harness-neutral**: the kernel must never
embed a single vendor CLI's prompt syntax, private loop driver, or transcript
layout. Because attached and managed hosts expose very different control
seams, LoopX pairs that single kernel with a **three-level harness co-design
surface** rather than forcing one generic wrapper across every environment:

| Co-design level | Target host surface | Primary optimization & boundary mechanism | Source ownership & convergence direction |
|---|---|---|---|
| **Level 1 · `BoundaryCLI`** | Boundary-isolated external CLI hosts (`codex-cli`, `claude-code`, `opencode`, `pi`, `zcode`, `kiro-cli`, `kunluncode`, skill-facade CLIs) where LoopX observes only turn boundaries | Keeps routine uncontested steps zero-ceremony (**`Quiet-Turn`**, zero per-Turn schema tax) and preserves native `KeepRaw` prefix KV-cache stability within a phase, deferring prefix rebasing and compact delta/snapshot resets to explicit quiescent **`EpochReset`** boundaries | [`loopx/host_loop_activation.py`](../../../loopx/host_loop_activation.py), [`loopx/hosts/skill_facade.py`](../../../loopx/hosts/skill_facade.py), `context_delivery.ts` ([History working sets](history-working-set-context-policy-v0.md#51-one-projection-owner)) |
| **Level 2 · `OrchestratedApp`** | Multi-unit app, IDE, IM, and `Controller–Worker` orchestrators coordinating concurrent lanes and handoffs | Enforces **`Subagent Scope`** isolation (`collaboration_brief_v0`, bounded `remaining_work`, per-worker workspace/lease fences, and async wake predicates) so long worker execution neither blocks controller/user interaction nor leaks parent prompt gravity across slices | [`controller-executor-unified-contract-v0.md`](controller-executor-unified-contract-v0.md#router-controller-worker), [`capable-manager-semantic-handoff-v0.md`](capable-manager-semantic-handoff-v0.md) |
| **Level 3 · `InTree`** | Runtime-embedded harnesses running inside or directly wired to LoopX's process transport (such as `loopx turn run-once --host dsh` for DeepSeek Harness) | Pairs receipt-gated `FoldToReceipt` / `EpochReset` queue compaction with deterministic turn-start context/artifact prefetch (**`FoldAndPrefetch`**) and typed failure-class recovery (`loopx_turn_host_failure_v0`) inside one process boundary | [`loopx/hosts/dsh/turn_host_adapter.py`](../../../loopx/hosts/dsh/turn_host_adapter.py), [`harness-selection-dsh-pi-v0.md`](harness-selection-dsh-pi-v0.md) |

To prevent host divergence from duplicating control-plane logic across
top-level packages:

- **Unified `HostHarnessCapabilities` descriptor:** every host binding declares
  a single typed `HostHarnessCapabilities` contract covering loop-driver
  ownership, native goal/automation/cron/subagent-scope primitives, `EpochReset`
  versus `FoldAndPrefetch` support, stdio/encoding requirements, and stop/pause
  fence fidelity—never claiming autonomous execution or budget enforcement a host
  cannot verify.
  V1 declares local pointer reads, session identity, captured-file delta, and
  lifecycle-hook delta independently. Branch folding, in-process span folding,
  and trajectory size observation require their own host evidence. Existing v0
  descriptors remain readable. `loopx host-mode-plan --host-identity` reports the
  registered descriptor for a known visible host alongside its operator-supplied
  readiness inputs.
- **Consolidating `loopx/*_goal_mode/` into `loopx/hosts/`:** all `9`
  top-level `loopx/*_goal_mode/` packages have now converged into `loopx/hosts/`
  (`hosts/agy`, `hosts/claude_goal_mode`, `hosts/dsh`, `hosts/kiro_cli`,
  `hosts/kunluncode_goal_mode`, `hosts/opencode`, `hosts/opencode2`,
  `hosts/pi`, `hosts/zcode_goal_mode`) under shared `HostHarnessCapabilities`
  projections per
  [the unified contract's retirement gate](controller-executor-unified-contract-v0.md#3-normative-retirement-backlog-and-ratchet-rules)
  and [`top_level_module_budget.json`](../../../tests/architecture/top_level_module_budget.json),
  retaining only the existing AGY and DSH forwarding packages for their external
  callers. Claude, KunlunCode and ZCode now require `loopx.hosts` imports and
  scripts under `loopx/hosts/`. Refresh saved Claude and KunlunCode registrations
  with their installers. The `loopx-kunluncode` command name is unchanged.
- **Funnel-gated validation:** co-design optimizations across `BoundaryCLI`,
  `OrchestratedApp`, and `InTree` remain architecture targets until verified
  through the [Four-Tier Verification Funnel](long-horizon-harness-benchmark-research-program-v0.md#55-four-tier-verification-funnel).

### Verify Tree-Centered Evolution and Subtraction

To keep architectural subtraction safe as implementation and models evolve, LoopX
uses the **Verify Tree** design ([PR #9664](https://github.com/loopx-project/loopx/pull/9664),
see the [Verify Tree RFC](verify-tree-v0.md))
as a first-class engineering pillar:

- **Four-layer Verify Tree structure:**
  1. **User Outcomes:** state the user-visible result and the tradeoff the
     project is protecting.
  2. **Constraints / Invariants:** name the owning contract, scope, triggering
     event, expected state/effect, required checks, conditional applicability,
     and performance budgets in reviewable terms.
  3. **Insights & Reproducible Counterexamples:** capture observations,
     validity conditions, counterevidence, minimal replayable traces, and
     positive controls; promote insights to required rules only through the
     owning contract's review.
  4. **Versioned Evidence:** link to source-pinned criteria, code/artifacts,
     verifier identity, scope, and run conditions, preserving prior results as
     history and re-evaluating affected consumers whenever the basis changes.
- **Four-method division of labor:**
  1. **Typecheck (exclude illegal states):** compile-time and decoder checks
     reject malformed states and incompatible wire shapes before runtime (e.g.,
     [PR #9849](https://github.com/loopx-project/loopx/pull/9849) expanding
     `tsc` coverage across TS control-plane tests from `27.4%` to `87.5%`, and
     the `#9852` P0-3 repo-wide `mypy` baseline ratchet).
  2. **TLA+ & TLC (event interleavings & conditional progress):** bounded model
     checking over irreversible commits, observed receipts, and downstream
     publication, stating availability, fairness, and enabling assumptions for
     progress claims.
  3. **Lean 4 (stable pure rules across the full input domain):** machine-checked
     proofs for pure ordering, pagination, cadence, lease, and identity rules—such
     as Steward exact-head review ordering/correlation/pagination
     ([#9546](https://github.com/loopx-project/loopx/pull/9546) merged;
     [#9548](https://github.com/loopx-project/loopx/pull/9548) open candidate
     counterexample on mixed-generation pages), periodic-report distinct cadence
     admission ([#9525](https://github.com/loopx-project/loopx/pull/9525)),
     delegated lease expiry under wall-clock rollback
     ([#9523](https://github.com/loopx-project/loopx/pull/9523)), contended
     resume Turn retention ([#9805](https://github.com/loopx-project/loopx/pull/9805)),
     and replay scoped successor identity
     ([#9813](https://github.com/loopx-project/loopx/pull/9813))—paired with
     implementation tests for the adapter layer supplying times and identities.
  4. **Real-entry replay & dual-model behavior-before-cost microbenchmarks:**
     replay minimal counterexamples through real CLI/production entrypoints and
     File/SQLite backends with fault injection, and run dual-model (Codex GPT +
     DeepSeek Ark) M1–M3 microbenchmarks ([PR #9508](https://github.com/loopx-project/loopx/pull/9508))
     where mandatory behavioral invariants on both Base and Head must pass
     before efficiency deltas are claimed.
- **Three evolutionary loops:**
  1. **Loop 1 — In-task improvement on a fixed tree:** keep the Verify Tree and
     deciding verifier fixed; use cheap checks and counterexamples to choose
     repairs, calling stronger verifiers when evidence can alter admission,
     acceptance, or continuation.
  2. **Loop 2 — Verify Tree evolution on held-out cases:** promote recurring
     edge cases or insights with a reproducible old failure, expected decision,
     and held-out controls; replay old and new rules on matched traces to catch
     missed failures and false rejections before owner approval, keeping strong
     independent checks outside the solver's write scope.
  3. **Loop 3 — Architecture rewrite & subtraction against a fixed tree:**
     freeze the Verify Tree, cases, and measurement treatment; compare
     reversible replacement and deletion slices against the baseline through real
     entrypoints—**preserve mandatory constraints first**, then judge by
     independently accepted success rate, wall-clock latency, complete token/USD
     cost, and human attention (including matched strong Stop-Hook counterfactuals).
- **Converging the five verification surfaces onto one `VerifiedScopeIdentity` receipt lineage:**
  unify verification provenance across Goal, Todo, parent epoch, child scope,
  `candidate_sha`, `acceptance_digest`, and `verifier_version`:
  1. *Pre-merge / code-change gates:* `canary premerge`, Change Quality Receipts
     (`CQR`), and `loopx pr-review` exact-head contracts.
  2. *Runtime `VerifiedClose` / `task_postcondition` + context-folding gate
     ([#9262](https://github.com/loopx-project/loopx/pull/9262),
     [#9503](https://github.com/loopx-project/loopx/pull/9503)):* require passing
     leaf verifier receipts at `FoldToReceipt` / `EpochReset` boundaries, closing
     the counterexample where a generic completion receipt could trigger folding
     without verified leaf receipts.
  3. *Goal / Team `acceptance_verification`:* independent acceptance and
     aggregate Goal closeout across small-team collaboration cycles.
  4. *Out-of-tree BYOC Domain Verifier trees
     ([#9570](https://github.com/loopx-project/loopx/pull/9570)):* isolated
     domain verifiers and yardsticks outside the solver's write boundary with
     trial receipts and Oracle rank-fidelity checks.
  5. *Microbenchmark ([#9508](https://github.com/loopx-project/loopx/pull/9508))
     & Stop-Hook counterfactual benchmarks:* dual-model M1–M3 behavior-x-efficiency
     suites and matched-control EdgeBench counterfactual evaluations.

**Replayable acceptance path.** The [microbenchmark scenarios](../../../benchmark/microbench/README.md) check three transitions. Compare bytes, tokens and elapsed time only after the behavior checks pass.

| Scenario | Required behavior | Evidence boundary |
| --- | --- | --- |
| M1, scoped read | Select runnable work, retain the blocked P0 and recover required content by pointer. | Compare full and scoped delivery and record context occupancy. |
| M2, semantic fold | Preserve each failure fact, open obligation and corresponding Todo ID. Return `KeepRaw` on a missing completion receipt or negative savings. | A same-commit ablation tests the fold rule. Production qualification needs settlement readback through the real entrypoint. |
| M3, claim and settle | A blocking gate refuses delivery and spend, a competing worker cannot steal the claim, and settlement replay spends at most once. | Checks single ownership and idempotency. Cross-host recovery needs separate evidence. |

Use the [existing scenarios](../../../benchmark/microbench/scenarios.py) for counterexamples and controls. M1 fails if delivery drops the blocked P0 or the pointer cannot recover the source. A scoped-read comparison with fewer input tokens and longer elapsed time supports only that run.

For the [Verify Tree composition check](verify-tree-v0.md), give M2 an ordinary completion receipt alone, then a leaf receipt from a stale candidate. Both must retain the raw history. For the positive control, pin the Goal, Todo, parent epoch, child scope, candidate commit, acceptance digest and verifier version. Pass all required leaves and read back the fold decision and original receipt through the installed host. M3 tests ordinary replay under the same identity. Separately read back a committed operation after a lost response, reject a stale lease and require new admission for a successor owner. These backend checks qualify composition. The two M3 Tier-1 subcases do not establish an efficiency effect.

Offline fork replay ([#9923](https://github.com/loopx-project/loopx/pull/9923)), allocation boundaries and combined counterexamples ([#9940](https://github.com/loopx-project/loopx/pull/9940)) provide local evidence. [#9947](https://github.com/loopx-project/loopx/pull/9947) consolidated folding under one TypeScript implementation. The next composition check replays claim, writeback and settlement on a real host and backend.

**Unified Tree Spine, Anti-Drift Guard, Long-Horizon RSI Coupling, and Pluggable TypeScript `DomainVerifyTreePack`.** As specified in [Verify Tree v0 §5/§9](verify-tree-v0.md#unified-tree-spine-and-shared-invariant-ref-dag) and [the unified TypeScript tree checkpoint](ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.md), LoopX unifies its 4 product domains and human-defined Top-10 canonical journeys (`J01`–`J10` across Workbench Chat, Workbench Loop, Lark/Feishu Collaboration, and Global Steward), 8 shared kernel invariants (`SYS-1`–`SYS-8` attached via Ref-DAG edges without duplication), Steward token-efficiency branches `S1`–`S6` ([PR #10290](https://github.com/loopx-project/loopx/pull/10290)), `B01` Tier-0/1 `M1`–`M3` microbenchmarks ([PR #9508](https://github.com/loopx-project/loopx/pull/9508), [PR #10292](https://github.com/loopx-project/loopx/pull/10292), degrading efficiency metrics to `diagnostic_only` on any mandatory behavior failure), and `B02` Tier-2/3 `FrontierCS-2 / SForge / EdgeBench` long-horizon RSI benchmarks ([Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.md): `<5%` control-plane tax, `grow/switch/verify` meta-decisions, held-out Oracle rank-fidelity calibration, and $\tau_B(s; a, a_0, \pi)$ paired causal uplift $\Delta J > 0$) into an executable TypeScript spine and anti-drift guard (`loopx/control_plane/verify_tree/`, `examples/control_plane/verify-tree-drift-smoke.py`, `qualified_on_main`; standalone `@loopx/verify-tree` packaging and UI/auto-doc projections remain `planned_gap`) with `DomainVerifyTreePack` uniting Pack 0 (`loopx-self-host`) and BYOC zero-egress ([PR #9570](https://github.com/loopx-project/loopx/pull/9570), `LOOPX_BYOC_ZERO_EGRESS=1`) vertical RSI customer domain packs.

**Goal-Scoped `AcceptanceTree` Fusion, Asymmetric Evolution, and Two-Stage Clean-Slate Qualification (`planned_gap`).** Beyond repository-static `Pack 0` governance, [Verify Tree v0 §5](verify-tree-v0.md#goal-scoped-acceptancetree-fusion-asymmetric-autonomous-evolution-and-three-tier-progressive-activation) defines the convergence of static `GoalAcceptance`, hidden `GoalResearch` metric views, and Goal-level `VerifyTree` evolution into a single Goal-scoped **`AcceptanceTree` (`GateNode` + `MetricNode`)**:
- **Three-tier capability boundary (zero Day-1 ceremony):** (1) *`Default-On`* for every `/loopx <goal>`—Turn-1 extraction of lightweight `GateNode`s + optional `MetricNode`, single-way ratchet (`L1`), autonomous append-only counterexample tightening, adaptive Workbench first-screen rendering (automatic climbing curve when a `MetricNode` is present; compact gate indicators otherwise, retiring manual "Research Mode" toggles), and semantic-milestone progress reporting with zero exposed lease/settlement jargon; (2) *`Auto-Escalated`*—Turn-0 verifier-owned immutable `Tier-2` holdout sealing (`out_of_tree_seal`: independent `0444` inode snapshot outside solver write scope, permitting `os.link` only for already independently write-protected inputs, and failing closed or degrading readings to `diagnostic_only` without advancing the ratchet whenever write isolation cannot be verified), `ABBA` same-parent paired benchmarking when observed variance `>1%` (or when micro-gains fall within the empirical noise floor), and `L4` self-calibrated plateau / Token-ROI counterfactual branching (`evaluateTrajectoryPlateau` with log-domain step calibration and optional `theoretical_bound` remaining-gap relief; `No-Harm Gate` silence during healthy slope); (3) *`Explicit Opt-In / Owner-Gated`*—mandatory human `Owner Gate` approval for any gate deletion, threshold relaxation, or primary metric redefinition (asymmetric evolution law preventing exam self-relaxation), plus opt-in heavy `WorkspaceProvider`s (keeping unprivileged local Git worktrees first-class `L0/L1` by default) and formal-proof leaves (`Lean 4 / TLA+ / Quint`).
- **Temporal holdout exposure ledger & three-tier verification funnel (`planned_gap`, extending [PR #10775](https://github.com/loopx-project/loopx/pull/10775)):** Building on spatial out-of-tree holdout sealing (`sealed_holdout_ref` + `SHA-256` tamper-proof integrity verification in [PR #10775](https://github.com/loopx-project/loopx/pull/10775)), LoopX adds temporal and query-frequency contamination accounting against multiple-hypothesis *Winner's Curse* overfitting: (1) an append-only, monotonically non-decreasing `exposure_count` in `sealed_holdout_ref` metadata tracking cumulative candidate-screening evaluations; and (2) a productized **"second-scale zero-call controlled replay → minute-scale localized paired probe → hour-scale frozen Tier-2 holdout"** three-tier funnel where routine branch iterations run only the first two tiers, only candidates clearing a significant uplift threshold may spend one Tier-2 frozen-holdout exposure budget, and Workbench raises an explicit **"Holdout High-Exposure Warning"** (`留出集高暴露预警`) whenever `exposure_count` crosses its budget threshold.
- **Progressive Verification Ladder for semi-open tasks & five-sovereign-state-machine `Mutation Score` qualification (`planned_gap`, complementing [PR #10865](https://github.com/loopx-project/loopx/pull/10865)):** Rather than demanding upfront closed-domain exhaustive state machines on semi-open engineering/research tasks (which have no closed global truth table), LoopX starts at `Turn-0` with zero-toggle lightweight executable `GateNode`s + out-of-tree sealing and monotonically grows task-specific invariants via `Append-Only Tightening` whenever concrete failures (e.g., input-bound OOM, multi-worker reduction drift) or `L4` plateaus occur; to answer *"who verifies the verifier"* beyond single-gate non-vacuity ([PR #10865](https://github.com/loopx-project/loopx/pull/10865)), LoopX qualifies the `VerifyTree` suites of its five sovereign control-plane state machines (`Todo/Lease`, `Turn` admission/settlement, `Steward` observation/delivery, `Context Folding`, and External Channel idempotency/public-private boundary) via automated single-point semantic/logic mutation injection and **Mutation Score** accounting (requiring every non-equivalent mutant to be caught or proven mathematically equivalent).
- **Two-stage execution sequence & frontier-model discipline:** **Stage 1** completes foundational `AcceptanceTree` fusion, zero-ceremony turn recovery, non-spend admission backoff, and domain-neutral `paired_abba` / `out_of_tree_seal` leaf primitives first. Only after Stage-1 readiness gates pass does **Stage 2** launch clean-slate external campaigns (such as composable `<15ms` CLI trajectory/code retrieval and reference-oracle AI inference kernel/scheduler optimization) **from zero in brand-new sessions without pre-baked bespoke VerifyTree scripts**, standardizing on frontier reasoning models for deep systems synthesis and multi-hop CLI composition while feeding every discovered friction point back into general LoopX primitives.

### Architecture Convergence and Stabilization Program (#9852 Refined)

The source-level audit in [Issue #9852](https://github.com/loopx-project/loopx/issues/9852)
(`main@0950cea5`, ~3.05M LOC across code, tests, apps, and docs) shows that
LoopX's four empirically valuable kernel moats (exclusive leases/fencing,
once-only idempotent settlement receipts, default-deny authority/scope isolation,
and out-of-tree verification gates) are weighed down by dual product stacks,
dual-language IPC/storage tax, broken Python CI, KV-cache-busting context
delivery, and runaway-cost gaps. LoopX therefore elevates `#9852` convergence
and stabilization—refined with VerifyTree-backed Two-Tier CI (`P0-3`) and
KV-cache-first, VerifyTree-gated context delivery (`P1-1`)—as a core execution
program (Hotfix → P0 foundation → P1 effectiveness & safety → P2 physical split
& OS sandbox):

| Priority | Pillar & Scope | Key Convergence & Subtraction Direction | Anchor PRs / Contracts |
| --- | --- | --- | --- |
| **Hotfix** | Immediate security & type blind spots | Close `#9424` raw credential leaks (`PRESENTATION_PUBLIC_BOUNDARY_PATTERNS` + `contract.py` bearer checks), expand TS `tsc` test coverage (`27.4% -> 87.5%`) with shrinking legacy exclude, and close case/Unicode lease overlap gaps (`#7243`/`#9205`) | [#9848](https://github.com/loopx-project/loopx/pull/9848), [#9849](https://github.com/loopx-project/loopx/pull/9849) |
| **P0-1** | Single Product Stack | Commit to `apps/workbench` persistent TS Daemon (`node:sqlite` + WS + React) as the sole local interactive and control-plane host; merge irreplaceable Goal/Todo/Gate governance views from legacy `deprecated/dashboard`; consolidate the 4 Python `ThreadingHTTPServer`s and retire the Python `chat*/native_chat` HTTP layer; slim Tauri Desktop into a thin shell / single sidecar | [#9852](https://github.com/loopx-project/loopx/issues/9852), [session-and-quota-fabric-v0](session-and-quota-fabric-v0.md) |
| **P0-2** | Transport & Storage Foundation | **Halt** mechanical `s1-wave142+` single-RPC leaf `effect_runtime_request_scope()` wrappers (top-level CLI dispatchers already scope `effect_runtime_request_scope`); converge via persistent Keep-Alive IPC (`14.1×` speedup on unscoped path), immutable build-time wheel fingerprints, persistent `DatabaseSync` WAL SQLite pool (retiring outer 30s `O_EXCL` lock and `openSelectedLocal` double-open), normalized tables + transactional Outbox (async `ACTIVE_GOAL_STATE.md`), and hot-path TS ownership hard-deleting the `47` `.py/.ts` twin pairs | [#9850](https://github.com/loopx-project/loopx/pull/9850), [R5](#r5-ts-convergence-and-local-persistence) |
| **P0-3** | VerifyTree-Backed Two-Tier CI & Repo Hygiene | Compress `~509m` Python CI (6×60m shards timing out) into `<40m` Nightly full qualification via shared in-process CLI fixtures and worker-scoped daemons; add `<5–8m` lightweight per-PR CI (`kernel-static-checks` + full TS `tsc` + VerifyTree L0 invariants + impacted fast Python tests closing the `99.6%` / `1,665/1,671` blind spot) while **preserving** local-first zero-CI-waiting (`wait_for_ci=false` per [CI impact selection](../../development/ci-impact-selection.md)); repo-wide `mypy` baseline ratchet; decouple dated RFC experiment diaries from the bilingual hard gate and restrict tags to Release/Nightly | [#9849](https://github.com/loopx-project/loopx/pull/9849), [CI impact selection](../../development/ci-impact-selection.md) |
| **P1-1** | KV-Cache-First Turn & VerifyTree-Gated Context Delivery | Eliminate KV-cache killers (`+11.2%–+40.5%` wall-time overhead, `+304.7%` first-2h uncached tokens): remove 6–10KB per-turn prompt stuffing, random `loopx_<32hex>` profiles, dynamic `--output-schema`/env churn, `session_scope="todo"` resets, and 15-pass mutable `should-run`; standardize frozen Static System Prefix + `<4KB` append-only `TurnDirective` + grouped `--select`; **retain and slim** VerifyTree-receipt-gated `KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)` rather than blanket-deleting it, governed empirically by M1–M3 dual-model microbenchmarks | [#9213](https://github.com/loopx-project/loopx/pull/9213), [#9262](https://github.com/loopx-project/loopx/pull/9262), [#9503](https://github.com/loopx-project/loopx/pull/9503), [#9508](https://github.com/loopx-project/loopx/pull/9508), [#9763](https://github.com/loopx-project/loopx/pull/9763), [#9777](https://github.com/loopx-project/loopx/pull/9777), [#9833](https://github.com/loopx-project/loopx/pull/9833), [#9843](https://github.com/loopx-project/loopx/pull/9843) |
| **P1-2** | Runaway-Cost & Loop Governance | Upgrade integer slot quota (`ORIGINAL_TURN_SPEND_SLOTS = 1`) to a real Token/USD/wall-clock ledger (charging failures, retries, and wakeups); add daemon pre-model wakeup gates; enforce cross-bot `@mention` cooldown + transitive delegation DAG cycle & `max_hop_depth` breaker + cascading lead-failure stop-loss | [#9852](https://github.com/loopx-project/loopx/issues/9852) |
| **P1-3** | Host Driver Consolidation & Managed State Authority | Unify ~60K+ LOC host scrapers and 6 duplicate `should-run` polling loops onto **ACP v1 / OAR / `codex app-server`** + Workbench `AgentAdapter` thin transport + single Core continuation scheduler (`loopx/managed_runtime/`) + unified `HostHarnessCapabilities` descriptor + Core-only blocking state authority (Phases 1–5 below) | [#7568](https://github.com/loopx-project/loopx/pull/7568), [#9389](https://github.com/loopx-project/loopx/pull/9389), [#9654](https://github.com/loopx-project/loopx/pull/9654), [#12409](https://github.com/loopx-project/loopx/pull/12409)–[#12413](https://github.com/loopx-project/loopx/pull/12413) |
| **P2-1** | Physical Open-Core Split & Slim CLI | Separate one optional provider at a time across the proposed Lark, media, finance and ML domains and verify its implementation is absent from the Core wheel. Retain full-parser fallback until supported routes pass V3 compatibility. #9852 proposes `importlib.metadata.entry_points` and a build-time CLI manifest, targeting `<150K LOC`, ~15 core verbs and `<50ms` cold/error paths. | [monorepo-distribution-split-v0](monorepo-distribution-split-v0.md) |
| **P2-2** | OS-Level Sandbox & Credential Broker | Generalize Linux `unshare`/`pivot_root`/`--net`/seccomp/Landlock, macOS Seatbelt, and Windows AppContainer/JobObject for ordinary turns; empty child `os.environ` with host-side Credential Broker injection and streaming redaction on `HostOutputLines` | [#9852](https://github.com/loopx-project/loopx/issues/9852) |

#### Managed LoopX Decoupling & State Authority Unification (Phases 1–5)

To make long-horizon Managed LoopX runs self-healing without shadow-scheduler split-brain or heavy Steward/Workbench supervision bloat (aligned with the single-owner Workbench convergence in [#10963](https://github.com/loopx-project/loopx/pull/10963), [#10982](https://github.com/loopx-project/loopx/pull/10982), and [#11625](https://github.com/loopx-project/loopx/pull/11625)):

- **Phases 1–4 (shipped on `main`):** Cut reverse `managed_* -> steward_*` coupling via `managed_session_admission.ts` and static import guards ([#12409](https://github.com/loopx-project/loopx/pull/12409)); extracted the typed `ManagedAttemptLedger` slot/retry state machine ([#12411](https://github.com/loopx-project/loopx/pull/12411)); isolated the dedicated `managed_session_scheduler` and `loopx/managed_runtime/` home ([#12412](https://github.com/loopx-project/loopx/pull/12412), [#12413](https://github.com/loopx-project/loopx/pull/12413)); hardened mid-turn restart, pre-host, no-spend replay, primary selection retry, and live-steered reply preservation ([#12430](https://github.com/loopx-project/loopx/pull/12430), [#12432](https://github.com/loopx-project/loopx/pull/12432), [#12436](https://github.com/loopx-project/loopx/pull/12436)); and retired leftover Phase-1/4 compatibility shims.
- **Phase 5A — State Authority Unification (current slice):** Align Managed LoopX blocking semantics with canonical `loopx quota`:
  1. **Global `user_gate` vs. Scoped `user_action_required` Split-and-Bypass:** Only a canonical Goal-level `user_gate` (`blocking_user_open_count > 0`) pauses the Goal. When all open runnable Agent Todos are held in `native_chat` by scoped `user_action_required` stops while open non-blocking `user_action` User Todos exist and Core confirms `should_run=true` with zero global `user_gate`s, Core emits **one bounded `held_frontier_bypass` Autonomous Replan** per `held_advancement_digest` so the agent splits/defers blocked work onto canonical Todo state and bypasses to orthogonal progress—or records evidenced exhaustion and stays quiet at 0-Token. Direct `user_action_required` questions with zero open User Todos, ordinary `wait` stops, and uncertain hook-effect holds remain quiet until owner input or explicit Retry.
  2. **Owner-Wake & Superseder Parity:** Explicit manual Retry (`owner_wake`) and newer owner input or committed replan turns supersede stale non-quota `wait` and `user_action_required` stops instead of failing with `409: no eligible work`, while preserving active subscription `quota_exhausted` cooldowns, failed/repair holds, and uncertain-effect guards.
- **Phase 5B — Next-Step Subtraction & Thin Workbench Alignment (planned):** Retire `writeback: false` `user_action_required` shadow stops by projecting scoped blockers onto canonical Todo `resume_when` / `blocked_by` at settlement time; migrate remaining `managed_goal_continuation` / `managed_retry` transcript archaeology into `loopx/managed_runtime/` over `ManagedAttemptLedger` with net LOC reduction; keep `apps/workbench` a thin observation, steering, and approval host over Core/Daemon (no parallel Steward wake relays or shadow task authorities); and lock every recovered anti-stall invariant plus negative safety boundary in out-of-tree `VerifyTree` suites.

##### Decision ownership and recovery for Managed, Turn and Quota

**The same facts should yield one decision.** Core owns the rules below. An external host drives Attached and LoopX drives Managed. Both use the same work eligibility and settlement rules. Managed also handles executor handoff. This Phase 5B plan extends the [controller and executor contract](controller-executor-unified-contract-v0.md) and [Turn protocol](../../reference/protocols/loopx-turn-v0.md). Implementation is partial.

| Question | Sole decision source | Caller responsibility |
| --- | --- | --- |
| Who may work and on what? | Core Goal, Todo, approval and lease records supply facts. Quota `should-run` produces the current grant | Both entries consume it. Recheck pause, ownership, budget and capabilities before fresh work. A wake only requests evaluation |
| How far did the last Turn get? | The original Core Turn journal and `turn_journal_effect_readback.ts` determine effects and the next legal phase | `managed_progress.ts` verifies session and executor binding. Python locks, reads originals and performs the permitted step |
| Was progress recorded or a slot charged? | Quota `settlement_readback.ts` checks the original settlement identity. `spend_commit.ts` commits an idempotent debit | Match Goal, Agent, Todo or replan obligation, Turn instance and effect ID. Chat completion, timeout or a missing reply proves neither payment nor absence of payment |
| May a retry or successor start? | Core `managed_attempt_ledger.ts` interprets attempt numbers. `loop_controller.ts` determines continuation windows from qualified history and current Quota | Managed locates records, binds sessions, wakes and delivers. Workbench, Steward and CLI show the reason, next check or required action. Display text carries no authority |

**Reconcile the original Turn before considering new work.** Under the original lock, reread journal and settlement evidence on every recovery. Follow the current phase. On contradiction, preserve identity and identify missing evidence. Never replay operations with unknown effects from the beginning.

| Verified facts | Next action | Negative case and acceptance |
| --- | --- | --- |
| Host never received the task or absence of task effects is proven | Recheck current eligibility and backoff for the original request, allowing one eligible start | Concurrent wakes, duplicate delivery and handoff leave one executor. Reject stale owners and wrong sessions |
| Host ran but a writeback or debit receipt was lost | Look up the original identity and resume only the missing legal phase. Check pending external operations with their provider first | No second model call. A confirmed uncharged wait stays uncharged. A missing receipt cannot prove zero effects |
| Writeback and debit are confirmed, journal at `scheduler_apply` | Finish only scheduler acknowledgement. Cover both contention at writeback followed by progress and contention first observed at acknowledgement | Require compatible original and current observations. Reject mismatched identity, missing debit and phase regression. Repeated recovery leaves one execution, one debit and one acknowledgement |
| Settled result missing in the UI or task waiting for input | Rebuild display and return settled results to the original destination. Scope waits to the Todo, recheck on new evidence and allow independent work | Manual retry cannot waive unknown effects or quota cooldown. Respect pause, global user gates and budget |

**Delivery order.** Unify scheduler acknowledgement for paid Turns first, then retries and backoff, then waits, history and display. Delete replaced branches in each step. Exercise restart, duplicate delivery and injected failures on isolated file and SQLite backends. Compare grants, original receipts, invocation and debit counts on equivalent Attached and Managed inputs. Report recovery rate, manual interventions, median and P95 time from eligibility to first action, sample sizes and unfinished cases. Revert the slice on duplicate work, double debit or lost stops. Preserve journals and settled effects.

Targets below use `f649b02f2c8e` and physical lines from `git show <commit>:<path> | wc -l` under `loopx/capabilities/native_chat/`. Count each listed decision once, only when every caller uses the same Core implementation and the old decision is gone. File moves, renaming and deleting tests earn no credit.

| Python module | Baseline | First cut (remove) | Final ceiling | Independent decisions leaving Python |
| --- | ---: | ---: | ---: | --- |
| `managed_retry.py` | 1740 | 520 | 560 | 4 covering pre-launch refusal, retry ordinal, cooldown expiry and stop supersession |
| `managed_goal_continuation.py` | 1258 | 340 | 450 | 3 covering candidate exclusion, replan timing and continuation window |
| `managed_progress.py` | 649 | 170 | 250 | 2 covering settlement completion and permitted recovery phase |
| `managed_route.py` | 250 | 80 | 80 | 1 covering replan qualification for a persisted revision |
| `managed_history.py` | 263 | 40 | 150 | 0. Simplify index reads and retain legacy session lookup |
| `steward_monitor_turns.py` | 606 | 0 | 460 | 1 covering whether a new signal can rearm an exhausted follow-up |
| `control_plane/turn_driver/loop_controller.py` (under `loopx/`) | 654 | 0 | 380 | 1 covering whether validated progress can cross a replan into the next bounded Turn |
| Total | 5420 | 1150 | 2330 | 12 |

**Cumulative targets.** First remove 1150 lines from the first five modules, allowing 250 net additions elsewhere for at least 900 fewer production lines. Ultimately remove 3090 lines from the seven modules (57%). Cap net growth across all other production paths in the series at 590 lines including bridges, for **at least 2500 fewer production lines**. Within this allowance keep the five TypeScript files named below at or below 3100 lines combined (2897 today).

**Verify removal in both languages.** Under `loopx/control_plane/`, audit `collaboration/{managed_progress,managed_session_admission,managed_attempt_ledger}.ts` and `turn_driver/{turn_journal_effect_readback,loop_controller}.ts`. Trace scheduler interruptions, pre-host refusals, retry numbering, unbound selection rejection, cooldown and continuation through every caller. These are checks within the 12 decisions. Require one rule per question and zero parallel classifiers, including within TypeScript. Retain I/O, locks and evidence collection in adapters. Each PR names removed branches, surviving callers and the shared rule, and separates production and test deltas. Retire historical readers only after replay passes. Revise estimates openly if needed and preserve safety checks.

### App-first conversation delivery

The installed App is the primary interaction and qualification surface; Lark
follows through the same semantics with independent transport evidence. Move
ongoing managed **and attached** work conversations into LoopX: preserve the
existing responsible worker, context and execution driver, show actual progress,
accept corrections and return the result to the original conversation. Merely
embedding a transcript or sending an inbox ACK does not complete that transition.

[App conversations and asynchronous inbox](app-conversation-and-async-inbox-v0.md)
refines R1–R3 without adding a milestone: repair ordinary input and durable
entry; qualify connect/continue, truthful activity, stop/recovery and readable
results, including late returns after the active session changes. The nearest
observable exit is one natural App request through an
existing qualified owner to a reviewable draft, with adopted correction and
recovery, without manual owner lookup, reminders or result relay. A delivered
deferral stays deferred. Then complete G1's two real collaboration cycles.
Use the [concrete pilot and exits](app-conversation-and-async-inbox-v0.md#nearest-user-visible-exit-one-request-controllable-work-returned-result).
Prioritize these
before cross-channel visual parity or scale. Lark's reusable inbox lifecycle
should converge into the existing typed coordination owner, while provider
authentication/addressing/reactions remain in its extension. Product-facing TS
migration follows whole working journeys, not leaf-RPC counts or a rewrite gate.

Under [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) (`P0-1`,
recorded in [Session and Quota Fabric v0](session-and-quota-fabric-v0.md)), local
interaction converges on `apps/workbench` immediately: `LoopX.app` switches its
default workspace surface to `apps/workbench` (retaining an explicit
`LOOPX_DESKTOP_SURFACE=legacy` escape hatch) and `scripts/install-local.sh`
auto-installs/updates `LoopX.app` on macOS, while remaining `deprecated/dashboard`
governance and research views are absorbed incrementally across `F1`–`F6` before `C2` HTTP
retirement and `loopx-core` retains single-writer authority. The
[digital-worker Workbench, frontend convergence, and Feishu collaboration roadmap](../../product/roadmaps/digital-worker-workbench-feishu-paths.md)
tracks six human–agent interaction scenarios (dual-lane chat + governed Turn, mid-run
`Stop`/`Steer`/`Queue`, multi-role 3-tier group binding, busy concurrent `0-Token Fork -> Merge`,
Controller async HTML reports, and progressive local-to-Goal promotion) and five end-to-end
verification paths across [native Feishu bridge onboarding](../../integrations/feishu-native-bridge.md)
([#9899](https://github.com/loopx-project/loopx/pull/9899)), multi-`loop` workspace isolation
([#10072](https://github.com/loopx-project/loopx/pull/10072)) plus flat ordinary-group
three-point collaboration and dual-mention deduplication, shared-context foreground
chat plus governed `native_turn` / `continuous_monitor` / `/stop` execution on one
`(Goal, Agent)` conversation, isolated-origin async HTML report review plus read-only
`Explore` multi-arm comparison, and zero-copy migration of existing local sessions
and attached Goals without claiming unmerged candidate PRs as active `main` behavior.

### Relationship to Existing Documents

- This is the product, engineering, research and adoption roadmap. Section 2 defines S1–S13 streams; Section 3 defines G0–G5 portfolio milestones; Section 4 maps every RFC; Sections 5–6 detail the multi-Agent core path; Section 8 preserves the focused audit.
- [Technical directions](../../project/technical-directions.md) owns public contribution routes and trackers; the [RFC index](README.md) owns domain navigation. They project the cross-domain ordering here while domain RFCs retain their T/M/D/A identifiers and authority gates.
- [Product vision](../../product/vision.md), the [capability catalog](../../../loopx/capabilities/README.md), [stable protocols](../../reference/protocols/README.md) and released versions retain their scopes. This roadmap creates no second task ledger, state schema or release-support declaration.

## 2. Portfolio Streams: Outcomes, Gaps and Executable Slices

P0 blocks correctness or continuity in the current user journey. P1 enables repeatable delivery and collaboration. P2 expands scale, scenarios or adoption after evidence. P3 retains design pending a demand trigger. Priority guides work selection without overriding safety gates or live quota. Owners are module/capability boundaries, not predetermined models or individuals.

| Stream | Outcome and existing foundation | Next complete slice, dependencies and exit evidence |
| --- | --- | --- |
| **S1 Product and persistent steward · P0** | Request, investigation, decomposition, acceptance and return; manager runtime, team intake and settings exist, continuous end-to-end work is unqualified | R1/R2 first: preserve commitments, run bound workers and continue after owner corrections; qualify CLI/packaged frontend/Lark separately. Close a minimum journey through two cycles of dependent artifacts and independent acceptance |
| **S2 Typed kernel and durable authority · P0/P1** | Effect/Todo/quota/recovery owners and canonical File/SQLite/PostgreSQL paths exist; the 2.0 normal-writer and unmigrated-read cutoffs are integrated, while complete recovery, applicable installed upgrade and D2/D3 evidence remain incomplete | Under `#9852` P0-2, halt mechanical `s1-wave142+` single-RPC leaf `effect_runtime_request_scope()` wrappers; converge via persistent Keep-Alive IPC (`#9850`), immutable build-time fingerprints, persistent `DatabaseSync` WAL SQLite pool (retiring outer 30s `O_EXCL` lock), normalized tables + transactional Outbox (async `ACTIVE_GOAL_STATE.md`), and hot-path TS ownership hard-deleting `47` `.py/.ts` twin pairs. Migrate one real transaction/recovery lifecycle at a time with semantic counterexamples (Verify Tree Loop 3) before cutover/deletion. Require real backend, concurrency/fence, ambiguous commit, retention/export recovery, bridge costs and D1–D3 evidence |
| **S3 Goal planning and multi-Agent collaboration · P0/P1** | Vision/replan, peer frontiers, claim/lease, directory, manager_context and explicit continuation exist; general handoff/shared amendment remain incomplete | R2 proves peer dependency; R3 closes parallel joins, pipelines, help/review, continuation and automatic return; R4 delivers one intent-preserving amendment class. Under `#9852` P1-2, add cross-bot `@mention` cooldown + transitive delegation DAG cycle and `max_hop_depth` breakers. Cover cycles, invalidated inputs, rejection/deferral, lease transfer, competing bases and aggregate acceptance |
| **S4 Runtime/host/daemon · P0/P1** | Attached/managed, Turn, broker, runtime connectors and Desktop repairs exist; registration does not establish executable capacity | Under `#9852` P0-1 / P1-3, converge onto `apps/workbench` persistent TS Daemon as sole local interactive and control-plane host, slim Tauri Desktop, and unify host drivers onto ACP v1 / OAR / `codex app-server` (`#7568` + Workbench `AgentAdapter`) + single Core continuation scheduler + `HostHarnessCapabilities` (`#9389`/`#9654`). Qualify multi-Turn supervision for one real supported combination; restart/cancel/drain/stop retain work and fence old executors; show unsupported adapter capabilities |
| **S5 Frontend, Lark and human interaction · P0/P1** | Local chat, settings, proposals and partial Goal Channel verticals exist; Goal Overview, Tasks, the W1 work map, usage, acceptance readback and lifecycle stop ship as separate regions without one page owner; `apps/workbench` and legacy `deprecated/dashboard` + Python `chat*/native_chat` currently split the stack | Under `#9852` P0-1, merge irreplaceable Goal/Todo/Gate governance views from `deprecated/dashboard` into the unified `apps/workbench` frontend and retire the 4 Python `ThreadingHTTPServer`s / Python chat HTTP layer, preserving `session-and-quota-fabric-v0` L0 invariants. One journey spans settings, work graph, handoff, blockers, cost, corrections, artifacts and return. **Page:** the [Goal workspace](goal-workspace-surface-v0.md) composes that journey per Goal over shared typed projections: a persistent masthead with scoped Stop, vitals with one meaning per figure (named window and coverage, unknown is not zero), work grouped by owner, results and an all-work rail. M1–M2 come first, with concrete first-screen evidence in the PR description; authorized refinements need no repeated confirmation. **Cases:** reconnect/repeated-click/stale/original-route. **Realtime IM** reuses Chat/Turn: isolate independent conversations on one listener, then qualify ordinary DM onboarding, explicit role selection, busy-session admission, provisional progress, media and exact permission callbacks through [the shared operational contract](capable-manager-semantic-handoff-v0.md#10-operational-contract). **Team:** [Live team workspace](live-team-workspace-v0.md) makes exchange, revision and original-coordinator continuation visible. Its [Work-scale map track](live-team-workspace-v0.md#11-delivery-order-and-relationship-to-aggressive-r2-progress) draws each Goal's typed Todo relations first (W1, the Goal workspace's Map lens), then live state and outputs on the same nodes. Then intelligent review, keyboard accessibility and a launcher-only command palette, bilingual terminology, actionable errors and offline degradation; interrupt only for actual decisions |
| **S6 Materials, evidence, memory and learning · P1** | Authority registry, material lifecycle/frontier, decision context, reward memory and turn recall exist; explicit project material packets and source-verifier gates are implemented, while private source initialization/Core binding and ordinary-conversation adoption remain unqualified; direction baseline and parts of attribution remain proposed | Connect material revision→same-Agent read→decision reference→artifact/outcome. Expose expiry/revocation/source loss and forgetting policy. Handoff preserves decision-relevant summaries and authorized artifacts; qualify OpenViking/Obelisk as optional providers. Prove causal utility with controls, not relevance alone |
| **S7 Budget, scheduling and fleet scale · P0 observation/P1–P2 expansion** | Quota/scheduler and partial usage aggregates exist; full provider cost, distributed reservations and hundred-Agent concurrency need evidence | Under `#9852` P1-2, upgrade integer slot quota (`ORIGINAL_TURN_SPEND_SLOTS = 1`) to a real Token/USD/wall-clock ledger (charging failures, retries and wakeups) plus daemon pre-model wakeup gates and cascading lead-failure stop-loss. Separate configured budget, admission, consumption and estimates; unknown is not zero and replay cannot double-charge. R7 pagination/bounded summaries and [complete-history transport](typescript-control-plane-migration-v0.md), including refresh/replay/single-debit evidence beyond the RPC limit; provider/host limits, fairness, backpressure, event wake and isolation; report registration/activity/throughput and cost per accepted outcome separately. Receipt-backed semantic progress closes its original host Turn without completing an open/waiting Todo; File/SQLite guard replay preserves verified writeback when a later dependency wait changes the frontier and covers automatic quiet writeback during a receipt-owned retry, preserving independent work and monitor clocks. The typed full-source batch keeps receipt retry identity independently of the earliest wakeup, reconciles earlier retries with retained caches/hidden clocks, and keeps ordinary notices non-gating across earlier/equal/later monitors; File/SQLite replay and canonical readback qualify this source boundary. [Full quota and TurnEnvelope](../../reference/protocols/turn-envelope-v0.md) retain the original executable settlement command and single debit. Follow [the quota settlement contract](../../quota-allocation.md#receipt-backed-settlement-progress). External-wait authoring now derives successor readiness from the locked Todo snapshot through the existing resume owner, covering completed dependencies and monitor generation fences without trusting display flags; [#8491](https://github.com/loopx-project/loopx/pull/8491) also qualifies causally blocked prerequisites as quiet pending waits through that shared resume owner on File/SQLite CLI. File/SQLite CLI coverage also rejects an original Turn’s step write into a newly selected Todo, preserves that Todo’s step/CAS and dependencies, and settles the original writeback once. Recommendation consumers reuse the v0/v1 settlement identity owner: Todo-less replan rejects Todo-step editing with actionable recovery, while derived or explicit guidance preserves its original once-only settlement and monitor state. Source-qualified continuation, installed adoption, live Host waiting-state cadence/readback and fleet scale remain separate acceptance; this bounded repair does not qualify fleet scale or host latency. The bounded current-streak repair composes one typed Monitor expiry rule across status and Goal-frontier callers. File/SQLite Codex CLI readback preserves counters and pending work: expired/equal-time Monitors no longer cause a current-streak replan; active future-due and independent history triggers remain. Source behavior, installed adoption and full Goal/CI qualification stay separate. |
| **S8 Capabilities, extensions and domain integration · P1/P2** | Capability catalog, extension lifecycle, hooks, engineering/research/content/office capabilities and computer-use contracts exist | First exercise the shared control plane with existing issue-fix/PR-review, out-of-tree BYOC Domain Verifier trees (`#9570`), and material/research callers. For P2-1, identify the callers of each optional provider, then verify Core without it and the matching package with it. Every provider has readiness/version/permissions/default-off/uninstall/rollback/isolation and real-entry evidence. New domain effects start with one simulated operation, not a marketplace or workflow DSL |
| **S9 Identity, authority, privacy and trust · continuous P0/P1–P2 remote** | Public/private scope, capability gates, fencing and confirmation contracts belong to existing owners | Hotfix (`#9848`): close `#9424` raw credential leaks across `PRESENTATION_PUBLIC_BOUNDARY_PATTERNS` and `contract.py` bearer checks. R1/R3 cover sender/audience/artifact scope and stale authority; R6 authenticates tenant/Goal/actor/host, rotation/revocation and least privilege. Under `#9852` P2-2, generalize OS-level Turn sandboxing (Linux `unshare`/`pivot_root`/`--net`/seccomp/Landlock, macOS Seatbelt, Windows AppContainer/JobObject) with empty child `os.environ`, host Credential Broker proxy injection, and streaming redaction on `HostOutputLines`. Roles/messages/memory mint no write authority |
| **S10 Reliability, diagnostics and operations · P0/P1** | Recovery/canary, read-only diagnostics prototype and DSH event adapter exist; C0/C1, overhead and full operations qualification are open | Converge verification surfaces onto `VerifiedScopeIdentity` (`canary premerge` / CQR / `pr-review`, `VerifiedClose`, Goal/Team acceptance, BYOC verifier trees, microbench/Stop-Hook). Failure classification→observable state→recovery drill→regression prevention; process/storage/network/delivery failures and data growth. Accepted Chat requests must settle even when runtime preparation fails before dispatch; qualify missing runtime assets, stop races and recovery without replay under [the shared conversation operational contract](capable-manager-semantic-handoff-v0.md#10-operational-contract). A context/provider read returning after the stop wait must honor the persisted Turn and exact Session claim: no late provider dispatch or handoff, even when a fresh request has completed. A delayed queue recovery may release only the Turn claim it observed; it must preserve a newer active Turn and keep a closed Session closed. This bounded GQ08 repair does not certify upstream interrupt fidelity or effects already admitted elsewhere. Use [bounded repair lookup and targeted diagnostics](../../../skills/loopx-self-repair/references/targeted-diagnostics.md) to reduce redundant reads above the provider boundary; measure backend-specific cold/warm reads, writes and lock waits separately. Freeze SLO/RPO/RTO/capacity/retention boundaries and measure before qualification. Lark transport backpressure and drain retain the App consumer lease; unpersisted buffered lines are not accepted work or completion receipts. Runbooks include upgrade, restore, stop and human takeover; test counts do not prove recovery |
| **S11 Evaluation and scientific research · continuous P1/P2 research** | Benchmark toolkit, scoped Explore evidence and a dedicated Research reader are integrated; complete cost coverage, actual decision adoption and matched-study benefit remain separate gaps | Pin native/passive/governed arms, model/harness/budget/task split and evaluator; enforce Verify Tree Loops 1–3 and `#9508` M1–M3 dual-model behavior-before-cost gating alongside Stop-Hook counterfactual controls; report native scores, cost, failures, attention and uncertainty. Prioritize sequential evidence, continuation and stride; memory, formal kernel, curriculum/evolution, active experiments and multiscale state follow T01–T10 gates without automatic production treatment |
| **S12 Release, developer experience and community governance · P0 hygiene/P1** | Install/source validation, registration, DCO/PR, test layers, contributor routes and bilingual docs exist | Under `#9852` P0-3 and P2-1: compress `~509m` Python CI → `<40m` Nightly, add `<5–8m` lightweight per-PR CI (`kernel-static` + full TS `tsc` `#9849` + VerifyTree L0 invariants + impacted fast Python tests closing the `99.6%` blind spot) while **preserving** local-first `wait_for_ci=false`; enforce repo-wide `mypy` baseline ratchet; decouple dated RFC experiment diaries from the bilingual hard gate; move to release/nightly-only tags; qualify migrated CLI routes against the existing parser for output, errors and exit status. Qualify first work and upgrade/rollback from clean machines/release artifacts; preserve exact-head evidence, fixtures, compatibility, maintainer routing and contributor credit |
| **S13 Adoption, ecosystem and sustainability · P1 discovery/P2 pilots** | Public adoption loop, showcases, licensing/governance and observer-first product contract exist; paid PMF is unproven | Gather independent first/repeat usage and exit reasons; reproducible cases and pilots with fixed budgets/acceptance/rollback. Retain reusable adapters/delivery guides. Account for model/compute/storage/support and maintenance costs; only repeated demand justifies commercial hosting/support/distribution decisions, with no invented SLA or open-source-term change |

**S7 retry projection checkpoint.** Receipt waits introduced after stored resume
lanes were built also need the claim-scoped full selection source. Synthetic
composition and real File/SQLite CLI replay cover a pre-existing wait lane,
visibility limits, ordinary notices, current cadence floors and unchanged
canonical waits/monitor clocks. Installed adoption and live host readback remain
separate from this source repair.

**S3/S7 administrative closeout checkpoint.** [#7117](https://github.com/loopx-project/loopx/pull/7117)
also separates an accepted blocked replan from the preceding real outcome
checkpoint. File/SQLite CLI readback and long/compacted history regressions retain
the previous milestone or genuine gap without creating a new outcome obligation
from administrative closure. Source coverage now includes notice/gate overlap,
original-deadline recovery and fresh canonical unclaim/reassignment with each
Agent's own Vision and clock. The complete affected CLI suite passes after
canonical-fixture integration and original-Turn accounting checks; preserve the
earlier failures and their base/head attribution. The follow-on refactor removes
Python retry qualification and batches administrative/retry history facts through
the existing TypeScript settlement owner for semantic retention and legacy status.
It preserves independent outcomes, original clocks and historical microsecond
expiry; malformed Turn identities no longer establish a positive retry proof.
The periodic-history caller also respects the latest same-Agent accepted retry
until its original deadline without resetting earned review counts. File/SQLite
real CLI tests cover the threshold, independent work, real user gates and natural
deadline recovery. Identical Explore guidance is referenced within the same CLI
packet, preserving all clauses and standalone reads.
Full-repository qualification, comparable full caller cost, installed adoption
and measured long-horizon benefit remain distinct and incomplete.

The follow-on timer repair retains readiness at positive CLI work admission.
File/SQLite reentry distinguishes an unchanged timer already due at admission
from a later-authored wait, including one already due when read. Both preserve
the original binding and exactly-once result settlement. The shared TypeScript
owner checks microseconds; missing legacy facts retain conservative recovery.
This source qualification adds no scheduler, historical receipt rewrite or
installed/live-host qualification.

**S5/S11 long-horizon progress design.** The [research measurement refinement](long-horizon-harness-benchmark-research-program-v0.md#evidence-based-episode-evaluation-proposed-refinement)
and [product reading journey](../../product/use-cases/auto-research/long-horizon-progress-design.md)
connect native outcomes to research episodes, evidence and actual adoption.
Research leads the method, baseline/window/cost rules and independent calibration;
product refines one shared selection across the existing Goal/Live Team views.
The next slices are read-only analysis with reproducible evidence bindings, then
one packaged evidence-reading journey with source/access/recovery and comprehension
checks. Keep design, scientific qualification, installed behavior and causal
benefit separate. This proposal changes no stream priority, experiment budget,
frozen treatment or scoring rule and must not block otherwise valid experiment
preparation or the existing L1/R2 journey.

The author proposal [#7233](https://github.com/loopx-project/loopx/pull/7233)
connects the existing typed assessment's evidence-bound researcher synthesis to
results → report → research history, with deeper comparison of explanations and
proposed experiments, and preserves observed cost when output is rejected.
Its packaged source/recovery and comprehension checks qualify that reading
slice; independent scientific calibration, installed adoption and 2.0 release
acceptance remain open. Proposed experiments are advice, not execution authority.

### Unified contract and controller/executor delivery

The [controller/executor RFC](controller-executor-unified-contract-v0.md)
refines S2/S4/S6/S7/S11: one governed work schema replaces quota/Turn packet
format choices. Its [two-layer delivery design](controller-executor-unified-contract-v0.md#differential-context)
targets cross-host Progressive by default, independent Delta auto only on
qualified hosts, and unread-material discovery from the current complete capture;
explicit off and versioned migration remain protected. The optional
controller model owns its unit’s model-facing Core work control and settlement;
the executor receives natural-language work and materials, while existing host/Core owners retain identity, permissions,
recovery and settlement. Session roles, execution modes, wake sources and
benchmark arms remain separate axes. This is design direction, not shipped
behavior or evidence of lower cost.

The controller session's [intelligent mediation](controller-executor-unified-contract-v0.md#controller-intelligence-and-semantic-compression)
concentrates task choice, necessary material and result interpretation in that
session. Deterministic composition and exact delta encoding retain their own
owners. Qualify retained obligations and subsequent accepted work against the
controller's added complete costs; query counts or text size cannot pass it.

C6/C8 also own the [human interaction during execution](controller-executor-unified-contract-v0.md#human-interaction-during-execution)
product target: a busy executor does not block the controller conversation;
meaningful changes prompt evidence-based reports and task-appropriate rich
views, while feedback remains traceable into subsequent work and artifacts.
Qualify quiet/deduplicated reporting, audience limits, accessible fallback and
revision/stop/recovery races through existing session/request/projection owners.
These are proposed outcomes, not current runtime qualification or extra gates
on independent C1 work. Preserve single-session comparison first and include
all reporting, presentation and human-attention costs in the later opt-in arm.

C1's [caller cutover map](controller-executor-unified-contract-v0.md#c1-caller-replacement-and-cutover-unit)
includes quota emission, the direct Turn producer and the final native/structured
host prompts. A common capture does not unify those consumers. Qualification
checks source obligations through composition, reconstruction and actual final
input; new-admission cutover stays separate from historical receipt replay.

The [pinned packaged comparison](ledger/controller-executor-unified-contract-v0/2026-10-29-packaged-source-comparison.md)
qualifies C1 source/recovery behavior on real File/SQLite fixtures but records
larger cold/output bytes and an open standalone numeric hash boundary. Preserve
that counterevidence and the original outcome/full-cost gate; a working saved-file
delta or once-only receipt does not establish long-horizon benefit.

The [context-delivery guide](../../guides/context-delivery.md) explains current
behavior and a minimum two-model comparison. Deliver documentation first;
within C1/C2/C9, qualify a declared DeepSeek model and a declared strong model
against the original quota path under matched conditions and complete costs.
Then qualify reversible adoption and release of a supported profile before a
broader default recommendation. The reference's existing Codex-scoped default
remains current behavior, not proof of model benefit. Mixed or regressed model results retain scoped opt-in
or explicit limitations. Retire only named replaced producers/consumers after
actual migration, historical-reader compatibility and rollback evidence; keep
full snapshots, integrity, authority, identity, stops and recovery. A guide,
Codex-only adapter or shorter output does not pass the model/default gate.
This sequence neither blocks independent authorized work nor starts experiments.

Use that RFC’s C1–C9 task/deletion map within the existing work streams: first
qualify unified single-session inputs, then role binding and shared lifecycle,
replan/result authoring, executor exchange, benchmark reuse, packaged App
readback and retirement. Qualify both the App heartbeat journey and the actual
benchmark consumer; managed Codex can carry an implementation but proves neither
by itself. Reuse active context/recovery work. No new Goal, scheduler, parallel
roadmap, benchmark launch or default promotion follows from these task entries.

The RFC's [responsibility-convergence handoff](controller-executor-unified-contract-v0.md#responsibility-convergence-and-contributor-handoff)
adds source-backed C3/C4/C7/C8/C9 packages for shared managed-operation flows,
binding callers, continuation, worker/settlement adapters and conditional old-path
retirement. Choose among contract delivery, simplification and other current work
from the global outcome and evidenced bottlenecks, not package order or a fixed
Agent lane; coordinate in-flight ownership without duplicating it. Reuse existing
owners and delete replaced rules in real callers. The audit also
records already-shared code and distinct lifecycles that must not be merged by
appearance. Packages are claimable slices, not a fixed PR count or new controller
prerequisites; runtime delivery and qualification remain open.

The [Router–Controller–Worker extension](controller-executor-unified-contract-v0.md#router-controller-worker)
makes the steward a cross-Agent router while each controller + worker retains one
Agent binding unit. A long worker operation must not block controller input from
the user/router; existing Core, request, session, queue and return owners retain
authority. Authorized router request operations cannot settle unit work or copy
budgets. [Attention and safe preemption](controller-executor-unified-contract-v0.md#controller-attention-and-preemption)
prioritize current user interaction, then ready [controller–worker main-loop work](controller-executor-unified-contract-v0.md#controller-worker-main-loop),
including ordinary result assessment and feedback, not only blocked-worker help.
Without another user message, useful admitted work continues through original
settlement and fresh admission; input handling returns to that loop rather than
automatically resuming a report. Background reports yield while original-effect
recovery and one control writer remain intact. The [current source audit](controller-executor-unified-contract-v0.md#current-delivery-audit)
separates shared managed operations, multi-recipient requests and revisions from
the missing role pair and asynchronous journey. The [delivery slices](controller-executor-unified-contract-v0.md#delivery-path-from-current-state)
reuse C1–C9: one autonomous unit loop → busy-time interaction/correction/Stop → router adoption
of two units → outcome/cost qualification and retirement. These are selected-profile
dependencies, not fixed global priority or additional router merge gates on C1.
Existing correctness repairs and simplification with real callers can land
independently; no new scheduler, message bus or task store. Full schema cutover and
dual sessions remain undelivered, with unchanged defaults.

### Current priorities after research and acceptance integration

This checkpoint preserves the `5550e91bab` (2026-10-23) baseline and reconciles
public source delivery through main `bf8a66eb9c` (2026-11-11), not private
experiment results or fleet qualification. Prioritize completing these existing
paths over adding another controller, prompt-ceremony layer or metric store:

| Path | Integrated boundary | Next decisive outcome and existing owner |
| --- | --- | --- |
| Retained intent · S3/R4, S5 | Repeated reviews retain declaration origins; declaration/review capacity and recovery are separate; complete Goal narrative avoids generated Todo duplication, and semantic replan recovery retains Todo binding while settling legacy receipts from exact later ACKs. [#7035](https://github.com/loopx-project/loopx/pull/7035), [#7056](https://github.com/loopx-project/loopx/pull/7056), [#7057](https://github.com/loopx-project/loopx/pull/7057), [#7069](https://github.com/loopx-project/loopx/pull/7069), [#8495](https://github.com/loopx-project/loopx/pull/8495) | Goal/acceptance and product owners qualify a correction reaching the responsible Agent, changing or justifying subsequent work, and satisfying the retained requirement. Review evidence is not a new declaration origin or independent acceptance. |
| Evidence reaches the decision · S6/S11 | Task-focused ordering, version-aware comparisons, paged-finding/linked-task recovery, canonical-prefix cited-measurement reuse in Yardstick comparisons and bounded Explore measurement/reversal cues in Stride are integrated. [#7053](https://github.com/loopx-project/loopx/pull/7053), [#7077](https://github.com/loopx-project/loopx/pull/7077), [#7084](https://github.com/loopx-project/loopx/pull/7084), [#8382](https://github.com/loopx-project/loopx/pull/8382), [#8385](https://github.com/loopx-project/loopx/pull/8385) | Explore/research and product owners qualify source → delivered evidence → actual next probe → attributable artifact/result. Start with shadow observation; preserve justified continuation, negative evidence and unknowns before considering opt-in enforcement. Reachable evidence does not establish numerical fidelity, model adoption or policy gain. |
| Budgeted planning and counterfactuals · S6/S11 | [Budgeted research planning](../../research/budgeted-research-planning.md), the three-stage policy boundary (`current-model pilot -> calibrated estimates -> learned allocation`), the §8.7 EdgeBench pilot protocol, and the `main` EdgeBench single-worker `--worker turn-resume` profile with trusted `--validation-command-json` and original-wake recovery ([#8499](https://github.com/loopx-project/loopx/pull/8499); C1 integration-branch validation in [#8480](https://github.com/loopx-project/loopx/pull/8480)) are integrated at source/protocol level. [#8441](https://github.com/loopx-project/loopx/pull/8441), [#8461](https://github.com/loopx-project/loopx/pull/8461), [#8480](https://github.com/loopx-project/loopx/pull/8480), [#8499](https://github.com/loopx-project/loopx/pull/8499) | Research/benchmark and Stride/Yardstick owners qualify quiescent same-state checkpoint restoration ($\tau_B(s; a, a_0, \pi)$) and full-budget net uplift ($\Delta J(B \mid s_0) > 0$) charging complete control/evaluation cost. `#8499` (on `main`) and `#8480` (on the C1 branch) exercise an E1/E2 single-worker wake seam, not checkpoint-fork parity, E3/C2 uplift or C1 schema cutover. |
| Quiet progressive continuation · S2/S4/S7 | Causally blocked prerequisites qualify as quiet pending waits on File/SQLite CLI ([#8491](https://github.com/loopx-project/loopx/pull/8491)); bounded M1 `backup-state verify` and packaged Settings inert File/SQLite inspection exist with `execution_authority_granted=false`; T02 recoverable history working sets ([#8450](https://github.com/loopx-project/loopx/issues/8450)) remain a proposal with zero shipped policy or plugin port | Control-plane, host and recovery owners keep unchanged uncontested turns zero-ceremony, coordinate T02 with C1 and same-capture M2/M3 recovery, and measure full caller/control tax before promoting any context or cadence policy. Source waits and inert audits do not qualify live host cadence, M3 reactivation or fleet scale. |
| Interpretable results and cost · S7/S11 | Unfinished-turn usage requires explicit observation mode; partial native scores do not establish completion. [#7054](https://github.com/loopx-project/loopx/pull/7054), [#7072](https://github.com/loopx-project/loopx/pull/7072) | Benchmark/usage owners qualify request, compaction and retry coverage, then compare matched outcomes and full marginal cost (including control-plane/protocol tax) through the existing measurement model. [#7087](https://github.com/loopx-project/loopx/pull/7087) remains unmerged at `5550e91bab` and does not establish integrated coverage or billing qualification. |
| Trustworthy validation · S10/S12 | Ordinary reads require canonical authority; explicit import/recovery remains available. [#7032](https://github.com/loopx-project/loopx/pull/7032) | Repair stale synthetic consumers through existing real-provider fixtures, retaining behavioral assertions and unmigrated refusal. Attribute failures on the same base/head workload; required full-suite failures remain holds. Do not restore fallback, relax budgets or rerun healthy matrices to manufacture readiness. |

First restore a failing validation path that blocks the selected delivery;
advance the source-to-decision journey with its existing owner rather than
waiting for unrelated RFCs. Then compare accepted outcomes and full costs.
Late verified gains are a positive signal of remaining useful headroom: retain
the best valid artifact and test continuation against a credible alternative.
A flat interval alone is not a stop rule; this signal neither extends a budget
nor establishes a causal advantage. The research RFC owns that comparison.

#### Authority-to-context efficiency tracks: agent impact versus storage engineering

Audits of long-lived, multi-outcome local Goals show two distinct bottlenecks in how durable authority state (`head.projection`, checkpoints, and per-commit deltas) maps into per-Turn context projections (`loopx_turn_envelope_v1`, `context_delivery`, and progressive readers). To focus delivery on net model effectiveness and efficiency without delaying core improvements behind schema rewrites, work separates into two prioritized tracks (these record bounded single-host observations and implementation ordering, not fleet qualification or changed defaults):

- **Track A (Priority) — Agent efficiency and effectiveness optimizations (`#9852` P1-1 KV-cache-first & VerifyTree-gated context delivery):** changes that directly reduce per-Turn prompt bloat, startup read round-trips, duplicate-context cognitive noise, and prefix KV-cache invalidation, governed empirically by `#9508` M1–M3 dual-model microbenchmarks:
  1. *Eliminating KV-cache killers & dynamic prompt surgery:* remove 6–10KB per-Turn dynamic prompt stuffing, random `loopx_<32hex>` profiles, dynamic `--output-schema`/env churn, `session_scope="todo"` resets, and 15-pass mutable `should-run` dict surgery; standardize a frozen Static System Prefix + `<4KB` append-only `TurnDirective` + fixed tool ordering/schema + default `agent` long sessions with KV hit-rate telemetry.
  2. *Intra-envelope duplicate elimination beyond whole-contract equality:* **`#9328` shipped** `outcome_requirements_ref` sharing across acceptance carriers (`work_context`, `agent_todo_summary`, and `planning_horizon`) even when enclosing `goal_objective` summaries differ (preserving exact source hashes and CLI/replan readback). Separately, the existing ordinary quota CLI display projection emits `blocked_priority_fallback_ref = "$.blocked_priority_fallback"` when `heartbeat_recommendation.blocked_priority_fallback` matches the root diagnostic, whereas raw complete Turn decisions (`loopx_turn_envelope_v1`), saved captures, and `--include-detail agent-todos` intentionally retain both inline fallback diagnostics (any remaining duplicates in other decision carriers stay scoped behind the same source-identity rules).
  3. *Startup CLI round-trip compression & grouped `--select`:* **shipped for bounded normal-run CLI openings (`#9253`)**, which inline `work_opening` / `before_work` when the full response fits within `MAX_INLINE_WORK_RESPONSE_BYTES` and page output limits while retaining digest-bound `first_read_command` / `recovery` fallbacks; pair with grouped `--select` (`#9763` merged, `#9833`/`#9843` open) and cold-reread attribution (`#9777` merged) to cut multi-hop `should-run -> context-read` round trips without relaxing required reads or authority invariants.
  4. *Retain and slim VerifyTree-gated monotonic framing (`KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)`):* rather than blanket-deleting folding and prefetch primitives, keep intra-epoch prefixes append-only (`#9213` merged) and gate `FoldToReceipt` / `EpochReset` (`#9262` contract, `#9503` opt-in Todo fold) strictly on leaf `VerifiedScopeIdentity` receipts, zero open obligations, low overlap, and positive net token/prefill amortization ([History working sets](history-working-set-context-policy-v0.md#51-one-projection-owner)).
- **Track B (Deferred engineering track) — Pure storage and capture-transport engineering:** changes that lower local disk footprint, serialization CPU, and write amplification without altering model-facing prompts; sequence behind Track A or on capacity triggers:
  1. *Subtree-hashed / entity-normalized authority snapshots:* evolve monolithic `head.projection` and periodic `checkpoints` JSON blobs (`sqlite_authority_store.ts`, `authority_state_log.ts`) toward entity-level/subtree hashes and bounded checkpoint retention.
  2. *Entity-ID keyed deltas for wide-span array edits:* `arraySpliceOperations` already trims shared prefix and suffix so a single head or middle insertion records only that entry, whereas wide-span reorders (such as moving a tail item to the head) or multi-point edits spanning long ranges re-emit the spanned interior slice; entity-ID keyed patches target those wide-span commit deltas without changing replay proofs.
  3. *Capture-directory deduplication and retention GC:* avoid storing duplicate `decision.json` and identical `delivery.json` copies per Turn and bound retention of completed historical captures in local context-delivery storage.

### Important Areas Outside RFCs and Their Owning Sources

These directly determine whether a long-running team is usable. A directory or README provides an implementation/contract entry, not installed readiness; read availability from `loopx capability list/show` and the selected release.

The [execution, exploration and correction integration guide](../long-running-execution-exploration-and-correction.md)
connects S3/S4/S6/S7/S10/S11 through existing Host, replan, Explore and acceptance
owners. Its source comparison covers existing feedback, scoped wake, managed
native Goal, contract acceptance and source-replayed Explore pages; Direction M1
remains a pure candidate builder. Live adoption after current-basis recovery,
whole-Goal requirement coverage and runtime benefit remain separate qualifications
in the existing milestones; there is no parallel delivery program.

| Area and existing entry | Streams | Next requirement in this roadmap |
| --- | --- | --- |
| [Goal Vision/replan](../../reference/protocols/goal-vision-replan-contract-v0.md), [work graph](../../reference/protocols/task-graph-projection-v0.md), [peer runtime](../../reference/protocols/peer-agent-runtime-v1.md), [supervisor](../../reference/protocols/peer-supervisor-v0.md) | S2/S3 | Exercise dependencies, replanning, acceptance and handoff in one real case; aggregate closeout consumes acceptance facts |
| [Quota](../../quota-allocation.md), [cadence](../../operations/long-task-cadence-policy.md), [attention](../../operations/attention-queue.md) | S5/S7 | Budget exhaustion, deferral and blocking expose next triggers/readback; scale without frequent full-state polling |
| [Material lifecycle](../../reference/protocols/material-lifecycle-architecture-v0.md), [material frontier](../../reference/protocols/agent-material-frontier-v0.md), [authority registration](../../operations/authority-source-registration.md) | S6 | Agents discover roadmap/RFC revisions and record reads; reading grants neither agreement nor authority; archival preserves raw-source ownership |
| [Decision Context](../../../loopx/capabilities/decision_context/README.md), [Reward Memory](../../../loopx/capabilities/reward_memory/README.md), [Semantic Preference](../../../loopx/capabilities/semantic_preference/README.md), [Turn Recall](../../../loopx/capabilities/agent_turn_recall/README.md) | S6/S11 | Distinguish facts/preferences/advice/attribution/authority; scoped recall, expiry and outcome-feedback counterexamples first. Start review learning with the [#5944 Git-owned experience](../../../loopx/capabilities/pr_review_queue/experiences/README.md): preserve machine and maintainer-directed frames, deliver qualified advice to the explicitly opted-in review Agent, then verify current-head adoption and useful review outcomes. Context delivery closes no quality/utility gate; held-out false-blocker, cost and attention controls follow [the existing utility RFC](post-outcome-memory-utility-attribution-v0.md#91-review-learning-pilot-repository-experience-before-utility) |
| [Issue Fix](../../../loopx/capabilities/issue_fix/README.md), [PR Review](../../../loopx/capabilities/pr_review_queue/README.md), [Change Quality](../../../loopx/capabilities/change_quality/README.md), [Integration Branch](../../../loopx/capabilities/integration_branch/README.md), [Change Window](../../../loopx/capabilities/repository_change_window/README.md) | S8/S12 | Engineering caller: issue→implementation→independent review→validation→authorized delivery; source-head drift invalidates old evidence |
| [Explore](../../../loopx/capabilities/explore/README.md), [Benchmark Toolkit](../../../loopx/capabilities/benchmark_toolkit/README.md), [auto-research](../../product/use-cases/auto-research/README.md) | S8/S11 | Second collaboration journey: question/hypothesis→parallel experiments→independent interpretation→successor; no uplift/failure remain valid outcomes |
| [Content Operations](../../../loopx/capabilities/content_ops/README.md), [Periodic Report](../../../loopx/capabilities/periodic_report/README.md), [office operations](../../product/use-cases/office-operations/README.md), [domain packs](../../product/domain-capability-packs.md) | S5/S8 | Public-safe projections feed sinks; separate drafts/review/publish authority/outcomes; generic sinks do not depend on project-private documents |
| [Extensions](../../reference/extensions.md), [runtime catalog](../../integrations/runtime-connector-catalog.md), [host surface](../../reference/protocols/host-integration-surface-v0.md), [skill delivery](../../../loopx/capabilities/project_skill_delivery/README.md) | S4/S8/S12 | Minimal adapter examples match registration readback; test compatibility/upgrade/disable/uninstall; host skills are not another kernel |
| [Computer Use](../../reference/protocols/computer-use-runtime-v0.md), [operator credentials](../../reference/operator-model-credential.md), [private boundary](../../public-private-boundary.md) | S8/S9 | Qualify actual host restrictions and sensitive-operation grants; external text cannot escalate authority; isolate and bound screenshot/log/credential retention |
| [Testing/quality](../../development/testing-and-quality.md), [CI impact](../../development/ci-impact-selection.md), [source correctness](../../reference/protocols/local-state-write-correctness-v0.md), [release readiness](../../product/release-readiness.md) | S2/S10/S12 | Independent expected semantics, real backend/install entry, negative/mutation cases; control validation cost without treating skipped checks as passed |
| [Install](../../guides/installing-loopx.md), [newcomer path](../../guides/newcomer-command-path.md), [design](../../development/design.md), [user guide](../../guides/personal-workspace-user-guide.md) | S1/S5/S12 | First-value path, error recovery, supported platforms, accessibility and bilingual consistency; existing design/first-screen review for UI changes |
| [Public adoption](../../product/public-adoption-loop.md), [scenario gaps](../../product/scenario-capability-gap-map.md), [SaaS assessment](../../product/roadmaps/saas-opportunity-assessment.md), [licensing](../../project/licensing.md), [governance](../../../.github/GOVERNANCE.md) | S12/S13 | Traceable public outcomes/failure feedback; independently qualify commercial hypotheses; existing license/credit/community-authority policies remain authoritative |

[Lark personal follow-through](../../product/use-cases/office-operations/personal-follow-through.md) applies the [manager RFC](capable-manager-semantic-handoff-v0.md) to S1/S5/S6/S8/S9. Common grants, continuation and return use manager acceptance; the profile retains source interpretation and evaluation. The independent proposal is consolidated; the installed private desktop journey remains unqualified and closes no existing gate.

The bounded S6/S8 source-reading slice provides a [read-only MCP adapter for an existing Ego Page](../../integrations/ego-source-reader.md): rendered text, image indices and one indexed rendered image region within configured origins and an exact URL fence. It creates no Session, material authority or browser service. Text/image navigation now has a bounded semantic-content readiness check scoped to primary semantic content rather than an ancillary sidebar article; navigation text alone cannot satisfy it, busy content ancestors still delay extraction, and image reads accept loaded visible pixels without requiring a caption. One native Bot text round read the observed article through its final paragraph and returned streamed progress and the answer in the original conversation; its first-answer latency remains unqualified. Native Bot single-image consumption has also been observed, but neither proves all images or the referenced primary post. Source capture, verification walls, truncation, unloaded images and optional provider setup keep their separate acceptance boundaries; this slice does not close the materials journey.

The bounded S4/S5/S7/S8/S12 [ZCode native CLI provider](../../../loopx/hosts/zcode_goal_mode/README.md)
adds explicit binding, model selection, start/pause/resume/stop and live readback
through the existing CLI and Goal detail drawer. It reuses Core Goal/Agent
identity and quota admission/revocation, isolates the managed session and keeps
the skill facade as default. Packaged recovery now exercises one real API,
bridge and persistent journal owner with a vendor-protocol substitute; matched
shared-off observations preserve schemas, user text and durable effects. This
qualifies that bounded recovery path; per-call hard budgets, live billing, Desktop attachment,
Automations and multi-Agent acceptance remain separate. This closes no G1 or
fleet qualification gate.

Automatic dispatch now has a concrete provider checkpoint in the
[session pause/resume boundary](agent-session-execution-modes-v0.md#pause-resume-and-automatic-dispatch-boundaries):
Pi and OpenCode fence pre-pause checks; OpenCode 2 gates initial dispatch;
Core stop and validated closure disarm provider continuation. Codex Goal Chat
verifies pause readback and rejects late input delivery; Codex App prompt modes
preserve one-attempt stop/verification and unresolved-stop handling. Controlled adapter,
filesystem and CLI qualification remain separate from installed host stop latency
and App-owned heartbeat shutdown. Existing dependency waits retain their owner.
The same chain now rejects malformed external-worker admission, delivers current
source context, and routes correction through the existing typed replan owner;
prompt wake counts no longer authorize replan or self-pause. Source delivery and
recorded decisions still do not establish model adoption or correction benefit.

## 3. Portfolio Milestones, Resource Ordering and Completion

S streams describe ongoing ownership, G milestones qualify a product combination, and R cards specify the current core implementation slices. These are cross-references, not a runtime state machine. Progress is evidence-gated rather than date-promised. Changes in capacity or business priority update canonical Todos rather than assuming every stream starts simultaneously.

| Milestone | Product exit | Required streams / core path |
| --- | --- | --- |
| **G0 Trustworthy baseline** | Discoverable behavior/defaults/qualification; reproduced lost commitments, stale basis, empty success and partial commits repaired with regressions; release-artifact single-Agent loop and unknown costs visible | S1/S2/S7/S9/S10/S12; R1. Merging this roadmap does not complete it |
| **G1 Small-team delivery** | Steward and 2–3 long-running LoopX workers complete two real collaboration cycles with dependent artifacts, peer handoff, recovery, owner correction and independent acceptance; single-Agent path preserved | G0; S3/S4/S5; R2 plus minimum existing R3 path, without waiting for general migration/new store |
| **G2 Recoverable collaboration workspace** | General peer requests/review/return, session continuation and material/direction lineage; frontend/Lark consume the same facts; local durable profile passes applicable qualification | G1; S2–S7/S9/S10; R3/R4/R5. D3 and other explicit promotions remain separate decisions |
| **G3 Shared local/cloud work** | Two real hosts including cloud; authenticated scope, revocation, network failure, shared budget and returning-worker fences; recoverable cross-host dependent artifacts and returns | Relevant G2 contracts; S3/S4/S7/S9/S10; R6 |
| **G4 Hundred-Agent qualification** | Active cohorts 10→30→100+ meet frozen throughput/latency/cost/recovery SLOs; macro-goals converge through direction changes without steward message bottlenecks | G3; R7; S5/S7/S10/S11. A hundred registrations are insufficient |
| **G5 Repeatable adoption and ecosystem** | Independent install/reproduction/upgrade/export/rollback; verified engineering and knowledge/research journeys; recorded support costs, maintenance ownership and pilot outcomes | S8/S10–S13 start alongside G0; bounded adoption need not wait for G4. Commercial services require additional operational/licensing boundaries |

First resource ordering: land `#9852` Hotfix blind-spot closures (`#9848`, `#9849`), then execute `#9852` P0 stabilization (P0-1 single `apps/workbench` TS Daemon stack, P0-2 Keep-Alive IPC / WAL SQLite pool / Outbox / twin deletion halting `s1-wave142+`, P0-3 VerifyTree-backed Two-Tier CI preserving `wait_for_ci=false`) alongside R1 commitments/recovery and G1 small-team qualification. P1 effectiveness & safety (P1-1 KV-cache-first Turn & VerifyTree-gated context delivery, P1-2 Token/USD ledger & loop breakers, P1-3 ACP/OAR host driver consolidation) build directly on that P0 foundation, followed by P2 physical Open-Core split (`P2-1`) and OS-level Turn sandboxing (`P2-2`). Each implementation slice has one primary owner/outcome and explicit dependencies. Work in progress follows actual review/validation capacity rather than filling a board to match Agent count.

Pause/downscope when a design duplicates authority or widens defaults, real-backend qualification is missing, rollback is not independently possible, Verify Tree Loop 1–3 behavior constraints fail, cost/attention grows uncontrollably with scale, benchmark integrity fails, or users cannot explain work and blockers. Preserve facts/receipts, stop affected new admission and repair rules or reduce the cohort. Do not weaken acceptance, remove failed samples, refresh test expectations or rename a stage into completion.

### Near-term local-agent product and launch

**Planning revision: 2026-09-20; proposal, not a release qualification.**
Make the native route approachable as **an open-source personal Agent that uses
an existing local Agent to carry work through to a checkable result**. Start
with developers and research-heavy users who already have a supported Agent
login. One persistent steward is the entry; specialists appear when useful.
This is a bounded S1/S4/S5/S12/S13 delivery of G0/G1 and early G5, not a third
runtime, another roadmap, or a prerequisite for the observer-first route.

“Make your local Agent work like Grok Bot or Muse” is a useful comparison hook.
The primary promise should be “Give your Agent a goal. Come back to the work.”
Use the comparison with the precise supported scope, not “full open-source
replacement”, model equivalence, free inference, guaranteed unattended success,
or an implication of affiliation. Local orchestration does not mean offline
inference or that providers never receive task data. Background work requires
an available execution host; closing a browser is not shutting down a laptop.

#### Research basis and product decisions

Sources inspected on 2026-09-20; vendor descriptions are **stated**, not tested.

| Direct source | Relevant observation | LoopX decision / remaining limit |
| --- | --- | --- |
| [Grok Bot product](https://x.ai/bot) and [launch](https://x.ai/news/introducing-grok-bot) | Vendor describes persistent cloud teammates, shared tools, handoff and returned work | Adopt conversational delegation and visible returned artifacts; local availability cannot inherit the vendor's cloud 24/7 promise |
| [Meta Muse announcement](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/) and [design rationale](https://introducing.muse.ai/) | Vendor describes a persistent main chat, Goals, meaningful proactive updates, rich artifacts and explicit action controls | Make one steward and first useful outcome primary; use deterministic controls for consequential actions and progressive disclosure for tools |
| [Original X comparison](https://x.com/Michaelzsguo/status/2101057424115253645) | One user's account favors Muse's integrated experience over configuring components | Treat as a productization hypothesis, not comparative performance evidence; test first use independently |

The X post was inspected through Ego Lite. Official pages were read; no signed-in
product run or complete demo video was tested. The Muse design page timed out in
the browser; its article was available through web retrieval. Do not infer actual
reliability, privacy equivalence or conversion rates from this investigation.

#### One first-use journey and one flagship result

1. Install the released package using the existing installation owner; open
   `loopx dashboard`. Diagnose Python/Node, the host login, selected model/profile
   and tool readiness in place. A package install alone is not a ready Agent.
2. Guide explicit configuration of eligible runtimes, model accounts, tools,
   budgets and authority. Honor the user's explicit intent; the Agent chooses and
   allocates eligible routes within that scope. A pinned steward/Chat profile is
   binding, while an authorized flexible pool permits autonomous selection.
   Codex and Ark are configurations, not universal preferences. Surface the
   effective choice; never copy credentials, migrate old sessions or silently
   fall back outside authorization. Missing readiness offers a concrete repair.
   Credentials are machine-owned; member allocation and requester grants are
   Goal-owned. The mixed-team showcase must reuse configured runtimes with
   adjustable member counts, show exact resolved models and interpreter readiness,
   and qualify dependent artifacts through independent acceptance and adoption
   before presenting a one-action launch as release-ready.
3. Give the steward a real task without first constructing a team or learning
   Goal/Todo/Turn vocabulary. Preview relevant scope, outputs and resource limits;
   routine already-authorized reversible work proceeds without repeated cards.
4. Deliver a sourced research brief from public documents. Add a contradictory
   or newer source, show an independent objection, the exact revision and check,
   then the requester's adopted synthesis. The first single-Agent result must
   remain useful even when team execution is unavailable.
5. Return the artifact and the next meaningful decision to the original
   conversation. Inspect evidence, change direction, pause or stop the named
   execution scope. Reopen the browser and recover context; stale/disconnected
   work remains explicit. Proactive updates require a material change. A
   returning owner sees the same result, decision and scoped Stop on the Goal
   workspace page, plus the since-last-look delta from its M3.

Use this same episode for the product, a reproducible public sample and the
launch film. Domain-specific research can build on it without making financial
recommendations or transaction authority part of the generic kernel. Engineering
issue-to-reviewed-patch is the next already-owned use case, not a second blocker
for the first research preview. Lark is an optional later transport using the
same session, audience and result owners; first local onboarding must not require
Lark configuration. CLI readback remains part of every claimed local journey.
Merged [#4814](https://github.com/loopx-project/loopx/pull/4814) advances this
optional S1/S5 entry: manager and Goal Lark cards share one canonical team-plan
decision, authenticated delivery bindings and retry recovery. Qualify real
dual-card interaction separately; assignment is not execution, adoption or a
completed research journey. Keep readable results and local first use on the
critical path, then connect that proven journey to the optional Lark entry.

#### Delivery order, owners and release claims

Estimates are elapsed working time from a staffed start, assuming one dedicated
engineer with Agent assistance, shared design/QA support, daily maintainer review,
one macOS + Codex configuration, available model usage and authorized test tools.
They are planning ranges, not measured velocity, SLAs or a promise of all-host
support. A missing dependency moves the date, not the acceptance bar.

| Stage / cumulative target | Complete work and existing owner | Exit / permitted claim |
| --- | --- | --- |
| Narrative and storyboard · 2–3 working days | S1/S5/S13: one audience, one task, first-screen design, 60–90s script, bilingual copy and public evidence plan | Reviewable polished draft; label concepts and replays. No runnable-product claim |
| Recorded product preview · 5–7 working days | R2/R3 + S5: reuse merged collaboration and host-tool authorization, run one reproducible L1 correction; refine the actual result and evidence view | Packaged frontend plus CLI show exact-version objection/revision/acceptance/adoption, intervention and scoped stop. Record an actual run; no synthetic activity presented as live |
| Focused public alpha · 2–3 weeks | S1/S4/S12: release-package onboarding, intent-respecting steward/Chat selection, readiness repair, single-Agent fallback, restart/reconnect and useful result return; S5 supplies focused team view | Freeze five independent clean-install attempts before testing; at least four reach the first useful result without maintainer shell intervention, all failures retained. G1's two real cycles must pass before advertising continued team collaboration |
| Repeatable beta / full launch kit · 4–6 weeks | S4/S5/S10/S12/S13: upgrade/rollback, revoke/unavailable/quota recovery, pilot-driven UX, measured cost and support; qualify optional Lark separately | At least three independent users repeat a task on another day; publish denominator, interruptions and limitations. Each advertised platform/transport has its own release-artifact evidence |

Suggested alpha usability targets, to freeze before recruitment: setup within
10 minutes after documented prerequisites and authentication; first useful
artifact within 15 minutes for the bounded sample task at a declared budget.
These are proposed targets, not current performance facts. Report both complete
onboarding time (including prerequisites/login) and the post-readiness interval;
authentication or environment failures stay in the funnel. A small pilot is
feedback, not statistical reliability or product-market fit.

The [independent App first-use/repeat-use protocol](../../product/use-cases/steward/first-use-evaluation.md)
prepares the five-slot freeze sheet, ordinary GQ01 handout, independent oracle
and separate onboarding/result/attention/cost observations. It reuses existing
optional first-run/usage-story intake and keeps failed or absent trials in the
denominator. This is preparation only: execution waits for a qualified pinned
package and consenting participants; no cohort result or recruitment is claimed.

The critical path is usable evidence presentation → a reproducible real episode →
packaged first-use repair → independent reproduction. As of 2026-09-21, #4762 and
#4811 are merged; #4811 records native Codex MCP execution and a real-model
correction lifecycle. The earlier MCP approval block is resolved. This evidence
does not establish a released first-use journey, two continuing cycles or a
polished launch film. Reuse those owners and canonical Todos; qualify the actual
release package and record the episode through its frontend before publishing.
Never disable approvals globally to obtain a recording.

The first launch does not wait for hundred-Agent scale, a new state provider,
full 3D, all hosts, mobile-native shells, a connector marketplace, payment/booking
or teach-by-demonstration automation. Those retain their existing owners and
independent demand/qualification. Do not divert R1 reliability work to them.

#### Presentation and launch assets

The signature moment is **the conclusion changing because a peer found better
evidence**. A precise command surface holds conversation, result and decisions;
stable spatial stations and event-local motion make the exchange legible. Show
before/after claims, cited sources and the accepted adopted version. Keep one
focal event, an accessible list, reduced motion and honest quiet/failed states.
No ambient animation or Agent count substitutes for work. Follow the existing
[design contract](../../development/design.md); actual public first screens
follow the repository first-screen evidence rule, with the concrete viewport
in the PR description rather than a routine extra approval round.

Prepare one consistent kit: a 60–90s real-run film with disclosed time cuts,
a 15s excerpt, three annotated product screenshots, an accessible replay marked
historical, bilingual launch article and short social draft, one install/try
path, a supported-version/cost/privacy/availability FAQ, and a public-safe sample
with expected output, correction input and recovery steps. Draft these alongside
implementation, then replace placeholders with qualified evidence. Present the
user's request, returned result and correction first; configuration details
belong in setup help. Take the product screenshots from the packaged
[Goal workspace](goal-workspace-surface-v0.md) once its M1–M2 slices ship:
masthead and vitals, work by owner with one decision, and a returned result
with its separate acceptance state. Its composition study stays labeled
synthetic and cannot substitute. Publication is separate from preparing the kit.

Each release sentence must trace to the tested package/version, entry point and
user-visible result. “Open source” describes LoopX under its existing license;
models, paid usage, third-party connectors and hosted infrastructure keep their
own terms. No license change, public post, live service provisioning or permission
expansion follows from this roadmap revision.

### Cross-Domain Measurement and Validation

| Dimension | Shared definition | Minimum evidence |
| --- | --- | --- |
| Outcomes/convergence | Accepted-outcome rate, Goal closeout quality, invalidated-artifact rework; separate no uplift, failure and unknown | Independent verifier/acceptance owner; complete failure denominators, Goal/input versions |
| Collaboration/continuation | Adoption latency, dependency waits, first useful action after handoff, original-route return fulfillment, duplicate protected effects | Request/work/artifact/receipt lineage; refusal, source loss, interrupted replay and old-lease counterexamples |
| Human attention/UX | Time to first useful outcome, interventions/decisions per accepted outcome, time to locate blockers | Real local/Lark journeys, explicit authority boundaries and untested entrypoints |
| Resources/scale | Host/provider concurrency, queue p50/p95, successful throughput, tokens/cost/storage, cost per outcome | Separate observed/estimated/unknown and registered/active; frozen load/budget/price source/sample window |
| Reliability/security | Stale/unauthorized rejection, duplicate effects, RPO/RTO, recovery latency, isolation/deletion results | Fault injection plus isolated real backend/hosts; restore and credential-revocation drills |
| Engineering/adoption | Compatibility/upgrades, module/bridge simplification, reproduction time, independent first/repeat use, support cost | Released artifact rather than source alone; redacted traceable cases/feedback; installs do not establish PMF |

Do not invent unmeasured performance targets. Before each experiment/pilot, its owner freezes thresholds, baseline, budget, stop conditions and evidence scope. A post-result threshold change belongs to a new experiment. G4 correctness requires no duplicate protected effects or stale/unauthorized commits; performance and cost thresholds require separate measured qualification.

Operational status used by post-writeback sinks must stay distinct from repository
publication audits. A Goal Channel gate decision still reads current Goal and
quota state, but a repository-wide public-boundary scan belongs to explicit
`loopx check`/premerge validation, not every `refresh-state` notification
attempt. The local status APIs already use this separation. For the next
long-history qualification, measure the full `refresh-state` and `quota
spend-slot` paths separately: lock wait, history/receipt readback, state
projection, optional sink work, and result delivery. Keep the required
authority and privacy checks; optimize repeated reads only with equivalent
positive, negative, retry, and stale-generation outcomes. A fast sink no-op
is not evidence that long-history status and quota admission meet G4 SLOs.

## 4. Every RFC: Ownership and Next Step

This maps the primary RFC inventory through the date in the header, counting
language mirrors once. The architecture status still uses the separately named
audit baseline. Accepted, partial, research and Held directions remain visible
without making every row active work. Status is based on RFC/reference
inspection and selected source checks; full runtime qualification of every
subsystem was not performed. Section 8 records the focused audit.

| RFC | Stream | Current boundary | Next slice / acceptance |
| --- | --- | --- | --- |
| [Complete State Recovery and Controlled Reactivation v0](complete-state-recovery-v0.md) | S2/S10 | Accepted; backup create, configuration-only isolated recovery, and bounded M1 `backup-state verify` + packaged Settings/Capability Center inert File/SQLite audit (`execution_authority_granted=false`, v0 held) exist; M2 capture consistency and M3 reactivation do not | M2: capture-consistency and byte/quiescent-checkpoint invariants; M3: recover one packaged local File/SQLite Goal, continue unfinished work, and record recovered/lost work, human cost, holds, owner reuse, and zero protected duplicate operations |
| [Verifier Hook Co-Design (v0)](verifier-hook-co-design-v0.md) | S2/S4/S6/S11 | Accepted; bilingual RFC, TypeScript interface and executable contract fixture shipped ([#9262](https://github.com/loopx-project/loopx/pull/9262)), defining `VerifiedClose` (`KeepRaw -> FoldToReceipt -> EpochReset`), out-of-tree Oracle vs. Yardstick separation, and L0–L2 capability tiers; out-of-tree BYOC Domain Verifier isolation shipped ([#9570](https://github.com/loopx-project/loopx/pull/9570)); opt-in Todo-unit folding shipped in [#9503](https://github.com/loopx-project/loopx/pull/9503). Default enablement, additional hosts and end-to-end consumer qualification remain open | Converge runtime `VerifiedClose` / `task_postcondition` and folding gates onto `VerifiedScopeIdentity` receipts; qualify installed-host L0–L2 hooks, missing/stale receipt refusal, and matched Stop-Hook counterfactuals |
| [Verify Tree: Layered Verification for Semantic State Machines and System Evolution v0](verify-tree-v0.md) | S2/S3/S10 | Bounded Turn settlement recovery and local conformance exist. Cross-domain composition and runtime fold gates await qualification | P1: one typed boundary, then ownership/writeback/settlement fault sequences and conditional progress; production entrypoint and real-backend evidence |
| [Agent Loop Effect Interpreter](agent-loop-effect-interpreter-v0.md) | S2 | Accepted; core implemented, adoption continues | P0: reuse effect/recovery, cover R1 partial commits; retain domain-local replan ACK |
| [Controller / Executor and Unified Work Contract](controller-executor-unified-contract-v0.md) | S2/S4/S6/S7/S11 | Design only; schema cutover and dual-session behavior unimplemented | P1: C1–C9 converge one contract, exact differential context, role binding, shared lifecycle and benchmark/App adoption; require independent outcomes and complete costs before default promotion |
| [Recoverable History Working Sets and Context Policy Extensions v0](history-working-set-context-policy-v0.md) | S2/S4/S6/S8/S11 | Accepted; opt-in (`default-off`) Stage-then-Swap EpochReset (`#9213`), Todo semantic-unit folding (`#9503`, consolidated to single TS owner in `#9947`), Agent-proposed context strategy (`#9864`/`#9963`), and source/resume/prefix hardening (`#9672`/`#9676`/`#9711`/`#9714`/`#10140`/`#10210`) shipped on `main`; `#8450` closed. Async LLM summarization (`HistorySummaryProvider`), M3 plugin ports, M4 hierarchy, and end-to-end full-cost qualification remain unimplemented / deferred | Under `#9852` P1-1, retain and slim VerifyTree-receipt-gated `KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)`, pair with frozen Static System Prefix + `<4KB` `TurnDirective` + grouped `--select` (`#9763`/`#9833`/`#9843`), and qualify via `#9508` M1–M3 dual-model microbenchmarks before any promotion or deferred LLM-summary/plugin expansion |
| [Mechanism Convergence and the Experience Reuse Loop (v0)](mechanism-convergence-and-learning-loop-v0.md) | S6/S7/S11 | Accepted; Partial source linkability exists; empirical C1 / `#9508` / `#9777` measurements record `+11.2%–+40.5%` wall-time overhead and `+304.7%` first-2h uncached tokens on context paging; method uplift and target convergence architecture remain **Proposal** / unqualified | Execute `#9852` P1-1 KV-cache-first Turn & VerifyTree-gated context delivery, evaluate via `#9508` M1–M3 behavior-before-cost dual-model suites, and prove feedback adoption and net full-budget uplift before calibrating/learning allocation |
| [Monorepo Distribution and Small-Kernel Runtime Composition (v0)](monorepo-distribution-split-v0.md) | S2/S8/S12 | Accepted design. Builds exist for Core, Workspace and selected capability wheels. The split metapackage installs the matching [CLI compatibility wheel](../../../packages/loopx-cli-compat/README.md). | Qualify the selected package and CLI path on a clean install. Full R1 recovery and cost qualification, M3 split publication and D1–D7 remain open under [#5072](https://github.com/loopx-project/loopx/issues/5072). |
| [TypeScript Control-Plane Migration Direction v0](typescript-control-plane-migration-v0.md) | S2 | Accepted; whole-transaction migration active | P0/P1: under `#9852` P0-2, halt mechanical `s1-wave142+` single-RPC leaf wrappers, land `#9850` Keep-Alive IPC + WAL SQLite pool + Outbox, cut over hot paths (`quota should-run`/`status`/`todo`) deleting `47` `.py/.ts` twin pairs; R1–R4 hot transactions with T0–T4 caller/deletion/cost evidence |
| [Semantic Vocabulary Convergence and Commit-Time Drift Checks (v0)](semantic-vocabulary-convergence-v0.md) | S2 | Accepted; registry/inventory/drift and subsequent typed slices exist | P1: converge by semantic role and active producer/consumer; no name-based enum merging; review schema changes separately |
| [LoopX Shared Control-Plane Authority and Pluggable State Providers (v0)](shared-goal-authority-state-provider-v0.md) | S2/S3/S7 | Accepted; stores, local transactions and service-admission foundations exist | P1→P2: R5 local D1–D3 (including P0-2 persistent `DatabaseSync` WAL pool + transactional Outbox), R6 authenticated hosts; real backend/soak/recovery before promotion |
| [Shared Goal Alignment and Governed Amendment Protocol (v0)](shared-goal-alignment-and-governed-amendment-v0.md) | S3 | Accepted; Stage 1/2 and bounded local root/template commit; generic adoption incomplete | P1: #3836 governed acceptance amendments and peer adoption; R4 CAS/lease impact, conflicts and lost-response receipts |
| [Goal contract evolution and bounded working context v0](goal-contract-evolution-v0.md) | S3/S5/S6/S7 | Proposal; objective revision and additive outcomes remain separate on main | R4/R5 M1: full-Goal correction with exact retention, bounded complete reads and packaged recovery; M2 unified changes/peer adoption; S11 and R6/R7 qualify behavior, shared authority and complete cost |
| [Persistent Goal outcome refinement v0](goal-outcome-refinement-v0.md) | S1/S3/S5 | Accepted; installed/model adoption and comparative benefit remain unqualified | Preserve cumulative outcomes across Goal acceptance and replanning; verify real-model adoption and EdgeBench outcomes separately |
| [Design follow-up: Goal continuity across restart and replacement](goal-immutability-coherence-defense-v0.md) | S2/S3/S10 | Accepted (non-normative deferred design follow-up); no new runtime contract | Keep scenarios owned by Goal instance, direction, amendment and handoff RFCs without creating a second state owner |
| [Goal Instance Identity and Orphan Recovery (v0)](goal-instance-identity-and-orphan-recovery-v0.md) | S2/S3/S4 | Accepted; partial source-session lifetime and binding-owner implementation (`#5389` quota); activation, orphan recovery and product acceptance remain held | Complete remaining binding/effect fences and old-writer compatibility in R5/#5206 before activating identity or orphan recreation |
| [Goal Direction Baseline (v0)](goal-direction-baseline-v0.md) | S3/S6 | Accepted; material read-model proposal | P1: #2831 direction-material revision to acceptance basis linkage; same-Agent/current-revision fixtures |
| [Goal Artifact Lifecycle Projection (milestone / guard / next-transition) v0](goal-artifact-lifecycle-projection-v0.md) | S3/S5 | Accepted; read-model proposal | P1: derive milestone/guard/next transition from typed facts; no process engine |
| [App conversations and reusable asynchronous work delivery](app-conversation-and-async-inbox-v0.md) | S1/S3/S5 | Accepted; conversation-entry repair shipped; full managed/attached App journey unqualified | Qualify one App request → owner work → adopted correction → recovery → returned result under `#9852` P0-1 single-workbench convergence |
| [Capable Agent Manager and Semantic Work Handoff (v0)](capable-manager-semantic-handoff-v0.md) | S1/S3 | Accepted; shared request assessment/Core-link context and scoped worker linking qualified; M1–M4 not fully qualified | P0→P1: owner → steward → managed Agent authority inheritance, receiver-owned planning, actual work and original-route return in R1/R2 real teams and R3; continuation matrix and A1–A20. An authorized steward group retains its owner's managed read/effect scope; do not reduce it merely because the entrypoint is external |
| [Steward Unified Entry — Extending the Steward Across Every Session and LoopX Goal (v0)](steward-unified-entry-v0.md) | S1/S3/S4/S5 | Accepted; **Proposal** only (reuses shipped `#9320` cache and Goal monitor foundations) | Qualify S1–S4 and A1–A10 across non-Goal Workbench threads, fenced `session_handoff`, Lark Topic Lanes, and progressive Goal escalation under `#9852` P0-1/P1-2 |
| [Manager runtime profile v0](manager-runtime-profile-v0.md) | S1/S4 | Accepted; private Codex profile exists, general qualification incomplete | P0: real tools/session/recovery and scoped authority; runtime labels do not qualify behavior |
| [DSH / Pi: L1 Observation and Managed Runtime Selection](harness-selection-dsh-pi-v0.md) | S4 | Selection record; bounded runtime/team-card evidence | P0: R2 on qualified bindings; qualify harness/model/profile/host separately, not from one smoke |
| [Explicit Todo continuation: Stage A](cross-session-memory-substrate-v0.md) | S3/S6 | Stage A shipped; filename does not imply general memory substrate | P1: R3 reuses prepare/inspect/adopt; retain same-host/unleased limits until replacement qualifies |
| [Agent Session Execution Modes (v0)](agent-session-execution-modes-v0.md) | S4 | Accepted; partial attached binding/broker/fence | P0→P2: one executor per binding, managed supervision, then cross-host admission; no implicit mode changes |
| [Session and Quota Fabric for Single-Workbench Convergence (v0)](session-and-quota-fabric-v0.md) | S4/S5/S7 | The domain RFC changed its frontend direction in [#9890](https://github.com/loopx-project/loopx/pull/9890). Workbench is the intended sole local interactive host. L0 retains single Core authority, fail-closed host discovery, opaque profile IDs and Turn/lease fencing. Full Goal CRUD and consumer migration still need end-to-end qualification | Preserve L0 opaque quota, SSH host catalog, and Turn/lease-fenced handover invariants while converging UI/daemon onto `apps/workbench` TS Daemon (`P0-1`) and unified Token/USD quota ledger (`P1-2`) |
| [Single-Owner Local Daemon (v0)](single-owner-local-daemon-v0.md) | S4/S10 | Accepted; Desktop ownership repair does not establish loopxd | P1: converge onto `apps/workbench` persistent TS Daemon (`#9852` P0-1) with service-profile owner/readiness/drain/restart; no second scheduler |
| [Preserve the Selected Runtime During Rollback v0](self-update-explicit-runtime-route-v0.md) | S4/S12 | Accepted; #8470 bounded rollback route propagation and bounded failed-check CLI output implemented | P1: installed rollback qualification kept distinct from isolated rollback and production store recovery |
| [LoopX Desktop Execution Frontends v0](desktop-execution-frontends-v0.md) | S4/S5 | Accepted; attached/managed/UI foundations, full journey unqualified | P0→P1: converge onto `apps/workbench` + thin Tauri shell (`#9852` P0-1); qualify packaged settings→binding→team→correction→recovery→return; retain direct worker conversations |
| [Goal Channel Collaboration v0](goal-channel-collaboration-v0.md) | S5 | Accepted; partial Lark vertical shipped | P1: qualify team card/return/idempotency/audience; distinguish Goal channels from Agent session bindings |
| [Provider-Neutral Turn-Start Inbox Hook v0](provider-neutral-turn-start-inbox-hook-v0.md) | S3/S8 | Implemented with explicit configuration | P0 hardening: bounded read→semantic triage→ACK/replay; preserve default-off and private provider cursors |
| [Provider-Neutral Post-Writeback Capability Hooks v0](provider-neutral-post-writeback-capability-hooks-v0.md) | S3/S8 | Accepted; first periodic-report vertical implemented | P1: R3 return/successors reuse durable intent; isolate hook failure, no primary-transaction coupling/direct effects |
| [Agent IM, LoopX, And OpenViking Collaboration v0](agent-im-openviking-collaboration-v0.md) | S3/S6/S8 | Accepted; three-owner integration unqualified | P1/P2: separate IM delivery, LoopX work authority and OV context; reconnect/revoke/source-loss cases |
| [External Evidence Research Capability v0](external-evidence-research-capability-v0.md) | S8/S11 | Accepted; typed Core/CLI implemented; [bounded host-method and public-scope connector reuse exercised](ledger/external-evidence-research-capability-v0/2026-10-11-host-provider-reuse.md) | P1: qualify provider revoke/failure/recovery, authenticated scope and real frontend/Lark delivery through the existing shared projection |
| [Automatic Execution Admission v0](automatic-execution-admission-v0.md) | S7/S2/S4 | Accepted; typed local policy/admission and M3 settings candidate, host promotion pending | P0: App floor/schedule readback; M3 ordinary single-Save settings with optional notes, inheritance/conflict/readback acceptance; next-eligible/wait parity and M2 host/hook qualification remain separate |
| [Per-Goal Usage, Token, and Cost Surfacing v0](goal-usage-token-cost-v0.md) | S7/S5 | Accepted; Codex aggregate/cost display slice exists | P0 observation→P1 provider coverage & `#9852` P1-2 real Token/USD/wall-clock ledger: unknown is not zero, deduplicate accounting, price source/freshness; usage grants no budget |
| [Intelligent Review and Dynamic Presentation Surfaces v0](intelligent-review-presentation-surfaces-v0.md) | S5 | Accepted; action/attention verticals and local delivery-chain/acceptance review implemented | P1: cross-channel disclosure and governed amendment/settlement review; local visibility does not qualify G2 |
| [Goal Workspace Surface v0](goal-workspace-surface-v0.md) | S5/S7 | Accepted; composition proposal over shipped Overview, Tasks, W1 map, usage, acceptance readback and lifecycle stop | P1: M1 persistent masthead with Stop readback and vitals with normative window/coverage/unknown semantics; M2 work by owner, all-work rail and shared selection inside the converged `apps/workbench` surface (`#9852` P0-1). First-screen evidence in the PR description before default adoption; no new authority, Todo field or lifetime usage |
| [Live Team Workspace v0](live-team-workspace-v0.md) | S5/S3 | Accepted; partial bounded team inspection and Goal Chat comparison (`#4828`) shipped; managed non-Chat readback and spatial streaming remain unqualified | L1 real objection→revision→acceptance→adoption in packaged UI, then L2 two-cycle coordinator acceptance and L3 bounded display scale |
| [Human Attention Wishlist v0](human-attention-wishlist-v0.md) | S5/S11 | Accepted; Held | P3: reopen only on repeated second real need; sidecar cannot alter gates/quota/scheduling |
| [Human-confirmed domain operations (v0)](human-confirmed-domain-operations-v0.md) | S8/S9 + R2/R3 | Accepted; canonical operation seam exists, managed native transport under owner review | Qualify source-context vs admitted-executor separation, exact human approval→one-shot consumption→domain evidence→original-route return; owned Turn/delegation need not await Desktop authentication. Live approval/effect/wakeup remain unqualified; finance provider stays separate |
| [Provider-side authorization at effect acceptance (v0)](provider-effect-acceptance-v0.md) | S8/S9, supporting S2/S4 | Accepted design only; no runtime integration or qualified provider | M1: controlled provider and deterministic revoke/crash/replay conformance; strict production wiring remains gated by exact Goal lifetime, receipt retention and independent provider qualification |
| [Agent Judgment and Optional Independent Assessment — Jev as a Candidate (v0)](optional-semantic-assistance-jev-v0.md) | S6/S11 | Accepted; research **Proposal** only; no model qualification or automatic correction established | M0 discussion intake only; any follow-on uses existing domain owners, held-out calibration and complete-cost gates without new runtime authority |
| [Research Exploration Control Plane v0](research-exploration-control-plane-v0.md) | S11/S3 | Accepted; partial M2 composition/successor; §11.5 result/adoption refinement proposed | P1: one real provider result -> scoped interpretation -> adopted step/successor, exact lineage/shared write gate and packaged readback; qualify shadow before opt-in, retain composition gaps; defer inference and M4 portfolio ranking |
| [LoopX × LayerFS Engineering Exploration and Evaluation v0](layerfs-engineering-exploration-evaluation-v0.md) | S4/S8/S11 | Proposal; no integration or benefit claim | Bounded experiment: real environment fork/handoff/clean export, then matched warm-worktree and control-policy comparisons; preserve existing research-state/authority owners, count complete cost and negative results; no new priority or default |
| [Provider-Neutral Sandbox Snapshot and Fork SPI v0](provider-neutral-sandbox-snapshot-fork-spi-v0.md) | S4/S8/S11 | Proposal; M0 pytest conformance suite over `replay_runtime`, no microVM runtime integration | Extension-hosted opt-in `pause`/`resume`/`snapshot`/`fork`/`destroy` SPI externalizing LoopX leases/receipts, mapping `SandboxFidelityTier` onto `ReplayFidelity`, and gating M1–M3 live provider/counterfactual trials |
| [Hierarchical Agent Stride Control v0](hierarchical-agent-stride-control-v0.md) | S11/S7 | Accepted; M1 observation and source-level replan decision followthrough; adaptive policy/continuation unqualified | P2: §7.6 mechanism/evidence scope review -> actual probe/adoption/full cost; §7.7 same-state continuation and recovery before adaptive promotion. Preserve per-Turn settlement and authority; no forced-hour pivot or default cadence change |
| [Joint Target, Yardstick and Stride Decisions v0](target-yardstick-stride-decisions-v0.md) | S3/S6/S11 | M1 source path, #8382 cited-measurement canonical-prefix reuse and #8385 bounded Stride Explore/reversal projection present; #8441/#8461 budgeted planning and three-stage learning boundary proposed; numerical fidelity, adoption and matched gain ($\Delta J(B \mid s_0) > 0$) unqualified | P1: keep quiet ordinary Turns zero-ceremony; use existing Stride/Yardstick owners for a [budgeted EdgeBench pilot](long-horizon-harness-benchmark-research-program-v0.md#edgebench-budgeted-planning), then full-budget benefit; calibrated/learned allocation follows evidence. M2/M3 retain scoped neighborhood fidelity, adoption and complete outcome/cost qualification before promotion |
| [Goal-scoped Capability Portfolio v0](goal-scoped-capability-portfolio-v0.md) | S1/S3/S6/S8/S11 | Accepted; read-only settings/context inspection slice | P1: correction→fresh-session decision across existing owners, then demand-driven composition and measured method evolution; no universal memory database or second opt-in |
| [Post-Outcome Memory Utility Attribution v0](post-outcome-memory-utility-attribution-v0.md) | S6/S11 | Accepted; Stage 1 verified-outcome binding | P1 read-only reducer→P2 pilot: distinguish recalled/applied/utility, no automatic ranking change |
| [Obelisk Session Evidence Provider v0](obelisk-session-evidence-provider-v0.md) | S6/S8 | Accepted; optional read-only evaluation | P2: explicit gap recall with resolvable provenance/access, off-path parity; no work authority |
| [Frontier Science Research Program v0](frontier-science-research-program-v0.md) | S11 | Accepted; ten-track research proposal | P2: sequential evidence/continuation/stride first; T01–T10 use existing owners and frozen experiment/promotion gates |
| [Long-Horizon Harness Benchmark and Research Program v0](long-horizon-harness-benchmark-research-program-v0.md) | S11 | Accepted; active six-benchmark research program; #8441/#8461 §8.7 budgeted-planning protocol and #8499 `main` EdgeBench `--worker turn-resume` single-worker wake-recovery seam integrated (#8480 C1 branch validation; E1/E2 seam only; E3/C2 uplift open) | P1 ongoing: native ALE/LHTB/DeepSWE/StartupBench/LoopsBench/WideSearch outcomes, `#9508` M1–M3 dual-model microbench, quiescent same-state checkpoint counterfactuals ($\tau_B(s; a, a_0, \pi)$) and full-cost $\Delta J(B \mid s_0)$ comparisons; research runners outside product runtime |
| [Benchmark Study Upload and Dashboard Projection v0](benchmark-study-upload-dashboard-v0.md) | S11/S5 | Accepted; manifest/upload projection proposal | P2: compact public-safe study→readback; native score authority; explicit upload opt-in |
| [Long-Running Agent Reliability Diagnostics and Governed Delivery v0](long-running-agent-reliability-diagnostics-governed-delivery-v0.md) | S10/S13 | Accepted; default-off L1 prototype/DSH event adapter exist, P0 unqualified | P1: C0 adapter fidelity/C1 non-interference/overhead; then L2 advice/L3 seams/L4 adoption |

The shared-authority [evidence companion](shared-goal-authority-state-provider-v0-evidence.zh-CN.md) belongs to S2/S10 backend/soak qualification. The [template](TEMPLATE.md) and [index](README.md) are S12 maintenance contracts, not additional product capabilities. Every new primary RFC adds a row; retirement/merger preserves a successor pointer. Historical filenames never raise delivery maturity.

## 5. Multi-LoopX-Agent Architecture and Collaboration

```mermaid
flowchart TD
  UI[Local frontend / Lark] --> M[Persistent steward Agent]
  M --> C[Shared requests / assessments / results]
  C --> K[TS Goal / Todo / lease / quota / effect owners]
  K --> A[Selected authority provider]
  K --> H[Managed supervisor / attached adapter]
  H --> L[Local Agents]
  H --> R[Cloud Agents]
  L --> K
  R --> K
  K --> C
  C --> O[Durable outbox / audience projection]
  O --> UI
```

This is the target dependency graph, not a claim that every seam exists.

| Boundary | Owner / placement | Forbidden substitute authority |
| --- | --- | --- |
| User intent and shared amendment | Alignment RFC's Goal intent/amendment owner | Chat summary, plan digest, manager persona or provider revision authorizing an amendment |
| Work, dependencies, claim, lease, quota and terminal state | Existing typed control-plane bounded contexts | Manager task DB, Python decision mirror or host-local work truth |
| Request, receiver assessment and result relationships | Collaboration boundary converged from `manager_context`; shared by manager→worker and worker→worker | Treating sent as adopted/completed or copying the Todo state machine |
| Processes and sessions | Session mode plus actual host adapter/supervisor | Presence-based takeover or implicit managed/attached switching |
| Persistence and cross-host admission | `AuthorityStore` and selected provider/service | Agents writing databases directly, or placing arbitrary Goal state in the coordination head |
| Presentation and return | Packaged frontend, Lark adapter and existing outbox | Independent frontend/Lark copies of plans, permissions or execution truth |

This change adds no capability/provider. R1/R3 should extend existing work-items/collaboration ownership; runtime profiles reuse `manager_runtime`, executor choice reuses `steward_executor`, and sessions reuse the current controller. Independently distributed cloud adapters belong in extensions/packages; generic registration/lifecycle belongs in `loopx/extensions/`. Each implementation PR records its placement rationale first.

Steward coordination permits logical goal decomposition, priority suggestions, delegation and synthesis. `peer_v1` does not prohibit that product role; it prohibits the role conferring unilateral writes, preemption or elevated authority. Macro-goals spanning Goals use existing Goal relationships and scoped requests. Where cross-Goal dependencies or aggregate acceptance lack an owner, deliver a bounded contract with a real caller first, not a global scheduling DSL.

The lead may be an existing attached Agent or a managed Agent; an authorized
worker can coordinate another level through the same operations. Separate Agent
creation/reuse, session attach/start, communication and work acceptance. The
[session RFC](agent-session-execution-modes-v0.md#reusable-agent-operations-and-continuation-ownership)
owns this common lifecycle and the single continuation owner per binding;
the [frontend RFC](desktop-execution-frontends-v0.md#agent-scoped-bot-ingress-modes)
owns inbox/queue/steer delivery, and the handoff RFC owns receiver adoption and
hierarchical return. These are proposed integration requirements, not a new
runtime, provider guarantee or permission default.

Agents choose and revise the work graph. Generic host services enforce admission,
dispatch, budget and recovery without encoding business phases. Qualify local and
cloud managed work against one governed Turn contract first, while retaining
native Goal and same-session driver profiles as distinct qualified paths. A
team's total resource allowance is not copied to each child coordinator.

The next R2/R3 integration should qualify one reusable contract chain, rather
than add more coordinator-specific tools: effective profile/context resolution
and registered/resident/active readback ([session RFC](agent-session-execution-modes-v0.md#effective-launch-context-and-recoverable-presence));
request identity independent of creation ancestry and recoverable requester
results ([handoff RFC](capable-manager-semantic-handoff-v0.md#request-identity-and-result-routing-across-a-team));
and delivery intent independent of wake admission ([frontend RFC](desktop-execution-frontends-v0.md#delivery-intent-does-not-choose-the-wake-policy)).
Reuse current operation, request, ingress and outbox owners. Prioritize sibling
requests, coalesced inputs, interrupted/no-answer members and result-commit versus
notification restart races before residency optimization. These are proposed
acceptance refinements, not new runtime guarantees or changes to G1–G4 gates.

The next reusable conversation checkpoint, with the steward as first adopter, is the original conversation itself: a
question receives a proportionate, readable result; genuine work events remain
inspectable; stop and correction affect the right Turn; a substantive request
reaches a context-affine active Agent; and its assessed, evidenced conclusion
returns to that same frontend or Lark audience. The [presentation RFC §8.8](intelligent-review-presentation-surfaces-v0.md#88-reusable-conversation-work-surface) owns the shared interaction; [manager RFC §5.14](capable-manager-semantic-handoff-v0.md#514-steward-adoption-of-the-reusable-conversation-work-surface) owns the steward adoption and A21–A24 journey. Deliver it through the existing
Chat, session, collaboration and presentation owners as R2/R3 integration work.
Do not call a candidate catalog, spinner or queued inbox receipt a completed
worker handoff. This checkpoint does not lower R1–R3 or G1 gates.

Observed native command-output and MCP-progress notifications now refresh the
existing Chat work step and bounded Lark post, without persisting their text or
inventing activity during silence. See the same presentation checkpoint for
coalescing, source isolation and the remaining packaged timing/stop/recovery
qualification; this source repair does not close R2/R3.

CLI and MCP receiver inbox guidance now composes the existing shared conversation answer
instruction, making the verbatim requester-facing use of report text explicit.
It preserves requested depth, evidence and material failures; it adds no
summarizer, result schema or transport rewrite. R3/S5 still require actual
original-audience qualification: guidance alone does not establish readable
receiver results or a completed handoff.

The [ordinary workspace write checkpoint](app-conversation-and-async-inbox-v0.md#ordinary-workspace-writes-default-and-revocation-checkpoint)
adds default project writes under the host grant, explicit read-only launch/App
settings and actual Codex sandbox enforcement on start/resume. It reuses the typed
conversation owner and has no hidden Goal or manager permissions. Synthetic
Core/HTTP cases and a real host note-edit canary do not establish installed Lark
workflow readiness or activate a project's Material Lifecycle adapter. R3/S5
still require original-audience write/readback, revoke/recovery and IM qualification.

### Attention-cost acceptance: create, connect, collaborate, understand

The [public-safe golden-query pack](../../product/use-cases/steward/golden-queries.md)
is the next product evaluation target, not a statement of current support.
Users should express a short outcome or correction without finding Agent IDs,
repeating known constraints, chasing work or transporting results themselves.
Keep valuable learning, deliberate choices and necessary approvals separate
from avoidable coordination. Preserve direct conversations with long-term owners.

P0 starts at the entry: a creation request cannot disappear after submission;
Goal creation, reuse of an existing Agent and authorized new-worker setup have
observable outcomes. Then qualify R3/M2/M3 routing **alongside** R2 adoption:
responsible receiver, actual work, exact artifact use, independent acceptance,
and synthesized return to the initiating conversation. A registration is not a
live binding; a missing catalog row is not proof that no suitable owner exists.
Use scoped discovery and permitted recovery before requesting manual IDs.
Private-owner discovery is broad by default across registered local resources
and authorized connected sources; a delivery allowlist, missing live binding or
bounded first page must not hide an otherwise visible responsible Agent.
Sender-bound local context delivery now defaults to active registered recipients
across Goals, with current/future registration and explicit revocations resolved
by the shared TS source owner. Selected-audience enrollment remains explicit;
this is neither a remote grant nor proof of worker adoption.
Keep discovery, audience evidence access, delegation and execution readiness
separate, as specified by [manager §5.5](capable-manager-semantic-handoff-v0.md#55-responsibility-discovery-and-receiver-owned-planning).

The P0 pilots are responsibility routing and real 2–3-worker coordination:
parallel joins, peer help, disagreement, independent review and engineering-to-
research adoption across two cycles. Entry checks, correction and recovery
accompany them. P1 adds materials, decision summaries, dependency replanning,
qualified mixed-model allocation and retained constraints;
P2 broadens scale and cinematic presentation after real outcomes are legible.
Reports, truthful activity and scoped controls support this same P0 journey;
finishing every presentation surface is not a prerequisite for attempting it.
Necessary R1/TS transaction repairs retain their owners, without making the
journey wait for the entire migration or optional memory infrastructure.

The pack freezes paired baseline/candidate tasks, outcome and attention measures,
negative cases and per-surface evidence. All live case results start unqualified.
Keep existing R/G/M/A identifiers and canonical Todos; do not create a parallel
roadmap, scheduler or achievement ledger. Release claims require observed
results, not this plan or merged prerequisite PRs.

### Goal lifetime across creation and small-team delivery

R1–R3/G1 adopt the [Goal-instance RFC's product integration path](goal-instance-identity-and-orphan-recovery-v0.md#product-integration-through-existing-roadmap-journeys)
through the existing [golden-query lifecycle variant](../../product/use-cases/steward/golden-queries.md#goal-lifetime-creation-collaboration-and-recovery).
Prioritize GQ01/02 creation and Agent reuse, GQ05/11/12 dependent delivery and
review, then GQ08/09 correction/stop/resume as one small-team journey. Distinguish
ordinary continuation within one Goal from explicit retirement and same-alias
recreation: registered Agent, host session/execution generation and work attempt
remain separate identities. Old work must not settle a successor's quota,
complete its work or enter its accepted synthesis; current and unrelated work
must still progress and return to the initiating conversation.

R5 lifetime/recovery delivery stays with #5206; R1–R3 retain entry, receiver
adoption, independent acceptance and return. #5389 qualifies the quota owner,
not the whole journey. Run the ordinary pilot on a supported profile; qualify
the isolated recreation variant only after the selected profile's M2/M3 gates,
plus M4 where recovery is used. Activation and `execution_authority: false`
holds remain. P1 adds GQ15 budget allocation and orphan recovery at create/connect;
P2 adds GQ16 authenticated cross-host recovery. Packaged App and independent CLI
readback come first, with Lark separately qualified. These refine existing
acceptance, without adding a roadmap milestone or treating a prerequisite merge
as product completion.

### Collaboration and Handoff Between LoopX Agents

Participants are long-running LoopX Agents with their own goals, commitments, frontiers and execution bindings, not merely temporary subtasks inside the steward process. Manager→worker and worker→worker share one collaboration contract. Workers can request help, provide results, challenge dependencies and propose replanning without asking the steward to relay every message. The steward owns overall progress and synthesis, not a serial transit point for every message or commit.

| Collaboration pattern | Durable relationship and correctness | Minimum real acceptance / route |
| --- | --- | --- |
| Parallel work and join | Branch identities, input versions, artifact/acceptance references and join conditions belong to the canonical work graph; message completion does not satisfy a join | Two workers supply independently accepted outputs to a third integration step; one failure cannot report overall success and independent branches continue. R2/R3 |
| Pipeline handoff | A's accepted result binds B's input; B accepts or reports a gap; upstream revision invalidates affected consumption bases | A→B→C progresses for at least two cycles; B rejects incomplete output and requests clarification from A. Three simultaneously created Todos are insufficient. R2/R3 |
| Peer help and independent review | Requests/replies reference original work and owed return, preserving existing commitments and audience scope; reviewing grants no commit authority | A worker requests bounded help/review from a peer; rejection, deferral and unreadable evidence are observable, with aggregate blockers visible to the steward. R3 |
| Execution responsibility continuation | Semantic context and ownership transfer are separate facts; receiving a message does not transfer claim/lease. Existing work/lease owners decide release, reacquisition or fenced transfer for active work | A is interrupted and B resumes eligible transferred work from durable context; returning A cannot duplicate a commit. #4094 only proves a narrow same-host, unleased path, not this full capability. R3/R4/R6 |
| Cross-Goal / cross-host work | Explicitly authorized parent/child goals or requests, artifacts and return relationships; authority owners validate remote identity, access and commit | Local planning/integration and cloud execution share verifiable dependencies; network replay, revocation and source-session disappearance preserve return obligations. R6 |

Minimum semantic handoff facts are Goal/request/work identity, sender/receiver, intent and input basis, purpose and decisions, constraints/non-goals, completed and remaining work, authorized resolvable artifacts/evidence, acceptance/return requirements and current claim/lease disposition. Carry them through existing contracts rather than creating an envelope for every table row. Exchange bounded work summaries, not raw session data or private reasoning traces. Request receipt, work adoption, effect commit, result acceptance and answer delivery are distinct facts; reuse their owners' receipts and idempotency identities. Timeout alone establishes neither rejection, failure nor successful takeover.

R2's dependency must use real requests/artifact handoff between LoopX Agents. This is a P0 small-team exit gate, not work deferred until hundred-Agent scale. R3 completes general peer collaboration, durable return and recovery migration; R4/R6 qualify leased and cross-host transfers. Detect dependency cycles, rejection, timeout and invalidated inputs as steward-visible blockers and resolve through existing replan ownership, not another global scheduler. Frontend and Lark should expose request→adoption→work→artifact→acceptance→return relationships and current blockers, not only online counts or message history.

## 6. Core Delivery Path: R1–R7 Execution Cards

| Card | Priority / accepted outcome | Hard prerequisites | Work that can progress alongside it |
| --- | --- | --- | --- |
| R1 | P0: confirmed commitments survive materialization; failure/retry is recoverable | Current main and F1–F4 regressions | Other TS transactions and provider promotion |
| R2 | P0: one steward drives 2–3 bound managed workers through continued work | R1 and real selected runtime/profile qualification | Full collaboration migration and PostgreSQL |
| R3 | P0: eligible owner → actual work → original-request return on supported paths; P1: general migration and broader recovery | Existing inbox/outbox and qualified runtime; new generic producers require transaction migration | Complete a real journey with R1/R2 before universal transport/storage migration |
| R4 | P1: shared intent/work basis and governed amendment close the loop | Alignment Stage 1/2 and affected TS transactions | R1–R3 that preserve shared intent |
| R5 | P1: durable local authority and long-horizon storage qualification | Affected T0–T3 transactions and D1/D2/D3 | Preparation alongside R1–R4; no full TS rewrite prerequisite |
| R6 | P2: local and cloud workers share authority and recover execution | R2/R3, selected shared profile, authenticated service and applicable R4 contracts | PostgreSQL service engineering can start earlier without promotion |
| R7 | P2: staged 10 / 30 / 100+ scale with capacity/recovery evidence | R1–R6 appropriate to the cohort | Early pagination/performance work; larger prompts or raised caps are insufficient |

These priorities do not change live Goal quota or authorize experiments/cloud resources. A small local team can use an already supported authority profile without waiting for a new provider. Changing profile or retention retains the original real-backend, soak and explicit promotion requirements.

### R1: Reliable Team-plan Commit

- **Requirement continuity:** selected work is a bounded focus; it does not replace the Goal's outstanding requirements. The shared interaction contract must first project full Goal source reads, enabled structured acceptance and exact Todo detail; ordinary heartbeat and TurnEnvelope consume the same list across plan→selection→Turn→host. Then map structured acceptance criteria to durable, versioned requirements under R4. Summary text, successful local work and a nonempty evidence reference cannot prove whole-Goal delivery.
- **Entrypoint/owner:** `ChatActionService`, governed proposals, canonical Todo writer, frontend confirmation/readback; any Lark entry uses the same service.
- **Reproduce first:** F1–F4, then equal text on different lanes, an existing Todo completed/edited before retry, concurrent confirmations and response loss after receipt commit.
- **Smallest complete change:** classify every plan field as an execution constraint, retained acceptance reference or advisory fact. Preserve priority through the existing Todo contract. Quota/stop consume existing policy owners; unsupported enforced constraints must be rejected before confirmation, not merely stored as JSON. Retain lane→Todo→acceptance relationships.
- **Transaction:** bind relevant Goal/authorization/work facts and revalidate at commit; hashing the whole registry is insufficient. Use an existing suitable atomic transaction or a recoverable workflow with durable per-lane identity/receipts, recovery cursor and execution barrier. Declare the atomicity boundary. A function named settle is not proof of atomicity. Reuse Effect recovery, not a second scheduler.
- **Exit:** independent readback proves retained commitments; distinguish all-gap/partial/stale/rejected/committed; recovery neither duplicates nor expands work, and the initiating surface displays the exact outcome. Add independent semantic counterexamples, not only row-existence assertions.
- **Rollback:** stop new plan production, keep old previews/receipts readable and unfinished reconciliation available; do not delete materialized work.

**Recovery checkpoint (2026-09-24):** Enabled acceptance now routes missing as
well as stale associations through bounded agent-scoped replan. Exact hold
checkpoints survive crowded vision projections; a replan decision does not
simultaneously select a candidate monitor. Owner binding and fresh completion
validation remain required. This repairs R1/S2/S3 continuity, not R4's general
intent-preserving amendment or provider promotion. Real File/SQLite CLI
regressions cover recovery admission and continued refusal of unbound completion.
Later vision gaps also rearm after an older
patch ACK; its label cannot waive new evidence. When the new canonical successor
removes that frontier duty before writeback, exact source reconstruction preserves
the admitted Turn through refresh/spend without admitting successor execution.

### R2: Continuous Small-team Execution

**Product responsibility.** The steward owns the owner's cross-project context,
priorities and attention; a project coordinator is an ordinary registered Agent
accountable for a scoped objective, substantive investigation and synthesis.
Members may coordinate narrower work through the same operations. Local Goal Chat
reuses scoped evidence, semantic handoff and original-conversation return.
Explicit [Goal Chat LoopX mode](../../reference/goal-chat-continuation.md) now
adds native continuation, authorized member delegation and pause/recovery;
ordinary conversation does not implicitly launch workers. See
[shared capabilities, local path and implementation order](../../reference/project-coordination.md).
This advances R3's local entrypoint without closing R2/G1 or new Lark qualification.

- **Entrypoint/owner:** existing session binding, Turn driver, quota/scheduler and manager runtime configuration; reuse the current settings editor/profile owner.
- **Delivery:** distinguish registered, addressable, bound, launchable, executing and blocked. Plan readiness cannot imply running work. For authorized, qualified managed bindings, launch the next bounded Turn through existing launch/supervision. Attached hosts retain their original execution driver.
- **Qualification:** use the actual selected runtime for at least two work→artifact→independent validation→settlement→successor cycles; interrupt/restart one worker while another progresses. Verify returning stale-executor fences, cancellation and no new launches after stop. Qualify DSH single-segment read-only Chat separately from Codex `trusted_owner`.
- **Exit:** 2–3 workers, one dependency, one failure and one direction correction; Agents select and revise delegation without manual phase input or result forwarding. Inspect through packaged frontend and independent CLI readback. An authorized Lark entry reads the corresponding audience-visible feedback. Untested Lark remains explicitly unqualified.
- **Rollback:** stop new admission, drain accepted work and retain bindings/receipts; attached fallback cannot be used to simulate availability.

**Optional mixed-team Turn slice (Ark adapter retired).** The historical Ark
adapter (retired from `main`) used the existing generic-cli Turn boundary
alongside DSH. The
[shared local delegation interface](../../reference/local-delegation.md) now
composes semantic peer requests/adoption/return, explicit operator execution
bindings and the merged TS acceptance owner. It replaces demo-owned delegation;
coordinators and ordinary members use the same grant contract. Disabled stdio
servers retain their original five non-executing tools. Configuration files
compact provider launch arguments without changing default executor selection.

Independent work outside owner-selected acceptance now uses the canonical
Todo's explicit completion validator through the same TS validation plan.
Covered work still requires its current owner association and every applicable
check. Member completion keeps the Goal active, then resumes only the original
Turn's settlement; it does not assert terminal no-follow-up. File/SQLite CLI
and local host regressions qualify this boundary, not real-model research,
requester synthesis or Lark parity. No binding grant or provider is activated.

Historically, the [synthetic research example](../../../examples/managed-research-team/README.md)
combined a local lead, two DSH members, and two Ark members (one cloud reviewer
adopted local analysis while another Ark member delegated to DSH before returning
to local synthesis; after retiring Ark Managed Agent from `main`, the example
now routes those cloud slots via local `codex` workers under `--team-size LUNA DSH`). Five stable
preauthorized tasks bind exact criteria once. Turn validation and ordinary Todo
completion independently execute current pinned checks; accepted returns read
canonical completion and exact artifacts. All business questions/order remain
model decisions; the Goal stays active.

Durable operation ids and existing Turn journals recover results after a source
conversation disappears. Historically on the archived Ark adapter, a real
process-group interruption after Ark input ACK was resumed on the original
Session/input to canonical completion; cloud waiting for a local tool was
observed, and owned resources were cleaned. Uncertain creation/input
acknowledgements or tool effects remain reconciliation cases. The adapter
retained the original deadline and did not resend work. This is a local
trusted-host foundation, not G1/G3 completion: attached persistent sessions,
generic Agent creation, dynamic governed work derivation, complete
inbox/queue/steer, authenticated remote authority and packaged frontend/Lark
companion work remain R2/R3/R4/R6 boundaries. Existing Goals are not promoted.

Historically, the disposable example also accepted `--team-size LUNA DSH ARK`
(now `--team-size LUNA DSH` on `main`): independent Luna max Turns consumed the
initial filing, DSH consumed accepted analysis and the correction, and Ark
consumed accepted corrected evidence. Preparation reuses machine credentials
and creates only Goal-owned bindings; the DSH lead uses the same delegation
service and must adopt every configured result. This removes hand-edited roster
setup for the synthetic qualification route. It does not close the release
frontier: actual public-source research, a visual launch control,
original-conversation result return and member stop/recovery must be qualified
together before advertising the one-action research showcase.

An existing shell-capable coordinator uses `delegation list/operations/start/read/wait/resume` without replacing its session. Requester-scoped `operations` recovers durable work after context loss, independently rechecks accepted results and preserves unavailable branches and pagination; enabled MCP and newly tool-equipped Goal Chat use the same read model. Existing native threads retain their tool schema on resume. It starts no work and does not infer overall readiness from a display list. The example's `prepare` still only provisions isolated operator bindings. A Codex binding can now pass an exact model/reasoning effort into an independent resumable Turn Session and expose the same profile through preflight and planning; this remains separate from a native temporary child profile inside the parent execution. Next, feed actual execution/acceptance facts into existing R2 readiness, extend registration/runtime configuration for approved identity provisioning, and qualify original-request return/lead continuation. Unattended wake, full cross-host inbox/queue/steer and Lark parity remain separate requirements; an exact profile parameter does not promote G1/G3.

The local Goal conversation now exposes that inventory on demand, with per-binding
preflight through the actual Turn dry-run and selected executor/profile. Task
admission, current pinned acceptance and runtime availability remain distinct;
unprobed generic/cloud availability stays unknown. The same inspection is available
to CLI and enabled MCP/new Chat tools, without a new state store or launch effect.
Turn exception readback now distinguishes uncertain invocation effects from the
original journal's checkpointed effects and prepared-effect recovery. This is a
bounded R2 recovery slice, not runtime provisioning or G1 completion; caller
admission, fresh task derivation and frontend/Lark qualification remain open.
中文：异常读回区分本次调用未知副作用与原 Turn 的持久观察/待核对效果，只完成
R2 的一个恢复切片；调用方准入、新任务生成与前端/Lark 验收仍未闭环。

[PR #6163](https://github.com/loopx-project/loopx/pull/6163) proposes the
S2/S7/S10 PR dependency observation slice in the existing opt-in heartbeat
prequota path, independent of open review-queue membership. The Todo typed owner
selects exact unfinished waits and durable polling cadence from complete
retained facts. Resume readback shares that source before display compaction,
retaining the original merge proof through history growth and restart without
clearing requirements or changing claims, leases or status. Real File/SQLite
CLI growth/restart and repository/failure negatives qualify this bounded slice;
installed host adoption and TurnEnvelope polling remain distinct. It does not
close legacy retirement or sustained authority qualification. See
[Todo readback](../../reference/todo-continuation-readback.md#pr-dependency-observation--pr-依赖观察).

[PR #5283](https://github.com/loopx-project/loopx/pull/5283) is the proposed
S2/S10 read-preview cost slice. Summary and succession validation share the
existing TS owner request; empty succession skips transport. Read models are
isolated from mutation adapters, and unselected report, Lark, extension and Host
routes load lazily. Compatibility exports retain the original owner objects;
complete provider facts, counts, ordering and acceptance remain authoritative.
Only the long-lived MCP service reuses a private read-only Python CLI worker,
under the existing TS Host supervisor. Each request re-enters the original
CLI/Turn owner with fresh authority and validation reads. CLI and Goal Chat HTTP
retain fresh subprocesses; execution, resume and mutations keep their existing
leased transport. Fixed workspace/registry/runtime/Goal/Agent/Todo partitions,
source/environment invalidation, 60-second requests, 128 requests, 30-second idle
and five-minute lifetime limits bound the worker. A confirmed ordinary retirement
can replace the worker for an unaccepted request within the original deadline;
accepted-request failures and uncertain cleanup never permit replay. Source
metadata remains complete and fresh; directory-entry traversal reduces caller
IO without caching authority or results. Git-root reuse is confined to a single
fresh observation. Projection discovery still rejects ambiguous mirrors and
never selects a machine default or migrates state.

Qualification follows the frozen
[caller-path protocol](../../reference/local-delegation.md#preview-performance-qualification--预检性能验收),
with all original functional cases, exact complete-result parity, unchanged
fixtures and six alternating pairs per File/SQLite provider. Historical failed
experiments remain failed: at `b7cb2dc3`, File's added cold maximum exceeded the
one-second allowance, although warm/sequence savings and SQLite passed. The
current repair also closes reproduced idle/lifetime retirement races. Its final
head needs independent qualification; fewer imports/RPCs or one fast sample are
not acceptance. Current results and exact head belong in the PR's validation
record. Sustained R2, real caller adoption, cold-CLI/p95 qualification and provider
admission remain separate open acceptances; this PR does not retire Python
planning or establish a machine default.

中文：
[#6163](https://github.com/loopx-project/loopx/pull/6163) 拟交付 S2/S7/S10
PR 依赖观察切片：既有 opt-in heartbeat prequota 不依赖 open review 队列成员，
Todo 类型化 owner 从完整保留的事实选择精确未完成等待及持久核验节奏。恢复回读
在展示裁剪前复用同一源，历史增长和重启保留原合并证明，不清要求、不改认领、
lease 或状态。真实 File/SQLite CLI 的增长／重启及仓库／失败负例只验收本批；
安装态 host 采用、TurnEnvelope 核验分别跟踪，不关闭 legacy 退役或 authority
持续运行资格。参见
[Todo 回读](../../reference/todo-continuation-readback.md#pr-dependency-observation--pr-依赖观察)。

[#5283](https://github.com/loopx-project/loopx/pull/5283) 是拟交付的 S2/S10
只读预检成本切片：摘要与继承验证共用既有 TS owner 请求，空继承行跳过传输；
读模型与写适配器分离，未选中的报告、Lark、扩展及 Host 路由延迟加载。兼容导出
保持原 owner 对象身份，完整源事实、计数、排序与当前验收仍是权威。
只有长驻 MCP 服务复用由既有 TS Host 监督的私有只读 Python CLI worker，每次
重新进入原 CLI/Turn owner 并新读权限与 validator；CLI 与 Goal Chat HTTP 保留
fresh subprocess，执行、恢复和写入沿用原租约传输。固定 workspace/registry/
runtime/Goal/Agent/Todo 分区、源码/环境失效、单次 60 秒、最多 128 次、空闲 30 秒
及总寿命 5 分钟形成边界。确认正常退役且请求尚未接收时，才可在原截止时间内换一次
worker；已接收请求失败或清理不确定不允许重放。源码元数据仍完整新读，目录条目
遍历只减少调用方 IO，不缓存权限或结果。Git 根目录只在同次新鲜观测内复用。
投影发现仍拒绝歧义镜像，不选择机器默认、不迁移状态。

按既定[调用路径标准](../../reference/local-delegation.md#preview-performance-qualification--预检性能验收)
保留全部原功能案例，核对完整结果相等、fixture 未变及每个 File/SQLite provider
六组交替配对。旧失败保持失败：`b7cb2dc3` 的 File 冷读最大值新增超过 1 秒，虽热读、
序列净节省及 SQLite 已通过。本次还修复了已复现的空闲/寿命退役竞争，最终头须
独立验收；导入/RPC 减少或单次加速不算验收。确切头及当前结果由 PR 验证记录维护。
R2 持续运行、真实调用方采用、冷 CLI/p95 与 provider 准入仍是独立开放验收；
此 PR 不代表 Python 规划退役或机器默认切换。

The same owner-local panel now opens current validated artifact text and its
version/source identifiers, accepts feedback through the original coordinator
inbox and exposes coordinator pause with its actual scope. Stale reads clear prior
content; delivery does not establish application, acceptance does not establish
requester adoption, and coordinator pause does not stop workers. Optional typed
brief inputs now bind immediate response/revision/use relationships to exact
accepted source versions. An explicit requester adoption decision binds a current
accepted downstream result with that exact input; the panel links both artifacts
and withdraws current evidence when a version or acceptance fails. Domain
validators still own substantive dependency use. File/SQLite and packaged browser
qualification do not establish a real-model correction episode: that L1 acceptance,
including independent objection and useful synthesis, remains open.
This qualifies a local execution-facts readback, not the full R2 ladder: assignment
receipt integration, provisioning, remote probes, two-cycle continuation and Lark
qualification remain open under their existing owners.
For managed non-Chat work, [PR #4978](https://github.com/loopx-project/loopx/pull/4978)
added an accepted, exact-version Goal result readback and is merged: canonical Todo
completion binds local report bytes, the CLI verifies them, and packaged Goal
Files reads a Goal-scoped loopback projection. The [Live Team Workspace RFC](live-team-workspace-v0.md)
defines this producer-to-reader boundary. This merged report readback does not
qualify the full intent-routing, requester-adoption or recovery journey.

The managed-result readback binds a current accepted Todo report to
canonical completion and its exact digest. Goal Files can open it, and a
manager conversation can show one report only when its confirmed team-plan
receipt names that Todo. Multiple matching reports require selection in the
Goal; failed, stale or cross-Goal reads withdraw the text. This is a report
return, not requester adoption or a synthesized final answer. The original
coordinator still needs a real continuation and explicit adoption over the
accepted result before the one-action research journey is qualified.

**Live team experience is a core S5 outcome.** The [Live Team Workspace
RFC](live-team-workspace-v0.md) joins a precise command surface with a spatial
research studio: visible artifact exchange, sourced disagreement, conclusion
revision, replay and semantic zoom. It is a presentation slice of existing
owners, not a second orchestrator. The next complete frontend slice connects
one real objection→revision→independent acceptance→requester adoption episode
to the packaged workspace, with inspectable evidence, intervention/stop feedback,
independent CLI readback and honest degraded states.
Then qualify the original research coordinator through the same two real cycles
required above. Existing runtime admission/provider repairs retain their owner;
a synthetic scene is not readiness evidence. Expand display load 10→30→100 only
under frozen rendering/attention budgets, separately from live R7 concurrency.
Current status is design proposal; no G1 or default-screen promotion.

### R3: Semantic Requests and Automatic Return

**Multi-recipient conversation boundary.** One Chat Turn can supply independent
recipient-specific handoffs through the existing inbox/return owner. Single
objects remain compatible; arrays retain per-Goal/Agent authorization, replay
identity, failure and conclusion readback. Partial delivery or one returned
result cannot certify completion of the whole request. This adds no team
assignment or scheduler. Qualify cross-Goal partial revocation, restart/replay,
out-of-order returns and packaged original-conversation cards; live semantic
routing, installed App and Lark provider delivery remain distinct evidence.

**Interactive lifetime checkpoint.** Ordinary Codex/ACP Chat turns have no
implicit absolute cutoff while their existing idle/startup checks and Stop
remain active. Accepted queued input has no default TTL; explicitly requested
limits, queue capacity, source validation and bounded managed-host segments keep
their owners. Synthetic long-activity, explicit-limit, idle, queue and service
configuration tests qualify this slice. Existing installed settings and immutable
old failures are retained; installed activation and effect-aware recovery of an
original timed-out request remain separate acceptance, not inferred replay.

**Bound-conversation status presentation.** The shared display renderer leads
with canonical execution/recovery state, project and queue/permission facts;
the Lark adapter reserves full commands and diagnostics for help, retaining a
compact snapshot timestamp for delayed/replayed replies. Unreadable
observations and completed executions retain their uncertainty/acceptance
boundary. This is a bounded status-view improvement, not qualification of
result synthesis, receiver adoption or the full automatic-return journey.

**S1/S5 attention checkpoint.** Local steward/Goal Turns now receive canonical
blocker and concrete owner-request facts without a Lark connection. The shared
TS read model coalesces one Todo's blocker/decision; common content adapters and
blocker collection serve local intake and external transport. This closes a
Turn-preparation evidence gap. Existing external sends now use configured,
restricted steward synthesis, with saved-body retries and same-blocker coverage.
This does not close local proactive presentation or G1/G2 acceptance.
Presentation Stage 2 and the [Goal Channel contract](goal-channel-collaboration-v0.md#local-steward-intake-and-optional-channel-delivery)
retain material-delta admission, existing-budget wake, semantic synthesis,
presented/read/recovery receipts and independently authorized sink delivery.
Qualify one no-channel blocker/fallback/owner-decision/recovery journey through
the original packaged conversation before claiming smart automatic notices.
Include the [worker notification variant](../../product/use-cases/steward/golden-queries.md#worker-notifications--负责人主动找你):
source-created facts must reach steward intake and the user's current conversation
without relying solely on a provider Bot mention. History provenance retention is
a bounded adapter repair; it does not establish proactive intake or receiver
adoption. Reuse the existing Stage 2/R3 owner for source revisions, audience,
budget, delivery/recovery and resolved-request suppression. App presentation is
the first acceptance surface; connected-host and Lark delivery are separately
qualified rather than inferred from a successful group send.

- **Owner:** manager RFC M2/M3; migrate existing `manager_context` request/tracking/return into one typed collaboration transaction, incorporating the #4094 adapter.
- **Delivery:** preserve purpose, decisions, constraints, evidence references and expected return. Receivers independently adopt/defer/reject/replan. Accepted work, committed result and delivered answer are separate facts; existing outbox provides automatic return.
- **Exit:** actual manager→worker and worker→worker callers; follow-up messages, lost source session, oversized answer, duplicate callback, successful send with lost ACK and transport restart. CLI, packaged frontend and Lark read back the same result with audience isolation. Ordinary already-authorized work gains no second confirmation.
- **Migration/rollback:** characterize first, record old writer/reader mappings and deletion payoff; disabling new production must leave old requests drainable. Do not retain two writable lifecycles.

The GQ08 App correction path now retains inline adjustments and ingress identity
across view changes/reload through the same TS client cache as the composer.
Restoration never dispatches work, and a terminal Turn cannot inherit a new
Turn's target. Shared conversation ordering keeps the original request before
its pending work even when durable admission timestamps arrive later; accepted
corrections retain their session identity and creation time. Packaged recovery,
blocked storage, coexisting drafts and real
Chat ingress/store regression are bounded evidence; live recipient adoption,
installed readback and Lark correction still belong to R3 qualification.

R3 also qualifies the handoff RFC's hierarchical A6/A8/A13 extension: a managed
worker requests, validates and integrates another peer's artifact before returning
to the lead. Reuse the same request and work owners at each level. The ingress
fixture distinguishes inbox receipt, subsequent queue work and applied steer
under a pending tool, cancellation and a late result; transport success alone
does not close the request. Keep existing R2/R3 successors rather than opening
a parallel team-orchestration program.

The next steward product slice exercises one cross-Goal question from the
original frontend and Lark conversations. It admits only authorized,
non-stopped, registered recipients with a qualified delivery/return route,
selects one by responsibility and current evidence before model fit, and
distinguishes live, queued and unavailable execution. The selected worker
assesses the source-linked request and returns its conclusion or PR outcome to
that same conversation. Include a registered-only decoy and a duplicate
callback; neither may appear as work completed or a second user-visible reply.
This uses the R3 collaboration owner and current managed Turn wake instead of
a separate steward scheduler.

Readable R2/R3 answers reuse shared adaptive authoring guidance across ordinary
project Chat, steward context and the collaboration return tool. This narrows
routine protocol noise without cutting substantive answers or judging
acceptance; it does not close sustained worker, steering or original-route
return qualification. Private Markdown delivery remains owned by the existing
Lark transport. Ordinary answers and asynchronous worker returns now share its
presentation fallback: unresolved visual handles render with an inert full-width
marker, while valid structured mentions retain membership verification. The
original stored result is unchanged; delivery and saved-attempt readback use the
same rendered text. File-backed return/restart regressions cover this bounded
repair, not sustained receiver adoption or the complete R3 journey.

For App continuity in GQ07–GQ09, qualify chosen Manager/Goal view restoration
through reload and browser Back/Forward using the existing typed route and
draft owner. Keep source/Goal identity and prove navigation causes no work
mutation or Turn replay. This bounded presentation qualification does not
close R3's receiver-adoption, steering or original-route return acceptance.

R3 entry qualification also covers ordinary human messages in an explicitly
configured steward group without a mention. The shared TS admission rule owns
trigger semantics; Lark supplies provider identity and the existing inbox owns
deduplication and return. App settings select and read back the trigger per
connection. External host-tool permission and sender-bound delegation remain
separate gaps; receiving a request does not establish execution authority.

An external steward can now select an operator-granted existing task binding
from its exact source catalog and submit the handoff through the same governed
delegation/Turn owner. Durable context receipt, bounded launch, receiver
adoption, task acceptance and original-audience return remain distinct. No
identity, task, runtime policy or scheduler is provisioned by the handoff. Local
file/SQLite fixtures qualify dispatch, independent acceptance and return;
provider/model routing, new-task allocation, operator UI discovery and complete
stop/result presentation remain separate R3 gates. See
[bound inbox execution](../../../loopx/capabilities/manager_context/README.md#executing-already-bound-work).

Resolve source context before routing: a short reply retains the exact
same-conversation parent, with missing and truncated material explicit. TS owns the bounded context projection;
Lark transport and the private inbox preserve provider ancestry without granting
instruction or operation authority. Real store/protocol fixtures cover ingress
and replay; installed interpretation and original-route result remain R3 gates.

Before choosing a recipient, the shared conversation must resolve the desired
outcome against relevant current evidence. Already-satisfied requests return the
verified result without a duplicate assignment or effect; unavailable or stale
facts stay unknown. Explanation and judgment may be completed directly, and
unfinished work reuses a qualified existing owner. GQ03/GQ07 qualify this across
repository operations and completed reports, then qualify consecutive direct
group requests, correction, adoption and original-route return separately. This
is general semantic triage, not a new steward-specific classifier or scheduler.
Typed admission owns provider-independent trigger reasons; the App renders those
facts without treating a configuration change as retroactive execution.

Native steward private admission now supplies the existing inbox's exact
provider provenance before Turn launch, including prepared-request replay.
It follows the resolved coordination owner when Chat storage is separate, with
the retained layout for legacy controllers; source evidence does not fork into
the private Chat store.
Operator read/delivery configuration recognizes its full App/source channel;
portfolio read alone still grants no delivery. Source/policy/replay fixtures
qualify this entry prerequisite, not worker launch, adoption, automatic wake or
original-route completion. Those remain the same R3 acceptance gates above.

### R4: Shared Goal Alignment and Evolution

- **Work versus obligations:** follow [alignment RFC §3.7](shared-goal-alignment-and-governed-amendment-v0.md#37-current-work-and-goal-requirements). Keep stable criterion identity and coverage across replan, compaction, restart and Agent handoff; allow only authorized, recorded amendments to change the commitment. Reuse the existing Goal acceptance and Todo owners through R5. Validate evidence content, scope and freshness before global closeout; a local `no_followup` is insufficient. This remains open beyond the shared Goal/current-work read prerequisite; S11 owns qualification of actual model adoption.
- **Outcome continuity slice:** [default refinement and review](goal-outcome-refinement-v0.md) retains original intent and cumulative requirements, reuses inline work context and batches changed evidence into normal writeback. Existing replan receives uncovered requirements; local reviews never change root stop/budget authority. The rebased foundation composes acceptance/ACK compatibility with configured checks, cumulative outcomes and uncovered-outcome replanning. External-worker attempt deduplication and Explore method selection retain their separate owners. Additive File/SQLite and packaged UI qualification is separate from S11 model adoption and matched EdgeBench benefit; no experiment is launched here.
- **Stale operating objective:** [owner revision and peer adoption](goal-outcome-refinement-v0.md#current-operating-objective) adds an Agent-prepared, owner-applied revision through existing Goal update and acceptance transport. Canonical context supersedes stale source display; peers reconcile independently before new execution while in-flight recovery remains available. Original commitments and protected amendment authority remain intact. Scripted CLI/native tools and real-store qualification do not establish model recognition or installed/live collaboration.
- **Unified contract evolution:** [Goal contract evolution](goal-contract-evolution-v0.md) unifies operating-objective and requirement changes through existing R4 authority, with exact history, governed replacement/withdrawal, affected-peer adoption and R5 indexed storage. M1 must let a full Goal retain a new correction through CLI/native tools and packaged App recovery; M2 qualifies coupled changes and peer return; S11 measures natural-trigger recognition and subsequent outcomes. This is a proposal, not a cap increase, a new authority or a claim that tools are used merely because they exist.
- **Owner:** alignment RFC Stage 3–5 and TS Goal/work-graph owners.
- **First correction:** `intent_basis` remains the existing source-facts digest. Preserve compatible readers; introducing a real intent revision requires versioning and producer/reader inventory. Renaming cannot give historical receipts stronger semantics.
- **Order:** establish root intent/permissions/acceptance/stop authority, then one intent-preserving work-graph commit class. Ordinary Todo edits retain existing owners; do not require amendment for every add. Changes to shared commitments consume scoped policy, required verifier, exact CAS and lease-impact disposition.
- **Exit:** competing peers at the same basis produce at most one conflicting commit; response loss returns the original receipt; leased work receives explicit continue/rebase/stop handling; affected frontiers update or are gated. Permission expansion is rejected; unrelated peers continue without unanimous voting.
- **Rollback:** disable the commit class, retain effect-free proposals; do not restore old revisions or relax fences.

### R5: TS Convergence and Local Persistence

L2/L5 terminal checkpoint: Agent completion and Monitor stop now use source-bound
TS validation and canonical receipt/display recovery. Real-provider mixed-graph
counterexamples cover concurrent changes and lost responses. [Scope and remaining
boundaries](../../reference/canonical-terminal-review.md); this does not settle R5 or D1–D3.

L3 checkpoint: standalone acquisition/takeover, atomic claim admission and maintenance share typed lease facts/rules and provider opening. Exact acquisition retry verifies current execution proof; real CLI completion can recover missing Markdown display. Full-state scope conflicts, process interruption and File/SQLite/PostgreSQL read-only rehearsal are covered. Verified cooperative code-edit mode treats overlapping files as integration advisories, including unknown legacy workspace grants; known same-checkout collisions, Todo-instance ownership and ordinary exclusive acquisition retain their fences. This bounded coordination change does not qualify a real peer correction/adoption journey. [Remaining executor and integration boundaries](../../reference/canonical-lease-renew.md); R5, D2/D3 and default qualification remain open.

- **Owner:** TS T0–T4 and shared-authority D1–D3; retain their numbering and gates, aligned with `#9852` P0-2 transport and storage convergence.
- **Selection & Transport/Storage Convergence (`#9852` P0-2):** **halt** mechanical `s1-wave142+` single-RPC leaf `effect_runtime_request_scope()` wrappers (top-level CLI dispatchers already scope `effect_runtime_request_scope` in [#9850](https://github.com/loopx-project/loopx/pull/9850)). Converge transport and persistence via: (1) persistent Keep-Alive IPC (`#9850`), (2) immutable build-time wheel fingerprints eliminating cold-start full-tree `scandir`, (3) persistent `DatabaseSync` WAL SQLite connection pool eliminating `openSelectedLocal` double-open and retiring the outer 30s user-space `O_EXCL` file lock, (4) normalized relational tables + transactional **Outbox** (making `ACTIVE_GOAL_STATE.md` async non-blocking and folding scattered JSON/JSONL files into single ACID transactions while retiring `shadow_lock_host.py`), and (5) whole hot-path TS ownership (`quota should-run`, `status`, `todo`) hard-deleting the `47` `.py/.ts` twin pairs in the same PRs. Govern each cutover under Verify Tree Loop 3 (preserve Typecheck/`mypy` ratchet, TLA+/TLC, Lean 4, and real File/SQLite replay constraints first, then prove latency/cost/deletion payoff). Stop adding per-field Python→TS RPCs; do not rebuild the merged Todo update.
- **Delivery:** qualify full-source reads, one-way async/non-blocking Markdown projection, event/receipt retention, restart recovery, capacity and long-term cost on the selected local profile. Source failure cannot fall back to legacy. R1 cannot put large plan bodies into the coordination head.
- **Exit:** use shared-authority Section 7.2's separate decisions for a bounded change, reversible opt-in cohort and released default. Each requires affected real CLI/backend and independent baseline/negative/recovery evidence at its own scope. Formal D2 retains applicable volume and at least ten-day evidence; a cohort need not wait for that certificate. D3 retains explicit cutover authority. This plan runs no soak or provider promotion.
- **Rollback:** reviewed fenced export/import and schema-aware downgrade; replacing a binary cannot restore old write authority.

<a id="post-6396-delivery-plan"></a>

#### Post-merge delivery sequence (2026-10-16)

[#6396](https://github.com/loopx-project/loopx/pull/6396) landed the 2.0 normal
Markdown-writer and live-legacy execution cutoff at `a4483aaec`; final PR head
`404433aee` has the same complete tree. Preserve Duang's contribution and the
absorbed supplements. This closes that implementation family, not R5, an
installed cohort or a released default. The [evidence update](https://github.com/loopx-project/loopx/pull/6396#issuecomment-6208115093)
keeps earlier executed sources separate from the unexecuted final combination.
The dated source checkpoints below must not regenerate completed writer work.

| Existing milestone / priority | Next independently reviewable outcome | Acceptance and continuation |
| --- | --- | --- |
| Agent-assisted 2.0 in-place upgrade · P0 bounded refinement | Upgrade existing 1.x work in the same installation/project using existing installation, backup, authority-format/import and ownership-policy primitives, plus a copyable Agent prompt | Follow the [in-place upgrade route](complete-state-recovery-v0.md#in-place-major-upgrade). Verify preserved routes, complete active/archive records, configuration and original receipts, then useful original work; cover the relevant refusal and original-operation recovery. Keep valid explicit providers/policies. No cross-machine transfer, session migration or dedicated executor/UI is required. M2/M3 disaster recovery, D2 and release authority remain separate. |
| T4/C1 + D1 · P1, companion | Qualify one pinned final-main source and its normal installed CLI/App/affected local Host upgrade journey, including #6597 restart recovery | Compare complete active/archive records, claims, lease epochs, original receipts and later writes. Exercise expired-but-unreleased leases, stale preview/proof, unavailable provider and interrupted apply; rejection leaves state unchanged. Exit through reviewed migration preserving new writes. Reuse the installed repair evidence only after source/caller applicability checks. |
| Complete recovery M2 → M3 · P1 | Declare capture consistency for one supported local profile, then recover one Goal whose source is unavailable and continue its unfinished work | Reuse manifest/registry/Goal/provider/session/effect owners. Freeze the decision-owner matrix and RPO/RTO before the drill; reconcile pending effects and destination identities. M1 inspection remains inert; M3 requires admitted owners, zero protected duplicate operations, visible holds and a separately accepted result at the initiating product entry. |
| Goal lifetime M2–M5 / #5206 · P1 dependency only where exercised | Finish the selected profile's remaining old/warm-writer and effect-drain fences, then its orphan/retirement-recreation journey | A removed source writer does not exclude installed 1.x binaries or cached executors. Old A must not write, deliver, debit or settle same-alias B; B and unrelated work continue. Keep activation held until the profile's required owner rows pass; do not rebuild the shipped codec or source-session transaction. |
| D2 · P1 alongside the relevant implementation | Explain the remaining complete-command/history-growth costs on matched File/SQLite workloads and reconcile formal volume/elapsed evidence | Separate caller/bridge, shared typed transaction and provider costs. Preserve current-release and pre-migration controls, frozen failures/missing axes, durability, recovery space and ten-day/volume requirements. Do not restart valid elapsed evidence for an unrelated change or launch a new soak from this plan. |
| D3 · after its own evidence | Decide the supported release/default profile with usable upgrade, failure recovery and disable/rollback guidance | New-Goal SQLite/hard-lease selection already exists in source. Qualify it rather than adding a selector. Existing explicit providers stay pinned; an absent provider never selects Markdown. Release/platform support and maintainer authority remain separate. |

These are the existing RFC milestones, not a new roadmap or global dependency
chain. A reversible developer cohort uses shared-authority Section 7.2's own
recoverable-installation gate; full-backup reactivation claims additionally need
complete-recovery M3. Ordinary R1–R4 delivery on a supported profile does not wait
for all lifetime, cloud or fleet work. Goal workspace/Settings/Task interactions
render the same owners; human administration and Agent execution proof retain
their distinct authority. Companions include real unavailable/retry/readback
paths, not command-copy buttons or another UI decision engine.

Continue future TS payoff work only on a demonstrated hot transaction: remove
duplicate authority and the last obsolete crossing together, report complete
caller/recovery behavior and end-to-end cost. Retain actual Python provider/OS
IO, format readers and permanent document projection. No new framework,
per-field bridge series, paid run, live migration or release is started here.

#### Source-specific implementation evidence

Cold-source inventory is now an explicit read-only CLI prerequisite through the
same TS source/lease owners. It includes unreferenced archives and retained
leases, with full text and source-byte witnesses, before any shadow opt-in.
Original outbox disposition is also qualified through the shipped TS effects
with Python Todo/bootstrap/capture producers absent from a disposable receiver:
markerless abandoned/committed recovery, receipt replay without duplicate effects,
unchanged active leases, and refusal plus same-operation archival of ambiguous
originals. Retain the OS-lock adapter and original history readers. This covers
the existing disposition owner, not global Host stop, lease settlement, import
confirmation, a canonical cutover, or permission to delete active old writers.
The same observation discovers original capture stores/identity, management
operation files, outbox bytes and Goal-bound rollback archives through the
existing typed owners; present history is validated without replay or drain.
Compact readback never replaces the witnessed historical files or proves Host
stop. Invalid history and missing completed rollback archives refuse inspection.
Active original outbox inspection reuses the native drain proof owner to show
pending records and receipt-proven residue per partition without any effects.
An unavailable disposition retains raw witnesses; inactive/interrupted capture
still needs its original management recovery. This preview never settles the
outbox, updates a cursor or grants cleanup/import authority.
Expired or orphan `active` leases still require settlement; canonical selectors
and fences prevent treating display Markdown as an old authority source.
This observation creates no capture or import receipt and never reports import
readiness. Goal settings now consume that same observation: current/archive
task counts, unsettled historical leases and retained capture/outbox presence,
with path-free readback, unavailable-source refusal and fresh retry. This is the
inventory stage only; no import, capture activation or execution grant is exposed.
R5/D1 and T4/C1 still need stopped writer/Host proof, original outbox disposition,
the backup-bound reviewed target and its Goal storage frontend,
confirmation and same-operation import/recovery. Keep the cold-import work open;
neither this prerequisite nor archive export qualifies writer cutoff or defaults.

Cold-source retention checkpoint: current-project full backup discovers its
registered custom state and source-registry routes. Real CLI backups and inert
independent extraction preserve complete Markdown bytes, unreferenced archived
Todos and raw runtime history, including SQLite snapshots. This closes a routing
omission, not reviewed cold import or complete-state reactivation. Continue the
existing R5/T4 import plan/confirmation, writer/Host/outbox fence and packaged App
acceptance before retiring affected old writers; D2 and release defaults stay open.

Existing canonical File/SQLite cutover now has a packaged settings journey using
the existing typed migration/archive owner: immutable preview, explicit apply,
original-plan recovery and independent current-source readback. Active capture
(including an empty queue) and unsettled leases refuse cutover. File→SQLite→new
writes→File must use the current head; historical completion never selects the
provider. This is a bounded App companion, not full old-source/Host upgrade or
D2/release-default qualification. Continue those original acceptance frontiers
and retire each last caller separately.

Cold-source import now has a bounded CLI/App coordination stage: complete source
records, an immutable source/target carrier bound to actual backup member bytes,
explicit operator shutdown attestation, revalidation before the durable writer
fence, and original-receipt recovery through the existing File/SQLite owners.
It refuses unresolved capture/outbox and unsettled leases, including expired
active and orphan records, without manufacturing shadow qualification. A killed
fenced process can resume without rereading Markdown; original-receipt replay
preserves later canonical writes. Coordination-source backup verification
**does not qualify complete Goal recovery**. Packaged Goal storage settings
reuse that transaction for private backup, inventory, explicit policy/stop
confirmation and original-operation readback. Reload is read-only, including a
fenced but uncommitted operation; applying the original carrier requires fresh
confirmation. File/SQLite HTTP qualification preserves later writes and refuses
source/backup drift. The operator-led POSIX stop path now exercises actual owned
Host processes and native source leases on File/SQLite: process exit and lease
release remain separate, expired active leases refuse import, and the old grant
cannot launch a Host after cutover. Fresh canonical acquisition advances the
retained lease version/epoch and launches a real owned Host. Source-free original
import replay preserves that active grant and its later native settlement;
a stale token refuses before launch even while the same Todo has a fresh active
lease. Process exit remains separate from lease release after cutover as well.
This qualifies the existing POSIX supervisor/lease reactivation boundary with
synthetic work. Full-state identity adoption, automatic Host discovery and live
model use remain separate acceptance gaps; the App loading checkpoint below
qualifies its own synthetic import boundary.
Proved original Todo outbox disposition now composes with cold import on both
File and SQLite: four interrupted-write windows retain pending-source backups,
exact original receipts and revision-bound rollback archives. Active capture
still refuses import after its queue drains; a fresh post-disposition backup
binds the reviewed import. Import replay preserves later canonical writes and
the original archived bytes with the old normal producers absent in the receiver.
Original lease disposition also refuses import until native owner release;
the fresh reviewed backup retains the released record without a new grant.
Unproved A→B→A entries remain refused and raw-byte archived by original-operation
rollback. A fresh confirmed import binds the current source, never treats that
ambiguous queue as committed receipts, and preserves it after later writes and
import replay. This qualifies inert history preservation, not proof of an
ambiguous commit or automatic Host/lease settlement. Continue App loading with
the old normal writer absent and authorized full-state reactivation in R5. The
installed cold-import CLI uses the existing selected dispatcher and
Goal path resolver; real File/SQLite import and original-receipt recovery pass
with the four old normal producer modules physically absent in a disposable
package. This qualifies that command's loading boundary, not every other CLI
caller or removal of those modules. Keep T4 retirement on actual callers: the
retained prose-write guard now belongs to the existing source/fence boundary;
the source partition projector has one shared owner, with compatible old
imports. Configuration and direct guard checks run without both capture modules.
Pure runtime-root routing and its actual canonical Todo, acceptance, Chat and
CLI callers now use the existing paths owner, with an identical compatibility
reexport for capture callers. Source and fresh-wheel File/SQLite qualification
now uses the full `serve_chat`
entrypoint with all four Todo/bootstrap/capture producer modules physically
absent. Shared Todo input transport calls the existing typed create/update/
terminal owners; pure readback and Goal identity no longer load the old writers.
The compatibility facade reexports the same APIs and retains its real Markdown
write bodies and bootstrap effects. Reviewed App import, source/backup drift
refusal, original-operation restart/replay, full current/archive readback and
later App create/edit/complete preserve the provider head under an explicitly
selected `soft_claim` policy. Missing selected storage and absent `hard_lease`
execution proof still refuse without Markdown fallback. The packaged settings
journey uses backup, preview, reload/readback and explicit confirmation.
Reviewed canonical Todo creation carries its provider revision into the existing
typed command identity and provider transaction, rejecting concurrent writes
without applying the stale request. Original-operation recovery precedes that
current-head check and preserves later writes. After import or receipt recovery,
the same settings screen independently rereads current ownership; a failed read
shows a retryable error instead of retaining the pre-import policy.
This qualifies the bounded App import/loading path, not deletion of remaining
bootstrap/Host/history callers, full-state identity adoption, D2 or a released
default. Keep those existing acceptances open.
The shared TS source check admits runtime directory aliases by physical identity,
preserving the original snapshot and foreign-source rejection. File/SQLite HTTP
joins alias-bound import, externally configured registry backup, later writes and original-operation recovery; a
retargeted alias refuses before the fence. This does not change the writer cutoff.
Cold-import preservation checkpoint (R5/D1, T4/C1): full-state backups now
witness each saved regular member's bytes in their existing manifests, including
raw Markdown history, lease/receipt files, SQLite snapshots and stored
configuration. Hashing the copied stream avoids binding a reviewed backup to a
later source reread; failed reads retain the previous backup. Real CLI cold
import→later canonical write→full-state backup→inert independent recovery now
retains the complete File/SQLite head and committed journal, unreferenced archived
requirements, stored configuration and original capture/rollback/released-lease
bytes. Readback runs with the original project/runtime unreachable; missing
selected-provider storage fails without replacement or File fallback. The
pre-import backup separately retains original Markdown before later projection.
This qualifies independent data/history recovery, not identity adoption, pending
effect disposition or live Host reactivation. The bounded complete-recovery M1
inspection now adds `backup-state verify` and a packaged Settings journey: a new
inert copy, existing File/SQLite Todo/history readers, and explicit readable,
historical and unknown components. Corrupt inputs, occupied targets and unsafe
archive paths refuse; a bounded offline worker isolates database verification.
Source and installed-wheel journeys retain old Goal bytes and never register or
activate the copy. Legacy capture/owner gaps keep every v0 audit held. Continue
identity, pending-effect disposition and authorized adoption through the existing
owners; do not retire the last normal Markdown writer or claim the released
SQLite default from this inspection checkpoint.

The qualified shadow→canonical archive→isolated File/SQLite restore path retains
committed dependency archives, terminal lease facts and later canonical writes.
It does not preserve every unreferenced old-source archive or raw historical
receipt. R5/T4 now qualifies those original bytes through full-state backup and
inert independent readback; it still must qualify their authorized adoption
before deleting caller chains that own live recovery. Source hashes and canonical
archive verification alone cannot substitute for that acceptance. Supported
backup-format and original-receipt recovery retain their
separate upgrade boundary. See the
[archive scope](../../reference/authority-archive.md).

Reviewed source admission now rejects unsupported lease JSON filenames,
non-regular records and linked source subtrees instead of silently omitting or
following them. The existing typed coordination owner verifies exact source
bytes under shared locks; Python retains filesystem transport. Regular retained
lease history remains witnessed without granting a live lease. This closes a
bounded source-inventory gap; complete cold-source import, original-operation
recovery, packaged App adoption and the reversible developer trial remain on
the [existing migration/release path](../../reference/local-authority-provider-selection.md#20-compatibility-cutoff-and-release-sequence).

审核源准入拒绝不支持的租约 JSON 文件名、非普通文件和链接子目录，不再静默漏读
或跟随链接。既有 TS coordination owner 在共享锁内核对原始字节；Python 保留
文件系统传输。普通租约历史仍参与源见证，不产生新执行授权。这仅关闭有界源盘点
缺口；完整冷源导入、原操作恢复、打包 App 采用和可逆开发者试用继续沿既有迁移
与发布路径验收。

New-Goal App recovery is a separate bounded R5/T4 gap: after Goal/Todo commit,
Host startup or a lost response must resume the frozen original operation,
without regenerating a creator or duplicating its Todo/Session/Turn. Reuse the
typed action review/checkpoint and native acceptance owners; show committed
steps without claiming model execution or Goal completion. The [L9 checkpoint](shared-goal-authority-state-provider-v0.md)
retains installed CLI/HTTP/packaged App negative and restart qualification,
while old-Goal migration, real-model first-Turn and D2/release-default gates stay
independent.

The [Goal instance/recovery RFC](goal-instance-identity-and-orphan-recovery-v0.md)
adds a bounded R5 dependency for R2/R3 retirement and late-result safety. The
codec and source-session lifetime transaction exist; attached Chat, handoff and
Turn-journal fences have individual qualification, and #5389 adds quota
settlement. First-party host enforcement is partial; remaining inventory owners,
old-writer/effect-drain qualification, M4 recovery and M5 product acceptance stay
open in #5206. Reuse those TS/provider owners and the creation/collaboration
journey above. R6 service identity and D1–D3 promotion remain separate. This
checkpoint does not activate identity or make every R1–R4 change wait for the
full lifecycle.

### R6: Local/Cloud Convergence

- **Cross-person product path** See [Shared Authority R6 qualification](shared-goal-authority-state-provider-v0.md#cross-person-delivery-under-r6). M1 exercises default-deny resource access and shared reading. M2 exercises cross-computer work and return together with Live Team L1/L2. M3 retains the full G3/R6 exit below.
- **Owner:** shared-authority provider/service, session host adapters and collaboration. Extend existing PostgreSQL admission/identity-rotation foundations; do not rebuild the store.
- **Delivery:** authenticated transport, tenant/Goal/actor authorization, host identity and capability admission. Cross-host request/receipt/wake flows use their owners. Handle disconnection, lease expiry, stale workers, service restart/restore incarnation and ambiguous commit.
- **Exit:** at least two real hosts, including one cloud worker, collaborate in an isolated tenant; wrong-tenant/actor, revocation and split-brain negatives pass. Shared budgets/admission have explicit ownership; local quota is not a distributed resource reservation.
- **Rollback:** stop remote admission, retain committed facts and drain; do not import or rebind another host's raw session data.

A useful precursor may keep one already-supported local authority and execute
cloud work through a scoped host facade. It can advance R2/R3 and qualify a
provider adapter without deploying a shared database service. Label it **single
authority, mixed execution**: it does not pass G3/R6's independent-host recovery,
shared reservation or service qualification. Never clone independently writable
Goal state into the cloud; full R6 retains its authenticated-service and D1–D3
requirements. Evaluate each continuation profile separately, with no concurrent
outer Turn and native Goal driver on one binding.

### R7: Hundred-Agent Qualification

- **Owner:** existing directory/projection, quota/scheduler, authority/provider and host supervisor. The manager consumes bounded summaries, pages and evidence on demand.
- **Order:** make the 25th and later registered Agents discoverable by stable identity/pagination, then qualify concurrent cohorts of 10, 30 and 100+. Retain the bounded eight-lane plan contract; organize larger work as traceable batches/subgoals rather than changing the limit to 100.
- **Scheduling:** coalesce wakeups, back off, bound provider/host admission and budgets, preserve fairness and isolate failures. The existing scheduler remains the only scheduling owner. Completion/failure/decision events drive attention; periodic readback repairs gaps. Do not put every peer into every Agent's prompt each turn.
- **Exit:** at each size record registered/active counts, passed/failed/untested cases, p50/p95 queue/recovery latency, time to first useful action, duplicate effects, rejected stale writes, cost per accepted artifact, human interventions and queue/history growth. Freeze budget, load and SLO before experiments; do not tune thresholds after seeing results.
- **Final acceptance:** users submit and revise a macro-goal through both entries; heterogeneous local/cloud workers deliver dependent artifacts continuously. The manager detects blockers, replans within grants, reports and closes the Goal through independent acceptance. No duplicate protected effects or stale/unauthorized commits; performance claims need real measurements. Run synthetic pressure before an explicitly authorized live cohort. This plan starts no hundred-Agent paid run.
- **Rollback:** reduce concurrency/admission while retaining registrations, history and reconciliation; never weaken correctness gates.

Heartbeat command guidance preserves the selected registry through guard, action
selection, recovery and settlement, independently of the caller's working
directory and runtime root, including contract rebuilds for retained selections
and required capability reads. File/SQLite fixtures execute generated settlement
commands from a conflicting-registry directory and verify one-spend replay.
This qualifies bounded routing; it does not qualify host latency or fleet scale.

## 7. Execution and Review Contract

Select one complete, verifiable slice whose prerequisites hold. Anchor every slice on **net terminal accepted outcome within comparable full budget ($\Delta J(B \mid s_0) > 0$) or lower human-attention / control-plane overhead for equal accepted quality**: schema fields, read receipts, graph edges, replan counts, leaf-RPC migrations and dated status paragraphs are process artifacts, not outcomes. Check latest main and canonical Todos first; qualify existing work instead of rebuilding it, update existing tasks and retain supersession lineage. Keep routine uncontested turns zero-ceremony: do not add mandatory per-Turn forms, extra RPC round trips or prompt micro-scheduling when no governance trigger fired. These cards are a static roadmap. Actual assignees, status, PRs and blockers belong in LoopX Todos.

Each implementation Todo/PR must answer:

1. **Outcome:** user action and before/after behavior; R card, owning RFC acceptance ID, and how the slice advances terminal accepted outcome or reduces human-attention / control-plane tax without adding quiet-turn ceremony.
2. **Facts:** baseline/head, shipped dependencies and unresolved fields/states; inspect code, not PR titles.
3. **Ownership:** one semantic owner, provider/profile and real callers; deleted decisions/writers and compatibility callers retained for a concrete reason.
4. **Invariants:** independent expected outcomes before characterization/negative tests; repair incorrect rules rather than updating goldens to hide defects.
5. **Failure:** select applicable no-effect rejection, concurrency, timeout, partial commit, crash/replay, stale-basis and default-off parity cases.
6. **Product:** CLI/managed, packaged frontend and Lark interaction, readback and feedback; verify why companion work is unnecessary, and label untested surfaces.
7. **Delivery:** explicit staging, DCO, relevant canary, public-boundary scan and PR; retain real authority gates and first-screen PR evidence.
8. **Continuation:** one executable successor, changed dependencies/blockers and rollback. Fields, read receipts, graph edges, replan counts, passing tests or an arbitrary receipt do not establish a full milestone or measured uplift.

Less capable execution Agents can repair specified counterexamples and perform mechanical migration within this contract. New authority, state machines, cross-host identities and incompatible schema changes require the relevant owner's review of the exact diff, rules and evidence; model class or Agent self-assessment is not the oracle. The bounded future-facing pass should remove duplicate knowledge—consolidating repeated validation, digest/truncation helpers, decision/research stage codecs and fragmented companion prose onto shared typed owners rather than layering parallel feature modules; larger adjacent refactors become scoped successors.

Recommended first batches: R1 semantic/readback repairs as a cohesive change; then durable recovery and source-basis constraints on the same path; then R2 small-team acceptance. Existing-result delivery repairs under R3 and selected-profile qualification preparation under R5 may proceed in other tasks without concealing R1 blockers.

## 8. Recent Steward Delivery Audit and Evidence

Current main has a steward channel, executor configuration, team-plan confirmation, initial Todo materialization and a local peer directory. Recent delivery is useful: it reuses the canonical Todo owner and preserves same-Goal validation and audience boundaries. It has not yet demonstrated a steward coordinating continuously working Agents through independent Goal acceptance and automatic return. Existing tests mainly prove local paths; some plan commitments disappear at materialization, and unsuccessful outcomes are not fully distinguished from success.

The target is an owner expressing goals, adding constraints and changing direction through the local frontend or Lark, while a persistent steward investigates, organizes work, coordinates local managed and cloud Agents, recovers failures and reports verifiable outcomes. The scale target starts with hundreds of registered Agents, then qualifies hundreds of simultaneously active Agents. Registration count, active executors and measured throughput must be reported separately.

Progress means another independently reproducible user journey, not more fields or merged PRs. This assessment concerns commits and implementation. It does not infer quality from model or author identity, or attribute adjacent contributors' changes to one Agent.

### Useful Delivery and Its Limits

| Area | Reusable facts | What they do not establish |
| --- | --- | --- |
| Channel and configuration | `steward_executor` machine configuration and channel readback; private Codex `trusted_owner` in `manager_runtime`; #4510, #4557 | Equivalent capable, persistent tool sessions through single-segment DSH Chat |
| Team intake | #4519/#4522/#4524/#4535/#4538: bounded plan, Goal identity, registration validation, Todo owner and receipts; #4547/#4548/#4552: frontend confirmation and browser fixture | Team launch, enforced budget, Goal-intent alignment or the same qualified Lark path |
| Peer discovery | #4544: same-Goal local directory, 24-row cap, explicit presence/lease coverage gaps | Complete discovery of 100 Agents, authenticated remote identities or takeover/lease authority |
| TS kernel | Typed owners and partial whole-transaction cutovers for Todo, lease, quota/replan | Every writer migrated, or new Python orchestration automatically satisfying replacement-first |
| Shared authority | `AuthorityStore`, File/SQLite candidates, PostgreSQL store/service admission seam, recovery and conformance foundations | A deployed authenticated cross-host service, a promoted default provider or distributed quota |
| Alignment | Stage 1/2 source-basis reader and amendment admission/retention | A full Goal-intent revision in `source_basis_digest`, or Stage 3 automatic commit |
| Managed execution | `turn run-once`, managed step, attached broker and executor fences | Unattended long-horizon supervision from one bounded segment, or a healthy executor for every registered Agent |
| Semantic peer delivery | Existing Inbox/reply owners now carry immutable briefs, same-Goal peer requests, explicit result consumption and original-conversation readback; [real managed demo](../../../examples/collaboration-delivery/README.md) | Controller-driven phases do not qualify autonomous scheduling, cross-host/Lark peers or full G1/M2–M4 |

### Verified Findings

These are synthetic-fixture results at the exact baseline, without live user content. F1–F4 exercise existing `ChatActionService.preview/apply` with isolated Goals. F4 injects failure immediately before the second Todo write; the other writes use the actual local Todo writer. F5–F7 are source/contract findings.

**R1 acceptance coverage checkpoint.** New owner acceptance configurations must
explicitly select named work or all advancement work; bounded experiments no
longer implicitly gate future independent tasks. Legacy contracts retain their
scope until owner reconfiguration. Claim, lease, completion, verification and
read-only delivery surfaces share the TS acceptance owner. A blocker ACK remains
a wait checkpoint, not recovery completion; scope correction must prove restored
independent admission without weakening task-level validation. See the
[acceptance contract](../../reference/goal-acceptance-observations.md#owner-authorized-contract-v0).
This narrows a local recovery gap, not the full R1/R2 coordination acceptance.

**R1 transaction checkpoint.** Team-plan admission and whole-batch planning now live in `work_items/team_plan.ts`. Confirmation assigns all admitted lanes in one write with a durable operation receipt; identity is proposal + lane, never Todo text. File/SQLite authority uses the existing CAS and receipt owner; legacy Markdown writes the records and immutable receipt together under its existing fence and lock. Exact replay reads historical results even after a receiver changes, completes or deletes work. A precommit failure creates no lane prefix, and pending canonical display delivery requires recovery before Chat reports verified success. The card names partial assignments and gaps; quota/stop remain advisory and an explicit enforcement claim is rejected. Agent-originated settlement binds the same state basis at its journal's first write and re-reads it at settlement; a plan whose basis is missing or moved, or whose every lane is a gap, is a typed failed receipt that creates no Todo and replays unchanged.

This closes the local assignment/retry portion of F4, not R1's collaboration acceptance. Registered receivers are assigned without being impersonated as authors; agent-originated settlement cannot assign another peer without owner confirmation. Assignment does not attest receiver adoption, a lease, execution, dependency consumption or independent acceptance. Do not add a second confirmation to ordinary already-authorized work. Gap resolution requires new explicit intent; replay must not silently extend the confirmed subset. The fingerprint binds current local state and canonical revision, not a full shared Goal-intent transaction. Local registry and active-state guards now remain held through the typed commit: native token claims survive caller exit, changed source bytes reject new assignments, and expired handoffs can only replay an exact committed receipt. Registry contention returns a retryable failure without creating work; canonical display recovery runs after the source guards release. Failed retry-safe Team Plan proposals retain their original review identity after Goal or manager workspace reload; retry revalidates current source facts and recovers existing assignments rather than generating a new proposal. Stale, gated and unsafe failures remain unavailable for this recovery, including in the already-open drawer. Chat recovery resolves the current registered Goal and source before receipt lookup; a removed Goal or unreadable bound source can block recovery. Canonical display recovery follows the current registered source, so this slice does not recover a deleted source binding. R2/R3/R4 still own executor qualification, receiver adoption/result return and shared intent/authorization; the cross-host Turn lease is not a plan barrier.

Validation: production Chat apply and real file projection recovery; packaged confirmation card; typed batch cases on FileAuthorityStore and an isolated PostgreSQL server, including equal-text identities, concurrent commit, invalid final lane, lost response and receiver changes. These fixtures do not qualify Lark transport or cross-host worker execution.

| ID / Priority | Trigger, result and consequence | Location and successor |
| --- | --- | --- |
| F1 / P0 | A plan declares P0, apply succeeds, and `list_goal_todos` returns null `priority`. Lane acceptance, quota envelope and stop condition also do not enter this apply path's work/execution constraints. Confirmed commitments differ from actual work. | `governed_transition_proposal.py::_apply_team_plan` passes text/action/claim; `team-plan-preview.ts` displays the declarations. → R1 |
| F2 / P0 | Change the active-state objective after preview without changing registry bytes; the old plan still returns `team_plan_applied`. Preview binds registry bytes, not intent or relevant work/authorization facts. | `chat_actions.py::_registry_fingerprint`, `_apply_team_plan`; `_intent_basis_for` reads only at apply and may omit the result. It is not a commit precondition. → R1/R4 |
| F3 / P1 | Every lane is unregistered and zero Todos are created, but the result is `team_plan_lanes_already_present`, `projection_verified: true`, and an empty Todo id. Success language hides missing staffing. | `chat_actions.py::_apply_team_plan`; the existing gap test checks only the empty list. → R1 |
| F4 / P0 | Failure on the second lane leaves the first Todo committed, the Chat proposal `applying`, and no complete receipt. Manual retry fills the gap; durable per-lane reconciliation, automatic recovery, an execution barrier and replay after intervening work changes are not demonstrated. | Multiple `add_goal_todo` calls precede checkpoint; the Chat caller supplies empty receipts and a no-op checkpoint. → R1 |
| F5 / P1 | `intent_basis` and prose calling it a canonical intent revision overstate the evidence. Alignment explicitly defines a source-facts/event-axis digest, plus the applicable Todo revision, rather than the complete intent envelope. | `goals/shared_goal_alignment.py` module contract and the old harness-selection team section. → documentation correction here + R4 |
| F6 / P1 | `ready` validates registration and action kind, not runtime binding, actual tool eligibility or configured execution capacity. Having gap reason codes does not prove those conditions are machine-detected. | `validate_steward_team_plan_preview`; `agents/directory.py` explicitly has no presence provider. → R2 |
| F7 / P1 | The manager RFC still calls delivery a proposal, the selection RFC still says no frontend confirmation surface, and later paragraphs separately add shipped progress. The authority introduction still says service admission is unshipped. This can cause duplicate work or skipped gaps. | This revision aligns checkpoints, compresses stale progress and establishes one roadmap. Do not repair competing current truths by appending another dated paragraph. |

The assessment is to retain the useful local implementation and boundary discipline, while strengthening cross-module semantic preservation, recovery, current-state maintenance and whole-journey acceptance. The current product is suitable for bounded trials and hardening. Plan confirmation, one answer or a test count cannot substantiate hundred-Agent long-horizon coordination.

At the stated baseline with source-checkout Python 3.13.13, these groups returned **69 passed** and **108 passed**, respectively:

```sh
uv run --extra test python -m pytest -q tests/test_steward_team_plan_preview.py tests/test_steward_team_plan_apply.py tests/test_chat_team_plan_action.py tests/test_manager_team_plan_guidance.py tests/test_manager_channel_binding.py tests/control_plane/test_peer_agent_directory.py tests/capabilities/test_steward_executor_machine_defaults.py tests/capabilities/test_manager_runtime_profile.py
uv run --extra test python -m pytest -q tests/test_turn_managed_executor_binding.py tests/test_loopx_turn_managed_step.py tests/test_attached_session_cli.py tests/test_manager_context_handoff.py tests/test_manager_context_roundtrip.py tests/control_plane/test_shared_goal_alignment.py tests/control_plane/test_shared_goal_alignment_cli.py
```

These 177 tests are not a full repository run or live cloud/model, packaged-browser, Lark or PostgreSQL qualification. The #4552 browser fixture and live source-read record in the selection RFC are historical evidence, not rerun here, and do not qualify team execution. F1–F4 reproduction steps are fixed in the findings table; implementation should add the corresponding independent semantic regressions to existing tests, not commit temporary diagnostic scripts or private run logs.

Update the current assessment, card boundaries and qualifying evidence in place. Move long historical ledgers to companions and keep domain RFC status synchronized. If domain state/authority/migration contracts conflict, stop affected implementation and repair the documents rather than overriding accepted authority through this roadmap. Merging this document accepts a discoverable, claimable design route; it does not complete R1–R7 or pass implementation and promotion gates.

## Appendix A: Execution ledger

Dated checkpoints for this RFC are files under
[`ledger/loopx-overall-roadmap-v0/`](ledger/loopx-overall-roadmap-v0/), one dated
entry per change, named and paired per [the ledger convention](ledger/README.md).
An entry states what the change measured, what it changed, and what it did not
establish; this body keeps only a pointer to it.

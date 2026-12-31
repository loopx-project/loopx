# Architecture RFCs

Architecture RFCs are public design proposals. Each RFC should name its
decision boundary, non-goals, smallest useful implementation slice, and
validation criteria. An RFC may describe future work; current behavior is
defined by the implementation and stable reference contracts.

Start new proposals from the [RFC template](TEMPLATE.md). Existing RFCs should
adopt its maintenance contract when substantial revision would otherwise mix
stable design, current progress, and historical evidence.

### When a change needs an RFC

Write an RFC, or amend the normative sections of an existing one, when a
change does any of the following:

- creates, moves, or removes an owner or source of authority;
- changes default behavior;
- makes a state or schema change that is not purely additive;
- introduces an irreversible or multi-step migration;
- defines a contract that several capabilities or hosts must follow.

Most changes do not need an RFC. Examples are an additive, backward-compatible
field on an existing projection or packet; a bug fix that restores documented
behavior; and new tests, smokes, diagnostics, or documentation. For these,
update the owning [reference contract](../../reference/contracts/README.md) or
capability README, and put a short design note in the pull request. The note
covers the problem, the field semantics, compatibility, and validation.

An RFC is sized by its decision, not by the template. The template's twelve
sections are a checklist. A section that cannot apply takes one line,
`Not applicable: <reason>`, and an appendix is added only when it first has
content. The Chinese mirror follows the same compact shape and stays
synchronized for normative sections.

The [Current Technical Directions](../../project/technical-directions.md) page
maps RFCs to strategic programs, contribution routes, and promotion gates.

## How to read this index

The sections below are technical ownership areas, not maturity levels. Each
primary RFC appears once under its nearest architectural owner even when it
also affects other areas.

A merged active RFC is **Accepted**: it is a qualified design basis and its
bounded implementation slices are available to claim. Draft and review describe
an unmerged proposal, not a lifecycle state in this repository. Superseded,
Retired and Rejected documents remain historical, not claimable active designs.

Design acceptance and delivery maturity remain separate facts:

- The generated [lifecycle index](STATUS.md) reads each RFC's canonical header.
- **Delivery on `main`** records verified implementation maturity. Merge does not
  prove implementation, live qualification, a new default, or promotion.
- **Current boundary** names what is real now, remaining work and applicable
  entry gates. Claiming a slice still respects its authorization and exit criteria.

Within an RFC, keep the same separation:

- normative sections define the current decision and acceptance contract;
- a dated execution ledger records shipped slices and experiments without
  silently changing that contract;
- a decision log records explicit approval and the sections it changed;
- an evidence registry maps claims to reproducible, public-safe proof.

Do not append progress reports to a normative delivery plan. Dated checkpoint
logs live in [`ledger/<rfc-slug>/`](ledger/README.md), one entry per date and
slice, with the RFC body keeping only a pointer. The generator rejects dated
execution headings above the first appendix, while permitting normative
checkpoint contracts and historical appendix records. Schema
reduction is never an incidental
cleanup: the RFC or PR must name each removed field, document producer/reader/
writer and compatibility research, define migration and rollback, prove the
claimed semantic equivalence, and record explicit maintainer approval.

This index was last audited against `main` on **2026-12-30**. Update an entry
whenever its RFC status, promoted behavior, or meaningful delivery boundary
changes.

### Decision ownership / 决策归属

Audit baseline / 审计基线 `fc2e836403`. Follow the first link in each row
for the decision. The other contracts own the inputs or checks listed beside
them. A new source of evidence cannot grant a new Turn or authorize a write.
每行首链是该决策的唯一入口。其余文档各自约束输入或验收，新增证据不能授权新一轮执行或写入。

| Decision and owner / 决策与主文档 | Retained scope / 保留职责 |
| --- | --- |
| [Controller selects the next segment / 控制器选择下一段工作](controller-executor-unified-contract-v0.md) | [Feedback granularity / 反馈粒度](hierarchical-agent-stride-control-v0.md) · [Progress measures / 进展尺度](target-yardstick-stride-decisions-v0.md) · [Frontier evidence / 前沿证据](goal-frontier-evidence-and-vision-v0.md) · [Outcome refinement / 目标细化](goal-outcome-refinement-v0.md) · [Learning signals / 学习信号](mechanism-convergence-and-learning-loop-v0.md) |
| [Worker session retrieval / 工作会话检索](worker-session-retrieval-v0.md) | [Context limits / 上下文边界](history-working-set-context-policy-v0.md) · [Acceptance gates / 验收门槛](session-retrieval-benchmark-study-v0.md) · [Memory substrate / 记忆底座](cross-session-memory-substrate-v0.md) · [Evidence provider / 证据提供方](obelisk-session-evidence-provider-v0.md) · [Session modes / 会话模式](agent-session-execution-modes-v0.md) · [Utility attribution / 效用归因](post-outcome-memory-utility-attribution-v0.md) |
| [Effect execution / 效果执行](agent-loop-effect-interpreter-v0.md) | [Measured spend / 实测消耗准入](measured-spend-admission-v0.md) · [Scheduling eligibility / 调度资格](automatic-execution-admission-v0.md) · [Provider authorization / 提供方授权](provider-effect-acceptance-v0.md) · [Usage reporting / 用量展示](goal-usage-token-cost-v0.md) |

A Controller recommendation still needs admission. Keep retrieval prompts
off by default. A silent prompt can still allow explicit search, so use a
retrieval-disabled control for evaluation. A due schedule and available
budget still require permission for the particular effect.
控制器建议仍须经过准入。检索提示默认关闭，静默提示下仍可能显式搜索，评测对照组须禁用检索。
即使调度到期且预算充足，具体操作仍须单独获得授权。

### Lifecycle index and supersession

[`STATUS.md`](STATUS.md) ([中文版](STATUS.zh-CN.md)) is the generated
lifecycle index. It groups every RFC into `Accepted`, `Superseded` and
`Retired` (`Retired`, `Rejected`) from its own header. README entries retain
hand-audited delivery facts and do not cache lifecycle states. Change the English
header and its Chinese mirror, then run
`python3 scripts/generate_rfc_status_index.py --write`; `--check` rejects stale
indexes, invalid headers, lineage and dated execution entries in normative sections. Validation
failure leaves the generated files untouched.

- Use exactly `Accepted`, `Superseded`, `Retired` or `Rejected`, optionally followed
  by punctuation and a note. New merged RFCs use `Accepted`.
- Every header declares `**Supersedes / closes:**` as `none` or local RFC links.
  Targets must exist, and English/Chinese declarations must identify the same RFCs.
- A `Superseded` RFC names its successor in `**Superseded by:**`; the
  successor reciprocally names that predecessor in `Supersedes / closes`.


## Bilingual changes

Existing English/Chinese RFC pairs and their ledger entries must both have a
diff in the same PR. Before committing, run
`python3 scripts/check_rfc_bilingual.py --base origin/main --staged` (including
earlier branch commits). Before merge, run
`python3 scripts/check_rfc_bilingual.py --base origin/main --head HEAD`, using
the PR's actual target branch and reviewed head. Source-checkout
`uv run --extra test loopx canary premerge --from-git-diff` includes this direct
blocking check in every tier. CI waiting and admin bypass do not waive it.
Only committed changes satisfy the merge check. It compares from the merge base,
includes paired deletion/renaming, and leaves legacy single-language files alone.
Paired diffs do not certify translation accuracy.

## Overall Product and Delivery Roadmap

- [LoopX Overall Roadmap v0](loopx-overall-roadmap-v0.md)
  ([中文版](loopx-overall-roadmap-v0.zh-CN.md))
  - **Delivery on `main`:** Planning and audit evidence, not runtime promotion.
  - **Current boundary:** Maps every primary RFC and important
    non-RFC domains into 13 streams, G0–G5 product milestones, R1–R7 core
    execution cards, **Verify Tree-centered evolution & subtraction** (`#9664`
    design, `#9262`, `#9508`, `#9570`), and the **#9852 Architecture Convergence
    & Stabilization** program (P0-1–P2-2, including refined P1-1 KV-cache-first
    / VerifyTree-gated context delivery and P0-3 VerifyTree-backed Two-Tier CI).
    Covers product, multi-LoopX-Agent collaboration/handoff, kernel, hosts,
    memory, cost, security, operations, research, releases, community and
    adoption. Domain contracts retain their authority gates.

- [App conversations and reusable asynchronous work delivery](app-conversation-and-async-inbox-v0.md)
  ([中文版](app-conversation-and-async-inbox-v0.zh-CN.md))
  - **Delivery on `main`:** Conversation-entry repair through existing Chat and explicit typed forms;
    the full managed/attached App journey is not qualified.
  - **Current boundary:** App-first conversation continuity, truthful activity,
    public-safe golden queries and a replacement-first TS async inbox plan.

## Control-Plane Kernel, State, And Migration

- [Complete State Recovery and Controlled Reactivation v0](complete-state-recovery-v0.md)
  ([中文版](complete-state-recovery-v0.zh-CN.md))
  - **Delivery on `main`:** Bounded M1 archive verification and inert File/SQLite
    inspection are implemented through `backup-state verify`, loopback HTTP and
    the packaged Settings journey.
  - **Current boundary:** Existing owners inspect a new inert copy; every v0
    audit remains held for incomplete capture/owner metadata, with
    `execution_authority_granted=false`. M2 capture consistency and M3 controlled
    reactivation remain open; verification grants no activation or live-state mutation.

- [Verify Tree: Layered Verification for Semantic State Machines and System Evolution v0](verify-tree-v0.md)
  ([中文版](verify-tree-v0.zh-CN.md))
  - **Delivery on `main`:** Bounded Turn/provider/File-journal recovery is
    implemented and exercised through the production Turn entrypoint with a
    synthetic provider ledger; Steward exact-head review Lean proofs (`#9546`)
    and Verify Tree architecture (`#9664`) are merged; full M2 composition and
    live Verify Tree fold-gate cutover remain open.
  - **Current boundary:** Organizes user outcomes, single-owner semantic state
    constraints, replayable counterexamples and versioned evidence across types,
    TLA+/TLC, Lean 4, production replay and behavior-first efficiency probes,
    governing task improvement, tree evolution and subtractive refactoring
    without adding a second runtime or state writer.

- [Atomic Kernel Verification v0](atomic-kernel-verification-v0.md)
  ([中文版](atomic-kernel-verification-v0.zh-CN.md))
  - **Delivery on `main`:** Lean models and local File/SQLite cases cover
    selected Turn interruptions and receipt repair.
  - **Current boundary:** Compare admission, decisions, durable records and
    independent receipts. Cross-store equivalence and complete isolation of
    historical reads across Goal lifetimes remain open.

- [Monorepo Distribution and Small-Kernel Runtime Composition v0](monorepo-distribution-split-v0.md)
  ([中文版](monorepo-distribution-split-v0.zh-CN.md))
  - **Delivery on `main`:** Source-built Core runs and recovers checked tasks.
    Workspace and optional capability wheels install alongside the same Core.
    The Standard CLI extra pins Recall, Issue Fix and Pull Request Review.
  - **Current boundary:** See §9 for Core acceptance and §11 for the remaining
    R1 and M3 gates. [#5072](https://github.com/loopx-project/loopx/issues/5072)
    tracks distribution qualification. [#9852](https://github.com/loopx-project/loopx/issues/9852)
    P2-1 proposes further package and CLI reductions.

- [Measured Spend Admission v0](measured-spend-admission-v0.md)
  ([中文版](measured-spend-admission-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; no ceiling record, admission change or
    status field is shipped.
  - **Current boundary:** Adds an opt-in token or USD ceiling to the existing
    quota admission boundary and reads observed spend from the existing
    `run_usage_v0` rows. Unconfigured behavior is unchanged on File and SQLite.
    Mid-turn provider enforcement, a second spend ledger and pricing backfill
    remain open.
- [Automatic Execution Admission v0](automatic-execution-admission-v0.md)
  ([中文版](automatic-execution-admission-v0.zh-CN.md))
  - **Delivery on `main`:** M1 policy, managed Turn admission and M3
    settings/readback companions are implemented; host promotion remains unqualified.
  - **Current boundary:** The quota owner retains scoped interval policy and
    durable start reservations; managed dispatch confirms starts through its
    existing journal, while settlement replay skips admission. Settings, CLI,
    Dashboard and selected-Agent Lark status consume owner-produced eligibility.
    App timer-to-hook coverage and non-Turn launchers remain unqualified;
    interval eligibility grants neither execution permission nor budget.

- [Human-confirmed domain operations v0](human-confirmed-domain-operations-v0.md)
  ([中文版](human-confirmed-domain-operations-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only.
  - **Current boundary:** Separates generic authenticated interaction, optional
    financial execution and venue adapters. Defines shared frontend/Lark
    confirmation and automatic outcomes; no runtime or trading permission added.
- [Provider-side authorization at effect acceptance v0](provider-effect-acceptance-v0.md)
  ([中文版](provider-effect-acceptance-v0.zh-CN.md))
  - **Delivery on `main`:** Design only; no runtime integration or qualified provider.
  - **Current boundary:** Defines an opt-in provider-owned transaction that
    orders current policy and revocation with one-use authorization, effect
    commit, and an immutable result. Strict operations also require a current
    source-owned Goal admission witness and an independent LoopX qualification
    receipt. Existing behavior is unchanged.
- [Agent Loop Effect Interpreter v0](agent-loop-effect-interpreter-v0.md)
  ([中文版](agent-loop-effect-interpreter-v0.zh-CN.md))
  - **Delivery on `main`:** Core implemented; bounded adoption continues.
  - **Current boundary:** Effect request, interpretation, observation,
    settlement, and typed Effect Program foundations are shipped. Replan
    planning/ACK stays domain-local until a second real lifecycle justifies
    extraction.
- [Router–Controller–Worker Architecture and One Governed Work Contract v0](controller-executor-unified-contract-v0.md)
  ([中文版](controller-executor-unified-contract-v0.zh-CN.md))
  - **Delivery on `main`:** Design only; no unified schema or dual-session profile is implemented.
  - **Current boundary:** Replaces permanent quota/Turn packet views with one
    contract including differential context; a steward router coordinates Agent
    units, each binding a controller and worker with asynchronous interaction.
    Existing Core/request/session owners retain authority, identity and recovery.
    C1–C9 connect concrete refactors, real host adoption and complete-cost
    qualification without changing defaults or launching experiments.
- [Verifier Hook Co-Design v0](verifier-hook-co-design-v0.md)
  ([中文版](verifier-hook-co-design-v0.zh-CN.md))
  - **Delivery on `main`:** Bilingual RFC, TypeScript interface and executable contract fixture ([#9262](https://github.com/loopx-project/loopx/pull/9262)), plus BYOC Domain Verifier isolation ([#9570](https://github.com/loopx-project/loopx/pull/9570)).
  - **Current boundary:** Defines `VerifiedClose` (`KeepRaw -> FoldToReceipt -> EpochReset`), out-of-tree Oracle vs. Yardstick separation, and L0–L2 capability tiers. Opt-in Todo-unit folding shipped in [#9503](https://github.com/loopx-project/loopx/pull/9503). The first live slice connects one verified child return to the history working-set reader and covers original receipt readback, missing evidence, native recovery and exact C1 settlement replay. Default enablement, additional hosts and broader end-to-end qualification remain open.
- [Recoverable History Working Sets and Context Policy Extensions v0](history-working-set-context-policy-v0.md)
  ([中文版](history-working-set-context-policy-v0.zh-CN.md))
  - **Delivery on `main`:** Opt-in (`default-off`) deterministic receipt-gated
    slices landed on `main` — Stage-then-Swap `EpochReset` prefetch,
    `Quiet-Turn`, and KV/operator telemetry ([#9213](https://github.com/loopx-project/loopx/pull/9213)),
    Todo settlement semantic-unit folding on Codex CLI and DSH ([#9503](https://github.com/loopx-project/loopx/pull/9503))
    consolidated into a single TypeScript owner (`semantic_unit_fold_core.ts`,
    [#9947](https://github.com/loopx-project/loopx/pull/9947)), Agent-proposed
    context strategy (`--context-strategy-mode auto`, zero extra LLM calls,
    [#9864](https://github.com/loopx-project/loopx/pull/9864),
    [#9963](https://github.com/loopx-project/loopx/pull/9963)), plus
    source-digest proof, native Codex resume anti-phantom-savings guards,
    offline token metering, and `KeepRaw` prefix determinism
    ([#9672](https://github.com/loopx-project/loopx/pull/9672),
    [#9676](https://github.com/loopx-project/loopx/pull/9676),
    [#9711](https://github.com/loopx-project/loopx/pull/9711),
    [#9714](https://github.com/loopx-project/loopx/pull/9714),
    [#10066](https://github.com/loopx-project/loopx/pull/10066),
    [#10140](https://github.com/loopx-project/loopx/pull/10140),
    [#10210](https://github.com/loopx-project/loopx/pull/10210)). Design
    discussion [#8450](https://github.com/loopx-project/loopx/issues/8450) is
    closed; ongoing convergence and qualification are tracked under
    [#9852](https://github.com/loopx-project/loopx/issues/9852) (P1-1 Track E)
    and [#4391](https://github.com/loopx-project/loopx/issues/4391) (T02).
  - **Current boundary:** All shipped slices remain strictly `default-off` with
    no default behavior change. Production `VerifierScopeReceipt` fold-gate
    wiring, end-to-end M1–M3 / EdgeBench full-cost qualification, and any
    default promotion remain open. Asynchronous LLM summarization
    (`HistorySummaryProvider`), external `HistoryViewPolicy` extension ports
    (`extensions/manifest.py` remains `capability_action`-only), multi-level
    recursive summaries (M4), and product UI switches are unimplemented and
    deferred unless deterministic receipt-gated folding shows measured
    bottlenecks on the converged OAR host foundation
    ([#9854](https://github.com/loopx-project/loopx/pull/9854),
    [#10260](https://github.com/loopx-project/loopx/issues/10260)).
- [Sparse Working Memory at Context Compaction v0](sparse-compaction-working-memory-v0.md)
  ([中文版](sparse-compaction-working-memory-v0.zh-CN.md))
  - **Retired:** Kernel execution and Workbench activation removed after the
    requester withdrew the unqualified experiment. Strict saved-settings
    compatibility and existing exact capture references remain; see the
    [retirement ledger](ledger/sparse-compaction-working-memory-v0/2026-11-17-retirement.md).

- [TypeScript Control-Plane Migration v0](typescript-control-plane-migration-v0.md)
  ([中文版](typescript-control-plane-migration-v0.zh-CN.md))
  - **Delivery on `main`:** Substantially implemented; active migration.
  - **Current boundary:** Stage 1 and 2A are complete. Stage 2B is cutting over
    whole semantic transactions and retiring Python facades under parity and
    differential gates.
- [Semantic Vocabulary Convergence and Commit-Time Drift Checks v0](semantic-vocabulary-convergence-v0.md)
  ([中文版](semantic-vocabulary-convergence-v0.zh-CN.md))
  - **Delivery on `main`:** M0/M0.5 checks, M1 typed action bindings and M2 Turn
    contract generation are implemented; M3/M4 retirement remains incomplete.
  - **Current boundary:** Repository-wide. A curated registry names kernel
    and cross-runtime vocabularies with `module::Symbol` owners, relations,
    the route-to-disposition projection, the Turn Envelope schema owner, and
    ratchets for legacy should-run fields, py/ts twins, and constant forks; a
    generated inventory maps every other closed-set carrier under `loopx/`; a
    public smoke fails closed on drift in either runtime and on any narrowing
    of the registry itself. Existing generators derive action bindings and Turn
    vocabularies, route projections and controller rules from their declared
    owners; they do not migrate every cross-runtime vocabulary or move value
    authority. No enum merge, slot split or field removal is approved.
- [Shared-goal Online Authority and Pluggable Coordination Provider v0](shared-goal-authority-state-provider-v0.md)
  ([中文版](shared-goal-authority-state-provider-v0.zh-CN.md),
  [validation boundary](shared-goal-authority-state-provider-v0-evidence.zh-CN.md))
  - **Delivery on `main`:** Foundation, provider-contract, and local promotion
    preparation slices implemented.
  - **Current boundary:** Recoverable shared-authority foundations, the
    file-backed reference path, NoKV shadow/recovery evidence, the TypeScript
    store contract, PostgreSQL candidate/conformance coverage, and the
    default-off local shadow/cutover foundations are on `main`
    ([#3529](https://github.com/huangruiteng/loopx/pull/3529),
    [#3669](https://github.com/huangruiteng/loopx/pull/3669),
    [#3798](https://github.com/huangruiteng/loopx/pull/3798)). In-process PostgreSQL
    service admission and identity rotation also exist;
    deployed authenticated remote service and provider promotion remain distinct
    qualification gates. [Cross-person shared access](shared-goal-authority-state-provider-v0.md#cross-person-shared-access)
    defines the resource ACL and identity boundary. [R6 qualification](shared-goal-authority-state-provider-v0.md#cross-person-delivery-under-r6)
    covers shared reading, collaborative research and the cloud worker.
- [Shared Goal Alignment and Governed Amendment Protocol v0](shared-goal-alignment-and-governed-amendment-v0.md)
  ([中文版](shared-goal-alignment-and-governed-amendment-v0.zh-CN.md))
  - **Delivery on `main`:** Stage 1/2 read-only alignment and proposal-admission
    foundations implemented; Stage 3+ remains unshipped.
  - **Current boundary:** Current Todo/lease source-basis projection and retained
    amendment admission have no canonical effect. Full Goal-intent versioning,
    governed commit policy/verifier, lease-impact handling and Stage 3+
    qualification remain unshipped. Manager handoff consumes these boundaries;
    it does not provide another amendment writer.
- [Goal-Oriented Multi-Agent Peer Coordination v0](goal-oriented-multi-agent-coordination-v0.md)
  ([中文版](goal-oriented-multi-agent-coordination-v0.zh-CN.md))
  - **Delivery on `main`:** M0 read-only peer frontier and collaboration
    opportunity projection (`peer_coordination.ts`) and M1 conditional
    default-on `<=300 B` Turn-envelope digest (`peer_coordination_digest.ts`)
    implemented; M2–M3 remain unshipped.
  - **Current boundary:** Projects bounded `peer_frontiers` and deterministic
    `collaboration_opportunities` (`shared_target_collision_risk`,
    `peer_verification_needed`, `peer_unleased_lane_attention`,
    `shared_domain_synergy`, all with `grants_authority: false`) onto
    `shared_goal_alignment_v0`, and automatically injects cursor-deduplicated
    `peer_coordination_digest` (`<=300 B` including field key; omitted at `0 B`
    when single-agent, unchanged, or opted out) into `TurnEnvelope` on
    `loopx quota should-run`. Cooldown-gated bilateral `manager-inbox`
    handshakes (M2) and host-neutral live route observers (M3) remain open.
- [Goal contract evolution and bounded working context v0](goal-contract-evolution-v0.md)
  ([中文版](goal-contract-evolution-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; existing objective revision and additive
    outcome maintenance remain the implemented boundary.
  - **Current boundary:** One authorized change set for objective and requirements,
    retained version history, scoped peer adoption and bounded indexed context.
    R4/R5 own migration; real model recognition, packaged recovery, shared-store
    concurrency and outcome/cost qualification remain open.
- [Persistent Goal outcome refinement v0](goal-outcome-refinement-v0.md)
  ([中文版](goal-outcome-refinement-v0.zh-CN.md))
  - **Current boundary:** Supporting outcomes preserve cumulative requirements
    through the existing Goal authority. Installed/model adoption and comparative
    benefit remain unqualified; declarations do not grant execution authority.
- [Goal-guided Turn scope across Vision, Replan, AcceptanceTree and behavioral evaluation v0](goal-frontier-evidence-and-vision-v0.md)
  ([中文版](goal-frontier-evidence-and-vision-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only. Existing Vision and replan behavior remains in place.
  - **Current boundary:** Use current requirements and evidence to scope work.
    Test actual decisions across roles and context deltas separately from replan triggers.
    Sustained next-Turn behavior and cost remain unqualified.
- [Goal Direction Baseline v0](goal-direction-baseline-v0.md)
  ([中文版](goal-direction-baseline-v0.zh-CN.md))
  - **Delivery on `main`:** M1's provider-neutral, Agent-scoped read model and
    explicit local M2 candidates exist; general activation and live model
    consumption remain unqualified.
  - **Current boundary:** The candidate path includes source-backed read offers,
    same-Agent revision acknowledgement and cold readback. M1 capacity/receipt
    decisions and M2 consumer/recovery UX approval remain pending. Observations
    do not create work, rewrite Vision, change Goal routes or grant authority.
- [Goal Continuity Across Restart and Replacement](goal-immutability-coherence-defense-v0.md)
  ([中文版](goal-immutability-coherence-defense-v0.zh-CN.md))
  - **Delivery on `main`:** Non-normative follow-up design record.
  - **Current boundary:** Retains qualification scenarios under existing Goal
    instance, direction, amendment and handoff owners; combined journeys remain
    unqualified and no new runtime contract is introduced.
- [Goal Artifact Lifecycle Projection v0](goal-artifact-lifecycle-projection-v0.md)
  ([中文版](goal-artifact-lifecycle-projection-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only.
  - **Current boundary:** Milestones, blocking guards, and legal transitions are
    specified as a read-only projection; no canonical lifecycle projection has
    shipped.
- [Goal Instance Identity and Orphan Recovery v0](goal-instance-identity-and-orphan-recovery-v0.md)
  ([中文版](goal-instance-identity-and-orphan-recovery-v0.zh-CN.md))
  - **Delivery on `main`:** The guided orphan fence and M0 codec are joined by
    partial source-session lifetime and binding-owner implementation;
    source-session quota settlement is qualified in #5389.
  - **Current boundary:** Reuse those R5 owners for R2/R3. Complete the remaining
    binding/effect fences and old-writer compatibility before activation;
    orphan resolution and product acceptance remain held. A codec or partial
    owner inventory grants no activation, and R6 and D1–D3 retain their own gates.

- [LoopX Anti-Entropy Governance — General-Purpose TypeScript SDLC Capability and Unified Convergence Route v0](anti-entropy-governance-v0.md)
  ([中文版](anti-entropy-governance-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; M0 offline evidence is complete, with no
    runtime gate or governance loop shipped and no blind test executed.
  - **Current boundary:** Positions anti-entropy governance as a general-purpose
    TypeScript `SDLC Capability` unifying `anti_entropy`, `change_quality`, and
    pre-work deduplication through one engine plus project-configurable
    architecture boundaries. `loopx` is the first pilot in shadow/observe-only
    mode; Tier 2 semantic architecture review and shift-left requirement, design,
    and pre-work checks roll out first, with architecture violations primary and
    LOC secondary (anti-gaming red line: never cut tests, security checks, or
    permission constraints). TypeScript deterministic checks stay experimental
    shadow telemetry, not a blocking gate; promotion requires the §12 independent
    blind-test protocol and its Maintainer Decision Checklist, both still open.

## Planning, Research, And Adaptive Intelligence

- [Actionable Suggestions and Trajectory-Driven Self-Improvement Loop v0](actionable-suggestions-and-rsi-loop-v0.md)
  ([中文版](actionable-suggestions-and-rsi-loop-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; no Core suggestion persistence, trajectory miner, or default change has shipped.
  - **Current boundary:** Defines a sidecar Core `SuggestionProposal` queue and suppression memory (without adding a new Goal lifecycle stage), unifies external signals with local redacted trajectory friction mining, requires root-cause + visual/engineering draft per card, transfers execution authority only on explicit owner `adopt` into Canonical Todo, and evaluates outcomes via 7-day Reflect recurrence and compensatory-turn share.

- [Mechanism Convergence and the Experience Reuse Loop v0](mechanism-convergence-and-learning-loop-v0.md)
  ([中文版](mechanism-convergence-and-learning-loop-v0.zh-CN.md))
  - **Delivery on `main`:** Phase 1 delivered TS ownership of stateless reads,
    heartbeat and session binding plus optional steward follow-up `#11625`.
    C1 Codex preview covers journal readback and original-session recovery.
    C1/C4/C9 cutover awaits both production composition sites and all supported
    readers through final Host input. Historical readers remain until outstanding
    work and recovery windows are reconciled. Active Goal Frontier
    evolution continues under [`goal-frontier-evidence-and-vision-v0`](goal-frontier-evidence-and-vision-v0.md)
    (`#11976`) and [`verify-tree-v0`](verify-tree-v0.md); forecast calibration
    and policy learning remain deferred.
  - **Current boundary:** Reuses Controller C1/C4/C9 and Target/Stride/Explore to
    connect prior expectations, execution, feedback and the next real choice.
    Defines caller migration and duplicate-producer retirement, then staged
    forecast calibration and policy learning. Memory/Skills carry qualified
    knowledge; application receipts are optional adoption evidence, not the
    first-loop prerequisite. No default, training or experiment is activated.

- [LoopX × LayerFS — Engineering Exploration and Evaluation v0](layerfs-engineering-exploration-evaluation-v0.md)
  ([中文版](layerfs-engineering-exploration-evaluation-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; no provider integration or measured benefit.
  - **Current boundary:** Optional execution-workspace provider under existing
    Explore/Host owners; real-environment branch/handoff conformance, then warm
    worktree comparisons and native/passive/governed outcome/cost attribution.
    Filesystem checkpoints do not qualify complete research-state continuation.

- [Provider-Neutral Sandbox Snapshot and Fork SPI v0](provider-neutral-sandbox-snapshot-fork-spi-v0.md)
  ([中文版](provider-neutral-sandbox-snapshot-fork-spi-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal; M0 contract conformance suite in pytest over shipped `ReplayPointRegistry` and `counterfactual_runtime` owners, with zero microVM provider runtime change.
  - **Current boundary:** Optional, default-off, extension-hosted 4-op SPI (`pause`, `resume`, `snapshot`, `fork`, plus `destroy`) keeping control-plane authority externalized outside guest VMs and mapping declared fidelity onto `ReplayFidelity`; M1–M3 live provider integration and controlled trials remain open.

- [Goal-scoped Capability Portfolio and Connector Lifecycle v0](goal-scoped-capability-portfolio-v0.md)
  ([中文版](goal-scoped-capability-portfolio-v0.zh-CN.md))
  - **Delivery on `main`:** Read-only inspection and bounded advice are available.
    The [proposed journey](goal-scoped-capability-portfolio-v0.md#how-an-agent-finds-another-way-to-meet-a-requirement)
    covers method discovery and changing responsibilities across managed Turn
    and attached quota.
  - **Current boundary:** Existing Goal enablement activates supported capability
    behavior without a second Portfolio opt-in. Direct work needs no DAG or
    adoption record; material dependencies use bounded composition. Policy stays
    capability-owned and existing config/effect/admission owners remain authoritative.
    M0 includes affected product entry points; merged #4813 supplies evidence
    infrastructure, not connector or Portfolio qualification. No new authority.

- [Agent Judgment and Optional Independent Assessment v0](optional-semantic-assistance-jev-v0.md)
  ([中文版](optional-semantic-assistance-jev-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; no Jev integration or qualification.
  - **Current boundary:** Discusses eight Agent/assessment opportunities with a
    provisional expected-value investigation order led by same-priority Todo
    and Explore ranking; Jev is one comparator alongside existing models and workflow.
    M0 accepts discussion intake only; research, data/spend, qualification,
    product adoption and runtime authority remain pending and unapproved.

- [Frontier Science Research Program v0](frontier-science-research-program-v0.md)
  ([中文版](frontier-science-research-program-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only.
  - **Current boundary:** Ten cross-disciplinary research tracks, existing-owner
    routing, evidence limits and staged experiment gates. Prioritizes sequential
    evidence, decision-preserving continuation and stride shadow evaluation;
    no runtime treatment, resource commitment or scientific uplift is promoted.
- [Research Exploration Control Plane v0](research-exploration-control-plane-v0.md)
  ([中文版](research-exploration-control-plane-v0.zh-CN.md))
  - **Delivery on `main`:** Partially implemented.
  - **Current boundary:** Ordinary result capture/readback and the explicit-only
    M3 Goal/Todo/experiment write-time gate are implemented; the RFC's §5 retains
    their local and remote qualification limits. The §11.5 single-experiment
    result/adoption gate, model utility and inferred triggers remain unqualified.
    Reuse existing capture and composition owners when connecting those gaps.
- [Hierarchical Agent Stride Control v0](hierarchical-agent-stride-control-v0.md)
  ([中文版](hierarchical-agent-stride-control-v0.zh-CN.md))
  - **Delivery on `main`:** M1 observation and opt-in source-bound replan feedback
    and structured proposals are implemented.
  - **Current boundary:** Prior decisions and later recorded work reach the same
    review owner; source/proposal validity does not prove model adoption or gain.
    §11 targets one provider-result/adopted-work/next-review episode. Matched
    research continuation and adaptive promotion retain separate gates; see the
    [implementation comparison](../long-running-execution-exploration-and-correction.md).
- [Joint Target, Yardstick and Stride Decisions v0](target-yardstick-stride-decisions-v0.md)
  ([中文版](target-yardstick-stride-decisions-v0.zh-CN.md))
  - **Delivery on `main`:** M1 optional decision/followthrough path exists;
    budgeted planning is proposed, numerical fidelity and matched gain unqualified.
  - **Current boundary:** Reuse Stride/Yardstick owners for multi-step decisions
    under the remaining budget. The [EdgeBench pilot](long-horizon-harness-benchmark-research-program-v0.md#edgebench-budgeted-planning)
    precedes full-budget benefit and later calibrated/learned allocation; no new
    controller runtime is required. Scoped fidelity, actual adoption and complete
    outcome/cost qualification remain separate from source delivery.
- [Post-Outcome Memory Utility Attribution v0](post-outcome-memory-utility-attribution-v0.md)
  ([中文版](post-outcome-memory-utility-attribution-v0.zh-CN.md))
  - **Delivery on `main`:** Stage 1 implemented.
  - **Current boundary:**
    [#3280](https://github.com/huangruiteng/loopx/pull/3280) binds utility
    observations to verified outcomes without changing retrieval ranking.
    Reducer/read projection, provider readback, ranking influence, and pilot
    promotion remain open.
- [Obelisk Session Evidence Provider v0](obelisk-session-evidence-provider-v0.md)
  ([中文版](obelisk-session-evidence-provider-v0.zh-CN.md))
  - **Delivery on `main`:** Evaluation only.
  - **Current boundary:** The default-off, read-only evidence-provider boundary
    is documented. Obelisk is not installed, promoted, or authoritative for
    Replan settlement, memory, or action selection.

## Runtime, Capability, And Collaboration Integration

- [Capable Agent Manager and Semantic Work Handoff v0](capable-manager-semantic-handoff-v0.md)
  ([中文版](capable-manager-semantic-handoff-v0.zh-CN.md))
  - **Delivery on `main`:** Partial; private runtime profile, executor settings,
    team-plan confirmation and initial Todo materialization shipped.
  - **Current boundary:** Proposes ordinary host-tool autonomy, persistent scoped
    conversations, long-horizon semantic continuation and automatic result delivery.
    Includes an official Grok Bot study distinguishing availability from goal
    continuation; M0–M4 and A1–A20 define delivery and acceptance, with explicit
    alignment, shared-authority and TS migration dependencies.
    Cross-session restoration, execution takeover and automatic return are specified
    separately, reusing #4094 with optional Obelisk gap recall under its own scope.
    Full runtime-profile qualification and generic handoff migration remain open.
- [Steward Unified Entry — Extending the Steward Across Every Session and LoopX Goal v0](steward-unified-entry-v0.md)
  ([中文版](steward-unified-entry-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal (reuses shipped `#9320` `turn_context_cache.py`
    and `steward.background.<binding_id>` Goal monitor foundations).
  - **Current boundary:** Extends the shipped App/Workbench and Lark Steward
    across non-Goal Workbench threads and self-opened local sessions: an open-work
    ledger with CJK/ASCII 2/3-gram + FTS session lookup, fenced `session_handoff`
    with per-directory FIFO write serialization and caller-credential socket ACL,
    explicit Lark `root_id` Topic Lanes (`lobby` deterministic default) and
    effect-fenced preemption, anchor-reset `steward.background` supervision with
    a hard `question`-only auto-answer boundary, exact-quote triage and `concern`
    closure, and progressive promotion into LoopX Goals (`Vision/Replan` escalation,
    heartbeat, `quota/stride`). S1–S4 and A1–A10 define delivery and acceptance.
- [Manager Runtime Profile v0](manager-runtime-profile-v0.md)
  ([中文版](manager-runtime-profile-v0.zh-CN.md))
  - **Delivery on `main`:** Partial; the explicit persistent `restricted` /
    `trusted_owner` machine-level grant and its readback are the shipped slice
    recorded by the parent RFC.
  - **Current boundary:** Defines `manager_runtime_profile_v0` so that host
    sandbox, prompt, managed workspace instructions, persistent configuration
    and Session readback describe one effective mode. Qualification of the
    profile as the default manager mode stays with the parent RFC.
- [Explicit Todo Continuation — Stage A](cross-session-memory-substrate-v0.md)
  ([中文版](cross-session-memory-substrate-v0.zh-CN.md))
  - **Delivery on `main`:** #4094 shipped the explicit local CLI and rich/legacy
    continuation note with revision-guarded ownership adoption.
  - **Current boundary:** Registered agents, same host/Goal, lease-free promoted
    local authority. No generic memory store, automatic host launch, cross-host
    artifacts or automatic result return. Manager/handoff §5.13 integrates this
    adapter into M2/M3; the shipped CLI contract remains until replacement qualifies.

- [Single-Owner Local Daemon v0](single-owner-local-daemon-v0.md)
  - **Delivery on `main`:** Proposal only; existing Desktop ownership repair is shipped.
  - **Current boundary:** Service-profile identity, component readiness, supervised
    composition, and recoverable migration are proposed for #3930. A unified
    `loopxd` service has not shipped.
- [Preserve the Selected Runtime During Rollback v0](self-update-explicit-runtime-route-v0.md)
  ([中文版](self-update-explicit-runtime-route-v0.zh-CN.md))
  - **Delivery on `main`:** Bounded rollback route repair implemented in
    [#8470](https://github.com/loopx-project/loopx/pull/8470); installed
    acceptance remains separate.
  - **Current boundary:** Explicit registry/runtime routes stay bound across
    `update --rollback` planning and child checks, with bounded CLI diagnostics
    on failure. The read-only compatibility check can reject the target before
    the switch. For a managed archive launcher, a nonzero core doctor result
    restores the previous launcher. If only extension doctor returns nonzero,
    the target runtime stays active and failing providers remain unavailable.
- [Provider-Neutral Turn-Start Inbox Hook v0](provider-neutral-turn-start-inbox-hook-v0.md)
  - **Delivery on `main`:** Implemented, opt-in.
  - **Current boundary:** The provider-neutral turn-start read contract and
    Lark ACK/replay path shipped in
    [#3678](https://github.com/huangruiteng/loopx/pull/3678) and
    [#3733](https://github.com/huangruiteng/loopx/pull/3733); no provider is
    enabled implicitly.
- [Provider-Neutral Post-Writeback Capability Hooks v0](provider-neutral-post-writeback-capability-hooks-v0.md)
  ([中文版](provider-neutral-post-writeback-capability-hooks-v0.zh-CN.md))
  - **Delivery on `main`:** First end-to-end vertical implemented.
  - **Current boundary:** The periodic-report producer, durable intent
    lifecycle, terminal closeout dispatch, consumer, and approved Goal Channel
    delivery shipped through
    [#3691](https://github.com/huangruiteng/loopx/pull/3691),
    [#3748](https://github.com/huangruiteng/loopx/pull/3748),
    [#3749](https://github.com/huangruiteng/loopx/pull/3749), and
    [#3755](https://github.com/huangruiteng/loopx/pull/3755). General
    multi-capability promotion remains under review.
- [LoopX Desktop Execution Frontends v0](desktop-execution-frontends-v0.md)
  ([中文版](desktop-execution-frontends-v0.zh-CN.md))
  - **Delivery on `main`:** Supporting foundations implemented.
  - **Current boundary:** Attached and managed runtime, desktop, and connector
    pieces exist, but the unified execution-frontend/session-ownership contract
    and cross-transport convergence are not accepted as one shipped product
    boundary.
- [DSH / Pi: L1 Observation and Managed Runtime Selection](harness-selection-dsh-pi-v0.md)
  ([中文版](harness-selection-dsh-pi-v0.zh-CN.md))
  - **Delivery on `main`:** Partial; the combined reliability-diagnostics
    readback and the bounded managed Turn host default-host resolution shipped,
    the steward channel transport and intake sections record dated increments.
  - **Current boundary:** Keeps DSH as the first L1 event source and Pi as a
    managed-runtime candidate; no quantitative winner is claimed and the
    session-owning runtime role stays opt-in pending the C0/C1, overhead,
    retention and Mode B evidence rows.
- [External Evidence Research Capability v0](external-evidence-research-capability-v0.md)
  ([中文版](external-evidence-research-capability-v0.zh-CN.md))
  - **Delivery on `main`:** Bounded slice; see the RFC acceptance section for
    the audited state of the `external_evidence_research_v0` lifecycle.
  - **Current boundary:** Provider-neutral research planning, provenance
    admission, projection and retirement under one capability; a provider is
    selectable only when readback says `declared`, `installed`, `enabled` and
    `ready`. Product surfaces and TypeScript ownership are proposed, not promoted.
- [Agent Session Execution Modes v0](agent-session-execution-modes-v0.md)
  ([中文版](agent-session-execution-modes-v0.zh-CN.md))
  - **Delivery on `main`:** Partial; the attached-host binding, broker, and
    runtime fencing are implemented, while cross-host admission is proposed.
  - **Current boundary:** Normalizes the attached/managed session-ownership
    decision into one cross-host admission rule: an explicit persisted mode per
    binding, one executor per Agent binding, capability-gated delivery that
    fails closed, and no implicit mode change. Desktop product flows stay with
    the Desktop frontends RFC, local service lifecycle with the daemon RFC, and
    continuation with the manager RFC. Optional preview hosts, session
    rotation, and host promotion remain unapproved.
- [Session and Quota Fabric for Single-Workbench Convergence v0](session-and-quota-fabric-v0.md)
  ([中文版](session-and-quota-fabric-v0.zh-CN.md))
  - **Delivery on `main`:** Partial; the shipped M0 L0 contracts — typed codecs,
    fail-closed `ssh_host_catalog_v0` readiness projection, opaque `profile_id`
    privacy boundary, and Turn/lease-fenced handover guards in
    `loopx/control_plane/collaboration/session_quota_fabric.ts` — remain active
    and reusable on `main`.
  - **Current boundary:** The frontend convergence direction targeting
    `apps/presentation/dashboard` and rejecting `apps/workbench` is superseded
    by [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1
    Single-Workbench Convergence, which establishes the `apps/workbench`
    persistent TypeScript daemon and unified React Web frontend as the sole
    local interaction and control-plane host under Core write authority and the
    [`steward-unified-entry-v0`](steward-unified-entry-v0.md#56-progressive-promotion-to-long-horizon-loopx-goals)
    §5.6 single-owner promotion fence.
- [Goal Channel Collaboration v0](goal-channel-collaboration-v0.md)
  ([中文版](goal-channel-collaboration-v0.zh-CN.md))
  - **Delivery on `main`:** Lark vertical implemented.
  - **Current boundary:** Goal-bound Lark groups, Kanban, gate notifications,
    shared targets, and Bot runtime integration are shipped. The
    provider-neutral multi-surface model remains draft, and interactive
    transport is refined by the Desktop Frontends RFC.
- [Agent IM, LoopX, and OpenViking Collaboration v0](agent-im-openviking-collaboration-v0.md)
  - **Delivery on `main`:** Proposal only.
  - **Current boundary:** LoopX, IM, and OpenViking have adjacent
    implementations, but this three-owner collaboration contract has not
    shipped as an integrated path.
- [SQLite-Backed Multi-Agent Collaboration Inbox and Outbox v0](sqlite-collaboration-mailbox-v0.md)
  ([中文版](sqlite-collaboration-mailbox-v0.zh-CN.md))
  - **Delivery on `main`:** Core peer mailbox SQLite storage (`#9880`, default
    for new Core peer messages in `peer-mailbox-v1/messages.sqlite3` with
    rollback journaling and FULL synchronization) and atomic local peer return
    routes (`#9911`) merged, along with follow-up recovery and routing fixes
    (`#9991`, `#10426`, `#10432`, `#10466`).
  - **Current boundary:** Single-host Core peer requests and result returns
    default to SQLite with legacy File replay preserved; production-scale
    historical migration, optional WAL concurrency qualification, repeatable
    per-Goal admission throttling, and multi-runtime scaling remain
    deferred/open.
- [Provider-Neutral Worker Session Retrieval v0](worker-session-retrieval-v0.md)
  ([中文版](worker-session-retrieval-v0.zh-CN.md))
  - **Delivery on `main`:** Opt-in Workbench manual slice (`#10814`),
    decoupled `promptMode` (`off | gated | passive`) and `--todo-id` /
    `--event-kind` selectors (`#11513`), and CLI hardening (`f1d3985a4b`)
    implemented; `promptMode` defaults to `off`.
  - **Current boundary:** TypeScript `workbench-session-store` and preview-first
    `loopx-context session` (`locate` / `timeline` / `search` / `read-slice`)
    ship default-off across `workers`, `handover`, and same-Goal `peers` with
    zero new Python Core modules; promoting `promptMode` beyond `off` and
    adding out-of-process cross-host adapters remain gated on two-model-family
    Stage 1B paired qualification.

## Operator Experience And Observability

- [Personal Follow-through historical proposal](personal-follow-through-v0.md)
  ([中文版](personal-follow-through-v0.zh-CN.md))
  - **Current boundary:** Design ownership and acceptance belong to the
    [capable manager](capable-manager-semantic-handoff-v0.md). The
    [Lark personal profile](../../product/use-cases/office-operations/personal-follow-through.md)
    retains source interpretation and evaluation; the installed journey remains unqualified.

- [Per-Goal Usage, Token, and Cost Surfacing v0](goal-usage-token-cost-v0.md)
  - **Delivery on `main`:** Core slice implemented.
  - **Current boundary:** Codex usage capture, normalized aggregation, and
    dashboard surfacing shipped in
    [#3117](https://github.com/huangruiteng/loopx/pull/3117); broader
    runtime/provider coverage and cost semantics remain incomplete.
- [Intelligent Review and Dynamic Presentation Surfaces v0](intelligent-review-presentation-surfaces-v0.md)
  ([中文版](intelligent-review-presentation-surfaces-v0.zh-CN.md))
  - **Delivery on `main`:** Bounded action-review, attention-detail and local
    delivery-review verticals implemented.
  - **Current boundary:** Typed action plans serve Dashboard and the existing
    Lark operation cards. Direct Goal workspace navigation and Overview compose
    bounded graph/acceptance readback, source navigation and snapshot export. General cross-channel disclosure,
    living documents and governed amendment/settlement review remain open.
- [Goal Workspace Surface v0](goal-workspace-surface-v0.md)
  ([中文版](goal-workspace-surface-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; Overview, Tasks, Chat, Files, the W1
    map, usage, acceptance readback and lifecycle stop ship as separate regions.
  - **Current boundary:** Owns one Goal page's composition and the display
    semantics of its vitals: persistent masthead with scoped Stop, window- and
    coverage-labeled figures, work grouped by owner, all-work rail, shared
    selection and since-last-look delta. M1 requires first-screen preview
    approval. No new authority, Todo field, lifetime usage or Lark parity.
- [Open Stitch Loop × A2UI Goal Surfaces v0](open-stitch-loop-a2ui-goal-surfaces-v0.md)
  ([中文版](open-stitch-loop-a2ui-goal-surfaces-v0.zh-CN.md))
  - **Delivery on `main`:** Proposal only; no surface mode, Stitch Loop
    route or tool is shipped.
  - **Current boundary:** Adds an opt-in declarative A2UI Goal Surface inside
    the existing Workbench `GoalDetails` panel and a Goal-bound Stitch Loop
    (`suggest → solution → build → reflect`) owned by TypeScript in
    `apps/workbench`. A fifteen-component catalog fails closed to the classic
    tabs, layout binds by JSON Pointer to a daemon-owned DataModel, and opening
    a page calls no model. A pull request is the highest autonomous outcome.
    Core keeps Goal, Todo and Reward Memory authority. No default change.
- [Live Team Workspace v0](live-team-workspace-v0.md)
  ([中文版](live-team-workspace-v0.zh-CN.md))
  - **Delivery on `main`:** Partial: bounded team inspection and readable Goal Chat
    results/comparison are shipped; live team streaming remains unqualified.
  - **Current boundary:** A command surface plus spatial research studio, evidence
    handoff motion, conclusion revision and replay. L1 requires one real
    objection→revision→acceptance→adoption journey with evidence and intervention/stop
    feedback in packaged UI; L2 requires original-coordinator two-cycle acceptance;
    L3 qualifies semantic zoom and display scale. No new scheduler or authority.
    The proposed [long-horizon product reading journey](../../product/use-cases/auto-research/long-horizon-progress-design.md)
    ([中文版](../../product/use-cases/auto-research/long-horizon-progress-design.zh-CN.md))
    adds a one-selection evidence-reading target under this presentation owner;
    research calibration and packaged qualification remain open, without delaying L1/R2.
- [Human Attention Wishlist v0](human-attention-wishlist-v0.md)
  ([中文版](human-attention-wishlist-v0.zh-CN.md))
  - **Delivery on `main`:** Intentionally deferred.
  - **Current boundary:** The RFC remains a discussion contract. Runtime work is
    held until repeated real usage demonstrates a second need without weakening
    non-blocking authority boundaries.

## Benchmark And Reliability Engineering

- [Benchmark Study Upload and Dashboard Projection v0](benchmark-study-upload-dashboard-v0.md)
  - **Delivery on `main`:** Proposal only.
  - **Current boundary:** Experiment-board rows and benchmark-native scores
    remain authoritative; the study manifest, upload/readback envelope, and
    campaign-to-run dashboard projection are proposed but not implemented.
- [Offline Evaluation of Human Attention Feedback v0](human-attention-feedback-evaluation-v0.md)
  ([中文版](human-attention-feedback-evaluation-v0.zh-CN.md))
  - **Retired:** Unimplemented design proposal retired with zero code or issue
    references; reopen via a new proposal if human-attention evaluation resumes.
- [Bounded Session Retrieval Mechanism Study and Evaluation Plan v0](session-retrieval-benchmark-study-v0.md)
  ([中文版](session-retrieval-benchmark-study-v0.zh-CN.md))
  - **Delivery on `main`:** Partial: M0 shipped via Workbench `promptMode`
    decoupling (`#11513`) and M4 Tier-0 harness (`#11515`); long-history tasks
    routed to standalone [`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench)
    (`6a1a018d14`, `1ee79a88dd`).
  - **Current boundary:** M0 offline verification and `LoopX-SessionBench`
    co-authoring are live; Stage 1B two-model-family paired live qualification
    over Workbench Unix sockets remains open (with `repeated_dead_end_rate`
    locked as the primary efficiency endpoint and `<= 5%` zero-recall sentinel
    overhead as guardrail). External Obelisk CLI arms and `EdgeBench` remain
    optional / post-`v0` gates.
- [Long-Horizon Harness Benchmark and Research Program v0](long-horizon-harness-benchmark-research-program-v0.md)
  ([中文版](long-horizon-harness-benchmark-research-program-v0.zh-CN.md))
  - **Delivery on `main`:** Active research and engineering program.
  - **Current boundary:** ALE, LHTB, and DeepSWE form the external-validity
    portfolio; benchmark infrastructure and evidence workflows are being built
    without treating the research program as a runtime protocol.
- [Long-Running Agent Reliability Diagnostics and Governed Delivery v0](long-running-agent-reliability-diagnostics-governed-delivery-v0.md)
  ([中文版](long-running-agent-reliability-diagnostics-governed-delivery-v0.zh-CN.md))
  - **Delivery on `main`:** Default-off L1 diagnostic prototype and first DSH
    event-source adapter implemented.
  - **Current boundary:** The capability-owned README records the prototype;
    C0 adapter fidelity, C1 non-interference and measured overhead remain
    required before P0 exit. Broader governed delivery and commercial adoption
    remain proposals.

RFCs must not contain internal conversations, private links, local filesystem
paths, credentials, raw transcripts, or non-public organizational context.

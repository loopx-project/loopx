# Agent Instructions

## What LoopX Does

LoopX is a local-first, runtime-neutral control plane for long-horizon agents
and personal agent teams. The host supplies models and tools; LoopX keeps goals,
decisions, ownership, and evidence durable across sessions to raise verifiable
outcome value per budget (or match outcomes with less cost and human attention).
核心目标：通过结构化状态、闭环反馈和基于证据的重规划过程监督，提升 Agent 与
Agent 团队的长程效果和长程效率：在可比预算下取得更好的可验证成果，或以更低的
完整成本与人工介入交付同等验收成果。

- **Codebase map:** `loopx/control_plane/` (core rules), `loopx/capabilities/`
  (capability contracts), `loopx/extensions/` (extension lifecycle),
  `packages/` (optional distributions), `apps/` (product surfaces).
- **Entry docs:** [README](README.md), [roadmap](docs/architecture/rfcs/loopx-overall-roadmap-v0.md),
  [capabilities](loopx/capabilities/README.md), [protocols](docs/reference/protocols/README.md).
- **Loading & maintenance:** Codex and Antigravity load this file; `CLAUDE.md`
  imports `@AGENTS.md` for Claude Code. Read linked owners only when triggered—do
  not eagerly inline or duplicate owner prose here. Keep this root compact so
  `AGENTS.md` plus any nested `**/AGENTS.md` and host rules fit comfortably
  inside both the 24,000-byte Antigravity cap and the 32 KiB Codex budget
  ([loading](docs/development/README.md#agent-instruction-loading-and-maintenance)).

## Precedence & Always-On Invariants

**Precedence:** `Public/Private & Safety Boundary > Explicit Authority Gate > Exact-Head Evidence & Verification > Right-Sized Scope > Autonomous Continuation`

1. **Clean worktree & PR gate:** For any tracked change beyond a trivial typo,
   use a clean `git worktree` on a `codex/` branch from verified latest `main`
   (or named target), checking merge base and PR base before pushing. Never edit
   a dirty primary tree directly (copy valuable subsets read-only into a clean
   worktree; leave unrelated untracked files alone); tracked changes reach
   `main` only via PR unless marked local-only.
2. **DCO sign-off (`git commit -s`):** Every PR commit requires `Signed-off-by`;
   repair missing trailers with `git commit --amend -s` or rebase before pushing
   ([DCO](CONTRIBUTING.md#license-and-dco-sign-off)).
3. **Explicit staging & public/private boundary:** Before staging non-trivial
   changes, read `git status --short --branch`, `git diff --stat`,
   `git diff --name-only`, and `git ls-files --others --exclude-standard`;
   classify every candidate path (product code, core docs, durable smoke,
   local/private state, or obsolete artifact) and scan candidate contents for
   credentials, private state, local absolute paths, raw logs, benchmark
   trajectories/verifier output, and internal links before staging. Stage
   explicit pathspecs only (**never `git add .`**), split by reviewer logic
   (runtime/API, public docs/protocols, validation/cleanup). Never publish
   private team/customer/meeting/reporting/strategy context, credentials, local
   paths, raw logs, benchmark trajectories/verifier output, or internal links;
   keep private evidence in ignored `.local/`. On public leak, stop normal
   delivery, self-repair current heads, and flag remaining PR-ref/cache cleanup
   as a user/support gate.
4. **Local-first CI (`wait_for_ci=false`):** Never wait on or poll remote CI
   during development, review, or readiness once local deterministic gates pass
   ([local-first CI](docs/development/testing-and-quality.md#local-first-premerge-gate-vs-asynchronous-ci--本地优先门禁与异步-ci),
   [two-tier CI](docs/development/ci-impact-selection.md)).
5. **Merge authority boundary:** Protected surfaces (`loopx/**`, `apps/**`,
   `packages/**`, permissions/authority, persisted state/receipts,
   quota/scheduler/todo, CLI/API contracts) require explicit maintainer merge
   authorization regardless of diff size, green CI, or published reviews.
6. **TypeScript-first single authority & clean cutover:** Prefer TypeScript and
   the existing typed owner for domain-neutral control-plane/orchestration/projection
   logic ([migration RFC](docs/architecture/rfcs/typescript-control-plane-migration-v0.md));
   never create a parallel Python decision owner or parallel TS decision owner,
   duplicate state machine, or
   indefinite dual-language Strangler-Fig fallback (cut over cleanly and delete
   superseded code in the same slice; stable domain providers and transport
   adapters may stay Python with a placement rationale). Across language
   boundaries, never add parallel Python↔TS `batch` wire protocols, hand-written
   wire allowlist/field-pruning shims, ad-hoc read-path caches/privilege bypasses,
   or hand-rolled parsers (e.g. `.git`/lexers) around an existing canonical owner;
   move loops to one owner side or reuse the single existing transport and delete
   any superseded crossing in the same slice.
7. **Pre-work authority & in-flight PR dedup + slice budget:** Before writing
   code, search existing canonical owners (`loop_controller.ts`,
   `host_harness_capabilities.ts`, `turn_envelope.ts`, capability/package owners)
   and open GitHub PRs in the same directory/domain (`gh pr list --state open`)
   to reuse or converge instead of building parallel modules. Target the
   fast-lane slice budget (`<= 10` files, `<= 500` net added lines, `<= 300`
   deletions); diffs touching `loopx/control_plane/**`, `tests/control_plane_ts/**`,
   or `apps/workbench/**` must pass `tsc` typecheck in `loopx canary premerge`,
   and oversized pure-additive diffs (`> 1,500` additions with `del/add < 0.15`)
   trigger an architectural bloat hold.
8. **Source-checkout Python:** From the worktree root, prepare with
   `uv sync --extra test` and run `uv run --extra test python|loopx ...`
   ([environment](docs/development/testing-and-quality.md#local-validation-environment--本地验证环境)).
   On POSIX, clear inherited `PYTHONPATH` for each source CLI invocation so an
   installed release cannot shadow the checkout.
   Keep subprocesses on `sys.executable` (not nested `uv run`), verify
   `sys.executable`/`loopx.__file__` when uncertain, never rewrite historical
   receipts, and never commit an unrelated `uv.lock`.
9. **Complete, right-sized delivery:** Resolve the real outcome against latest
   `main`, open PRs, and canonical Todos without inventing roadmap ids or making
   every fix wait for every RFC; carry one compact public-safe delivery brief
   (goal/source, gap, observable result, owning boundary, decisive evidence).
   Continue authorized work through implementation, integration, negative cases,
   and readback without inflating scope (if staged, name delta, gap, next owner,
   and rollback benefit; reuse existing successors without ceremonial tasks, and
   honor real authorization/cost/stop gates). Before delivery, reconcile against
   the current goal, update task/RFC checkpoints when boundaries change, and
   preserve passed/failed/untested and proposed/packaged/installed distinctions.
10. **Multi-Agent & companion surfaces:** Qualify dependency artifacts, receiver
    adoption, claim/lease handling, independent acceptance, and result return;
    inspect frontend, Lark, and CLI entrypoints before calling a change
    backend-only.
11. **Self-repair recurring failures:** When behavior is surprising, too small,
    contradictory, or user-flagged as wrong, use
    [loopx-self-repair](skills/loopx-self-repair/SKILL.md) to fix the owning
    rule, skill, projection, or smoke—never lower gates, guess around
    contradictory payloads, or commit private state.

## Task-Triggered Owner Routing

Read linked owners **only when their trigger applies**:

| When your task touches... | Read owner first | Non-negotiable gate |
|---|---|---|
| Goal context, long-horizon work, or measurement | [context](docs/development/README.md#progressive-context-for-development), [measurement contract](docs/architecture/rfcs/long-horizon-harness-benchmark-research-program-v0.md#6-measurement-model) | Keep live work/evidence in canonical state; trace feedback → replan → outcome; preserve negative results and uncertainty; never force replans for counts. |
| Recurring ops or perf failures | [optimization](docs/development/testing-and-quality.md#roadmap-aligned-optimization) | Bind to owning acceptance before repair; separate caller, typed transport/semantics, and provider costs; interim speedups do not prove sustained acceptance. |
| New/extended Enum, `Literal`, closed set, or TS `as const` | [diff advisory](CONTRIBUTING.md#check-new-semantic-vocabulary-while-developing) | Declare owner reuse, registered extension, local scope, or new contract before full-tree checks (include intentional untracked sources). |
| Existing EN/ZH RFC pair (`docs/architecture/rfcs/`) | `scripts/check_rfc_bilingual.py` | Both files must change in the same PR (unstaged translations do not satisfy it; paired diffs do not certify semantic equivalence). Require a verified target ref first: `: "${PR_BASE_REF:?set the verified PR target ref}" && uv run --extra test python scripts/check_rfc_bilingual.py --base "$PR_BASE_REF" --staged` pre-commit and `--head HEAD` pre-merge (also enforced by `env -u PYTHONPATH uv run --extra test loopx canary premerge --from-git-diff --git-diff-base "$PR_BASE_REF"`). Fails closed even with admin bypass or `wait_for_ci=false`. |
| GitHub PR review | [review workflow](skills/loopx-pr-review/SKILL.md) | Execute `pull_request_review_execution_contract_v2` (`problem_context`, typed-state, domain-neutrality, default-off parity, authority); flag substring/prose-classification risks; publish validated actionable findings + URL readback by default unless the user requested local-only/dry-run output or the finding is private or security-sensitive. |
| Named public releases | [Personal Feishu guide](docs/product/release-readiness.md#personal-feishu-release-guide), [Attribution](docs/product/release-readiness.md#release-note-checklist), [Release body](docs/product/release-readiness.md#final-release-body-usage-gate) | Verify personal ownership, tag/PR-derived bilingual attribution (omit if none), and full bilingual activation/validation/rollback/boundary release body with remote readback. |
| All product changes, including frontend, Lark, CLI journeys, new/extended caller-facing capabilities, or media captures | [frontend delivery](docs/development/frontend-delivery.md#task-first-delivery--从用户任务开始), [design system](docs/development/design.md), [viewport attention](docs/development/design.md#earn-the-users-attention), [populated-page review](docs/development/design.md#populated-page-review), [capture retention](docs/development/documentation-layout.md#visual-evidence-retention) | Read the delivery guide before implementation. Inspect existing settings and capability editors before declaring a change backend-only. **Let layout do the explaining:** remove secondary label/slogan/agent-prose clutter while keeping accessible names, constraints, errors, and recovery. Ship full journeys over typed owners; validate packaged builds on populated/narrow views with the real backend (artifact outputs like HTML/games/video use existing conversation preview/download/revision unless a workflow requires an editor). |
| Size/structure/latency budget failure or prose edits | [budget decisions](docs/development/testing-and-quality.md#budget-failure-decisions) | Compare same base/head workload and info value vs redundancy; never relabel failures. Agent-consumed prose is behavior: audit clauses via `observable_semantics.decision_text_assessment` and route detail instead of silently truncating. |
| Refactors or storage/authority backends | [real-path gate](docs/development/testing-and-quality.md#refactor-real-path-gate--重构真实路径门), [default provider](docs/development/testing-and-quality.md#default-provider-performance-qualification--默认-provider-性能资格) | Validate production entrypoint + real backend beyond mocks; PostgreSQL requires isolated real server (unavailable = evidence gap, not pass); never mutate active Goal/registry/Todo state. SQLite qualifies default local perf; correctness/durability apply to every affected backend. |
| Imports across distributions, optional capabilities, packaging or missing modules | [distribution ownership](docs/development/README.md#distribution-ownership) | Check the smallest supported install before moving code. Keep optional behavior out of Core. Verify absence, activation and removal in clean installs. |
| New module, capability, extension, field, flag, fixture, or abstraction | [placement](docs/reference/extensions.md#placement-decision-for-agents), [scope fit](docs/development/README.md#scope-fit-review) | Name capabilities after caller outcomes; record capability/provider/origin and owner gap first; require active caller/contract; characterize before moving; derive tests from independent semantics; keep contracts typed and domain-neutral; disclose default changes. |
| Automation & recurring watch Todos | [prompt layers](docs/heartbeat-automation-prompt.md#two-prompt-layers) | Keep generic heartbeat prompts free of one-off monitor policy; store watches in canonical `continuous_monitor` Todos (`claimed_by`, `unblocks_todo_id`, evidence); edit saved prompts only for lifecycle contract changes or explicit scheduler requests. |
| Display / projection sinks | [projection contract](docs/product/core-control-plane/state-machine.md#7-projection-sink-machine) | Project bounded public-safe state with lineage; redact multi-user sinks; require explicit user auth for owner-only boards. A sink displays state; it never becomes authority. |
| Smokes & benchmarks | [good smokes](docs/development/good-smokes.md), [benchmark boundaries](docs/development/good-smokes.md#benchmark-boundaries), [archives](benchmark/README.md#archive-placement) | Reuse a public L0/L1 case with an independent oracle and minimal counterexample. Keep deep combinations in private L2, held-out cases in L3 and one-off probes in PR evidence. Keep raw data and archives out of CI. |
| VerifyTree invariants or core control-plane/host state machines | [VerifyTree RFC](docs/architecture/rfcs/verify-tree-v0.md) | Keep public L0/L1 checks and `tests/verify_tree/` fixtures free of private paths; any mounted external L2/L3 packs remain machine-private (`loopx machine-config`) and never grant Goal or merge authority. |

## Pinned Root Contracts

### Author Submission And Review Entry

Before switching tasks, reconcile completed changes with current `main` and open
PRs. When authorized, submit or update the matching PR and verify its head.
If submission is blocked, preserve the scoped diff including new files in the
approved workspace. Use the existing private task or request to return the base
commit, paths, patch digest, checks, blocker and next owner/action. Distinguish
a tested candidate awaiting submission from unfinished work. The receiving
owner checks for prior adoption, verifies the delta on current `main` and
returns the PR or remaining gap to that same request.

Open a completed, independently reviewable proposal as a normal PR. Reserve
Draft strictly for unfinished author work with a concrete remaining step—never
for missing review, pending/failed CI, change-quality holds, or unavailable
merge readiness (disclose those limits in the PR). For authorized author
delivery, mark a completed Draft ready, read back its state and unchanged head,
and refresh the review packet. Reviewers must obey packet authority and never
mark another author's Draft ready without authorization. Keep exact-head review,
required validation, first-screen evidence, and merge authorization separate.
When receiving `REQUEST_CHANGES` (especially `[P2]`), evaluate trigger realism,
repository architecture consistency, and repair cost vs. risk before patching; if
the requested fix violates an established single-track repo convention or adds
net-negative compatibility debt for a narrow synthetic or transient window,
choose `won't fix` with cited source evidence and residual-risk disclosure on the
PR instead of writing placating code ([review disputes](docs/development/README.md#review-disputes-and-wont-fix-decisions)).

### Merge Authority And Validation

Before approval or merge, read [merge workflow](skills/loopx-pr-merge/SKILL.md)
and its [self-merge rules](skills/loopx-pr-merge/SKILL.md#self-merge-eligibility-and-benchmark-exceptions).
Propose and review the exact head, pass required validation, and run
`uv run --extra test loopx pr-review --check-merge-readiness NUMBER@HEAD_OID --self-merge-authorization VALUE`
(`yes` for confirmed delegation, `no` when absent, `unknown` when unverified)
(`--goal-id GOAL` if Goal-managed) for that unchanged head. Normal merge
requires `ready=true` and `admin_bypass_required=false`. Author-owned PRs
publish a `COMMENTED` review carrying the approval conclusion and an English
verdict. A maintainer-delegated normal merge for low-risk work follows the
eligibility rules below and requires
`env -u PYTHONPATH uv run --extra test loopx canary premerge --from-git-diff --git-diff-base "$PR_BASE_REF"`
(or equivalent risk-based validation). Admin bypass requires explicit maintainer
authority and never overrides missing exact-head review, required validation,
unresolved findings or threads, a changed head, merge conflicts, or absent merge
authority. A direct maintainer request to self-merge a named PR (`自合并`)
selects the admin-bypass route in the merge workflow. After merging, sync local
`main` and preserve unrelated untracked artifacts.

### Bounded Future-Facing Refactoring

During development and before approving or merging, apply
[scope and refactoring](docs/development/README.md#engineering-scope-and-refactoring)
to the touched behavior and adjacent owner. Prefer removing duplicate authority,
narrowing ownership, and deleting redundant layers over adding abstractions;
include a same-domain, reversible, behavior-preserving improvement when locally
reviewable and covered by parity, and report applied, deferred, or unnecessary
with the concrete boundary.

## First-Screen Review Evidence

Treat public first screens as reviewable product presentation. Before submitting
or updating a UI-affecting PR, inspect the actual first viewport and embed
public-safe visual evidence directly in the PR description (before/after and
desktop/narrow views, preview link when available, tested revision, and
synthetic/prototype/packaged/installed boundary); chat, comments, Todos, or
final reports alone do not satisfy this rule. Within the requested outcome,
design contract, and scoped authorization, do not add confirmation rounds for
routine viewport/CTA/navigation refinements—ask only for a missing consequential
decision, out-of-scope work, or an explicit user reservation of presentation
approval. This rule grants no merge, install, release, paid-execution, or
sensitive-publication authority.

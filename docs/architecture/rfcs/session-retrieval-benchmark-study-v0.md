# RFC: Bounded Session Retrieval Mechanism Study and Evaluation Plan v0

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX Research and Benchmark Toolkit maintainers (proposed)
- **Created:** 2026-12-11
- **Last normative revision:** 2026-12-13
- **Implementation baseline:** `45e4a59f9a`
- **Related contracts:** [Long-horizon research program](long-horizon-harness-benchmark-research-program-v0.md#6-measurement-model) · [Obelisk session evidence provider](obelisk-session-evidence-provider-v0.md) · [Explicit Todo continuation: Stage A](cross-session-memory-substrate-v0.md) · [Post-outcome memory utility](post-outcome-memory-utility-attribution-v0.md) · [Controller–executor unified contract](controller-executor-unified-contract-v0.md#worker-session-discovery)
- **Language mirror:** [中文版](session-retrieval-benchmark-study-v0.zh-CN.md) is the semantic mirror.

## Document map and maintenance

Sections 1–10 define the proposed study contract and acceptance criteria. §4
describes the baseline assets on `main`, §11 sets the staged delivery gates,
and §12 records open decisions for review. This is a docs-only mechanism-study
proposal (`Delivery maturity: Proposal`): merging accepts the evaluation
contract without shipping runtime code, enabling any default-off provider, or
claiming capability uplift.

## 1. Decision summary

1. **Establish a dedicated Lane-2 mechanism study for bounded session retrieval.**
   Before promoting any session-history retrieval surface beyond opt-in manual
   diagnostics, evaluate whether bounded, structured session retrieval reduces
   repeated dead-end exploration or context-reconstruction cost at non-inferior
   task pass rates and bounded complete cost.
2. **Preserve the architectural split between built-in and external providers.**
   LoopX's built-in SQLite baseline indexes only LoopX-managed session events
   (teammate threads, live sessions, and open hot-tail turns). Cross-host native
   log indexers such as [Obelisk](https://github.com/tommy0103/obelisk) remain
   optional, out-of-process CLI providers behind a typed SPI (`packages/loopx-obelisk`),
   never vendored or read via shared SQLite files.
3. **Separate payload bounding from data source and trigger policy.** Compare
   five matched arms—control-state only (`A0`), LoopX bounded SQLite (`A1`),
   raw external Obelisk skill (`A2a`), Obelisk truncated and collapsed through
   LoopX policy caps (`A2b`), and a full-history / raw-artifact reset cost
   ceiling (`A3`)—paired with passive tool availability (`T_passive`) versus
   typed situation-gated hints (`T_gated`).
4. **Gate progression from `microbench` to `EdgeBench` with anti-cherry-picking
   sentinels.** Run Stage 1 on the local dual-model `benchmark/microbench`
   substrate (`Codex GPT` + `DeepSeek V4.1 Flash`) alongside `M1–M3` regression
   sentinels. Advance to Stage 2 on `EdgeBench` (Linux `x86_64` Docker + SForge
   checkpoint forks and full-budget runs from `benchmark/golden-cases`) only
   when the `M4a` handoff comparison and the controls in §9 pass.

## 2. Problem and motivation

Long-horizon single-agent loops and multi-agent controller–worker teams lose
execution evidence across boundaries:

- A worker hits two dead-end hypotheses before failing or pausing, leaving only
  a one-line mailbox status or a brief handoff note; the lead or successor
  worker repeats the same failed commands.
- After context compaction or `EpochReset`, a long-running optimizer forgets
  parameter or kernel variants that already degraded score hours earlier.

External evaluations of [Obelisk](https://github.com/tommy0103/obelisk)
([obelisk#39](https://github.com/tommy0103/obelisk/issues/39) and
[obelisk#46](https://github.com/tommy0103/obelisk/issues/46)) reveal sharp
empirical constraints that rule out naive transcript search:

1. **Unbounded full-message hits flood coding context:** In `obelisk#39`,
   returning whole indexed messages injected `25–51k` characters per query and
   scored no better than no-memory on real SWE retry tasks, whereas ~400-token
   chunks or distilled observations preserved accuracy.
2. **Provenance and task lineage dominate archive size:** In `obelisk#46`,
   searching other agents' cross-task archives yielded `0.0 pp` uplift (`34/68`
   vs `34/68`, exact McNemar `p = 1.00`), own-failure retry was directionally
   positive but underpowered (`5/34` vs `3/34`, `p = 0.625`), and accumulating
   same-agent longitudinal history in one repository cut provider calls by
   `2.81x` and processed tokens by `12.81x` (on `n = 1` trajectory per arm).
3. **Model uptake is a binding constraint:** Under an identical ~300-token skill
   prompt, query uptake ranged from `100%` on one model to `31%` on another,
   collapsing to the no-memory floor whenever uninvoked.

Four empirical gaps remain open for LoopX:

- **H1 (Same-goal multi-agent inspection and handoff):** Inspecting a teammate's
  in-flight or failed session shares exact task lineage (unlike foreign
  cross-task archives) but crosses sessions; no paired data exists.
- **H2 (Bounded structured slices vs. raw full-message hits):** Whether strict
  output caps (~`420` chars/hit, ~`3.4k` chars/search), Tier-3 raw-dump
  exclusion, and retry-storm collapse eliminate the `25–51k`-char retry
  degradation on identical failure trajectories.
- **H3 (Typed situation gating vs. passive skill prompts):** Whether hinting
  retrieval only on typed situations (`replan_repetition`, `handoff_gap`, or
  teammate error return) raises low-uptake models without imposing idle protocol
  tax on routine tasks.
- **H4 (Replicated longitudinal and long-horizon optimization efficiency):**
  Whether longitudinal token savings replicate across seeds/models and transfer
  to `EdgeBench` multi-hour iterative optimization across `EpochReset`.

## 3. Scope and non-goals

### In scope

- A preregistered paired-arm benchmark protocol, dataset manifest rules, metric
  definitions, and progression/stop gates for session-history retrieval.
- Stage 1 evaluation on dual-model `benchmark/microbench` (Tier-0 deterministic
  invariants and Tier-1 live paired micro-tasks) plus optional external
  longitudinal alignment with the Obelisk evaluation harness.
- Stage 2 promotion evaluation on `EdgeBench` golden cases using checkpoint
  forks and full-budget runs on isolated Linux `x86_64` SForge hosts.

### Non-goals

- Shipping or enabling any runtime retrieval provider by default, altering Goal
  or Todo authority, or allowing advisory retrieval receipts to satisfy
  independent Turn validation.
- Absorbing Obelisk capabilities into LoopX Core, parsing third-party native
  JSONL session logs inside LoopX's built-in provider, reading `~/.obelisk`
  SQLite databases directly, or vendoring AGPL-3.0 code.
- Treating internal retrieval counts, snippet similarity, or single-trajectory
  anecdotes as C2 capability proof.

## 4. Baseline assets and comparable evaluations

LoopX already owns the measurement and execution primitives required to run this
study without inventing a parallel scoring stack:

- **Measurement and funnel authority:** The [Long-Horizon Harness Benchmark and
  Research Program](long-horizon-harness-benchmark-research-program-v0.md)
  defines matched comparison identity (§5.1), `Raw-Artifact Reset Baseline`
  (§5.2), the four-tier funnel (§5.5), complete-cost accounting including cache
  effects (§6.2), and six-dimension episode assessment (§6.3).
- **Dual-model microbenchmark (`benchmark/microbench`):** Runs `Codex GPT` and
  `DeepSeek V4.1 Flash` across Tier-0 (`<15s` offline differential) and Tier-1
  (`1–3m` live runs) for `M1` pointer readback, `M2` semantic-unit fold, and
  `M3` claim/settle invariants, recording `peak_context_tokens` and public-safe
  receipts ([microbench README](../../../benchmark/microbench/README.md)).
- **Anti-cherry-picking portfolio (`benchmark/golden-cases`):** Pairs
  `uplift_discriminator` and `capability_probe` tasks with explicit
  `regression_sentinel` tasks across `edgebench`, `dsh-loopx-plugin`, `lhtb`,
  `frontiercs2`, `swe-marathon`, `deepswe`, `widesearch`, and `microbench`
  ([golden-cases README](../../../benchmark/golden-cases/README.md)).
- **Long-horizon optimization arena (`benchmark/edgebench`):** Provides pinned
  upstream provider commits, cooldown judges, quiesced checkpoint resume, and
  `stopped_recovery.py` on Linux SForge hosts ([edgebench README](../../../benchmark/edgebench/README.md)).
- **Session retrieval surfaces:** `packages/loopx-obelisk` provides an offline
  contract smoke for out-of-process Obelisk CLI recall (`agent-turn-recall`
  owner), while the proposed `worker-session-retrieval` contract (RFC PR
  `#10802`, Workbench prototype PR `#10814`) defines bounded `locate`,
  `timeline`, `search`, and `read_slice` operations over LoopX-managed threads.
  Neither surface has paired live benchmark data on `main`.

## 5. Experimental design: arms and trigger modes

Match every field of the [parent program’s minimum comparison identity
(§5.1)](long-horizon-harness-benchmark-research-program-v0.md#51-unit-of-comparison)
and additionally fix `reasoning_effort`. Only the preregistered retrieval arm
and trigger policy may vary. At manifest freeze, vary each fixed field in
isolation and verify that every mismatch rejects the pair. Record missing
or unknown values explicitly and reject the pair even when both are unknown.

### 5.1 Matched treatment arms

| Arm | Description | Payload & scope policy | Applicable stages |
| --- | --- | --- | --- |
| `A0` · `control_state_only` | Baseline LoopX control state (Todo state, compact mailbox line, or Stage-A handoff summary); zero session-transcript retrieval | No transcript access | Stage 1, Stage 2, External |
| `A1` · `loopx_bounded_sqlite` | Built-in LoopX SQLite retrieval over LoopX-managed events (`locate` / `timeline` / `search` / `read_slice`) | Preview-first; `<= 420` chars/hit, `<= 3.4k` chars/search, `<= 8k` `read_slice`; Tier-3 dumps excluded; retry storms collapsed | Stage 1, Stage 2 |
| `A2a` · `obelisk_raw_cli` | Out-of-process `@obelisk-apps/cli` with its official skill prompt and default full-message search granularity | External benchmark reference (same-agent / same-repo scope only) | Stage 1 (`M4b`), External |
| `A2b` · `obelisk_via_loopx_spi` | Out-of-process `@obelisk-apps/cli` routed through LoopX's policy layer enforcing `A1`'s caps, redaction, and retry collapse | Isolates SPI bounding value on identical Obelisk index hits | Stage 1 (`M4b`), Stage 2, External |
| `A3` · `full_history_ceiling` | Full prior transcript injection or §5.2 `Raw-Artifact Reset Baseline` | Cost and context-occupancy ceiling anchor, not a product candidate | Stage 1, Stage 2 |

### 5.2 Trigger admission ablation (`2 × 1` on `A1` and `A2b`)

- **`T_passive` (always-visible skill hint):** Retrieval syntax is listed in
  standing instructions; the model decides freely when to query.
- **`T_gated` (typed situation hint):** Standing instructions omit retrieval
  prompts during normal execution; LoopX injects a one-line retrieval hint only
  when a typed situation fires (`replan_repetition` after `>= 2` materially
  equivalent failures, `resume_or_handoff_gap`, or teammate error handover).

## 6. Staged funnel and benchmark panels

```text
Stage 1A: microbench Tier-0 (<15s, zero model cost)
  -> deterministic schema, scope-rejection, budget, UUID-order, and redaction checks
Stage 1B: microbench Tier-1 (dual-model live paired slices + M1-M3 sentinels)
  -> M4a teammate handoff diagnosis + M4b own-failure dead-end retry
Stage 2: EdgeBench promotion probe (Linux x86_64 Docker + SForge, gated on Stage 1B)
  -> quiesced mid-run checkpoint forks (1h-3h) -> full-budget golden-case verification
Optional external track: joint longitudinal repo sequences with Obelisk harness
```

### 6.1 Stage 1 (`benchmark/microbench` M4 slice — primary local gate)

Extend `benchmark/microbench` with a disjoint `M4` scenario family across
`Codex GPT` and `DeepSeek V4.1 Flash`:

1. **`M4a_teammate_handoff_diagnosis` (`12` paired tasks):** A frozen predecessor
   worker session (`Worker A`) explores a multi-module defect, rules out two
   plausible dead-end fixes with concrete tool errors, and stops on step 3 with
   only a compact status summary. A lead or successor (`Worker B`) takes over
   under a fixed turn/token budget. Compares `A0`, `A1` (`T_passive` vs
   `T_gated`), and `A3`.
2. **`M4b_replan_dead_end_retry` (`24` paired tasks):** Frozen natural first-run
   failure sessions containing both large noisy command dumps and true root-cause
   signals, retried from a clean working tree in a fresh session. Compares `A0`,
   `A1`, `A2a`, `A2b`, and `A3` to test H2 (`3.4k` bounded slices vs `25–51k`
   raw messages) and H3 (`uptake` across models).
3. **Mandatory sentinels:** Co-run `m1_m2_m3_behavior_efficiency_gate` and
   self-contained single-turn bugfixes requiring zero historical recall to measure
   idle protocol tax.

#### Decision points and additional controls

Start model trials only after the manual path passes offline checks for routing,
scope, mixed exits, event readback and page budgets. Freeze each decision **before**
the successor acts. Pin the repository, environment, Goal/Todo, handoff summary,
authorized history ceiling and remaining budget. Preserve the parent comparison
identity. Keep later outcomes and independent validation outside the solver view.

- Derive public synthetic cases from failure patterns in private long runs.
  Preserve interleaving, distractors, evidence age and handoff boundaries.
  Keep real replay local and private. Split tuning and blind cases by original
  task or PR family before derivation. Check that the same hypotheses remain
  plausible after synthesis and report replay and synthetic results separately.
- Add two diagnostic comparisons alongside §5.1. Compare against the existing
  native `session REF` reader only where authorization, available evidence and
  budgets match. Record unmatched cases separately. For the second comparison,
  supply a reviewed minimal excerpt available at the cutoff, charge its tokens
  and withhold the solution. This estimates the value of evidence access.
  Neither diagnostic substitutes for a promotion arm or authorizes broader reads.
- Include changed revisions, superseded instructions, misleading prior diagnoses
  and long histories with no relevant evidence. Count each eligible decision
  once if the successor repeats an already falsified hypothesis under unchanged
  conditions without new information. Exclude necessary reproduction and
  verification after a change. Report harmful adoption over all assigned
  decisions and separately over actual adoptions. Require a witnessed action
  based on stale or incorrect evidence and independent contradiction. Preserve
  uncertain attribution separately.
- Treat the 12 M4a pairs as a pilot. Before confirmatory runs freeze the
  contrasts below, non-inferiority margin, one primary efficiency endpoint
  shared by both models, sample size and stopping
  rule. Estimate uncertainty by independent task family, keeping paired runs
  together. Require the lower confidence bound of the pass-rate difference
  to exceed the negative margin. Inconclusive evidence cannot open §9's gate.

- M4a tests whether situation-gated hints benefit both models. For `Codex GPT`
  and `DeepSeek V4.1 Flash`, compare `A1/T_gated` with the paired `A0` for
  the same model. Both contrasts must pass separately. Stop if either is
  missing, fails or is inconclusive. Report each model's `A1/T_passive`
  contrast only to diagnose trigger effects. Do not pool results across
  models or triggers or select the best result for promotion.

### 6.2 Stage 2 (`EdgeBench` long-horizon promotion arena)

Long-horizon scalar and systems optimization on `EdgeBench` stresses cross-epoch
memory: after `EpochReset` or `stopped_recovery`, solvers frequently re-test
kernel schedules or hyperparameter changes that already failed cooldown checks.

- **Balanced golden-case selection (`benchmark/golden-cases/catalog.v0.json`):**
  Pair iterative-experimentation discriminators (`ffmpeg_swscale_reimplementation`,
  `rust_multicrate_reconstruction`, `integer_compression_codec`) with explicit
  overhead-sensitive regression sentinels (`vliw_kernel_optimization`,
  `portfolio_risk_calibration`).
- **Tier-2 checkpoint counterfactuals before 18h full runs:** Using
  `benchmark/edgebench`'s frozen source receipts and quiesced mid-run
  checkpoints ($s_0$, after `>= 10` prior optimization attempts), fork matched
  `1h–3h` continuations comparing `A0` (reset/fold summary only) against `A1` /
  `A2b` (bounded retrieval over prior attempt sessions) under identical cooldown
  judges. Proceed to full native-budget runs only if checkpoint forks show
  positive net conditional utility $\Delta J(B \mid s_0)$ and clean sentinels.

### 6.3 Optional external comparability track (Obelisk collaboration)

To allow direct cross-community comparison with `obelisk#46`, run an optional
shared longitudinal panel (`3` open-source repositories × `5–6` chronological
issues × `2` models) using the exact same paired scoring script across `A0`,
`A2a`, and `A2b`, sharing public-safe aggregate tables with the upstream author.

## 7. Privacy, license, and solver-isolation boundaries

1. **AGPL-3.0 and process isolation:** Obelisk is licensed under AGPL-3.0-only
   while LoopX is Apache-2.0. `A2a` and `A2b` execute strictly by invoking an
   operator-installed, unmodified `obelisk` binary as a child process over CLI
   JSON (`packages/loopx-obelisk`). No Obelisk code is vendored or translated,
   and LoopX never opens `~/.obelisk/obelisk.sqlite` directly. Offline CI and
   Tier-0 smokes must pass cleanly when `obelisk` is not installed.
2. **Solver-view integrity:** Pre-seeded prior session histories may contain
   only observations that were legitimately visible to the solver during the
   earlier attempt. Hidden tests, reference solutions, judge internals, and
   post-hoc diagnostics are excluded and checked by `benchmark_integrity_audit_v0`.
3. **Public/private artifact split:** Raw trajectories, local absolute paths,
   credentials, and raw verifier logs stay in ignored `.local/` storage. Only
   synthetic fixtures, redacted manifest digests, and public-safe aggregate
   metrics (`assert_public_safe_payload`) may be committed.

## 8. Rollback and containment

This RFC introduces zero runtime behavior changes. All study harnesses live
under `benchmark/` or private `.local/` manifests, and both `worker-session-retrieval`
and `packages/loopx-obelisk` remain default-off. If any experiment arm exhibits
scope leakage, unbounded context injection, or sentinel degradation, the study
runner aborts that arm and retains default-off containment without affecting
active Goals or Todos.

## 9. Measurement, statistics, and Go / No-Go criteria

In accordance with [Post-Outcome Memory Utility Attribution](post-outcome-memory-utility-attribution-v0.md),
retrieval exposure must never be conflated with utility. Every cell reports four
separate funnel stages alongside native outcomes and complete cost:

| Dimension | Required metrics | Attribution rule |
| --- | --- | --- |
| Primary native outcome | Official task pass rate or native `EdgeBench` scalar score | Benchmark-native verifier remains sole truth |
| Dead-end avoidance | `repeated_dead_end_rate` (share of eligible decisions with an unjustified retry under §6.1); `cost_to_grounded_successor` (turns, calls, tokens to first novel valid probe) | Measured from typed tool/action traces, not prose claims |
| Four-stage recall funnel | `eligible_situations` -> `uptake_rate` (queried) -> `adoption_rate` (trace witnesses behavioral use, not ignored/contradicted) -> `attributed_uplift` | Report both Intent-to-Treat (all eligible tasks) and treated subset |
| Complete cost & hygiene | `total_processed_tokens` (`cached_prefix_tokens`, `uncached_input_tokens`, `output_tokens`), `peak_context_tokens`, payload chars/call, `latency_ms`, `100%` cross-scope rejection | Cache-busting prompt churn counts as real cost (§6.2) |

**Statistical protocol:** Binary pass rates use paired **exact McNemar tests**
with **95% bootstrap confidence intervals** on paired differences (matching
`obelisk#46` for direct comparability). Continuous token, latency, and dead-end
metrics use paired **Wilcoxon signed-rank tests** and paired median-ratio
bootstrap CIs. Null, negative, timed-out, and zero-uptake runs remain in the
denominator.

### Progression and stop (No-Go) gates

| Decision gate | Required evidence | Stop / No-Go consequence |
| --- | --- | --- |
| Stage 1 -> Stage 2 (`EdgeBench`) | For each of the two `M4a` contrasts preregistered in §6.1, `A1/T_gated` vs. the same model’s `A0` must show a non-inferior pass rate and a statistically significant reduction in the primary efficiency endpoint selected in advance under §6.1 (`repeated_dead_end_rate` or complete tokens). The other endpoint is diagnostic only. `M1–M3` sentinels must show zero pass regression and `<= 5%` token/wall-clock overhead. Scope rejection must be `100%`. | If any required condition is unmet or inconclusive, **do not run `EdgeBench`** and keep `worker-session-retrieval` operator/manual-only. |
| External SPI investment (`A2b` vs `A1` / `A2a`) | `A2b` beats `A2a` on retry accuracy/tokens (confirming SPI bounding value) and beats `A1` on cross-session cold recall | If `A2b` shows no measurable net gain over `A1`, keep `packages/loopx-obelisk` as an optional manual extension without automated Replan admission |
| Product default consideration (C4) | Replicated Stage 2 `EdgeBench` uplift (`N >= 5` promotion cells) + clean `vliw_kernel_optimization` / `portfolio_risk_calibration` sentinels + separate maintainer RFC approval | Benchmark uplift never auto-enables a default-off capability |

`M4b` measures retry behavior and remains in the paired report. Stage 2
eligibility is determined by the `M4a` comparison and the two controls above.

| `M4a` handoff criterion | `M4b` retry comparison | Sentinel and scope controls | Stage 2 |
| --- | --- | --- | --- |
| Both models have non-inferior pass rates. With complete tokens primary, both use significantly fewer tokens under `T_gated` and significantly more under `T_passive` | Any | Pass | Go |
| Only `T_passive` passes for both models, or only one model passes under `T_gated` | Any | Pass | No-Go |
| Non-inferior pass rate, complete tokens primary, only `repeated_dead_end_rate` decreases significantly | Any | Pass | No-Go |
| Non-inferior pass rate, `repeated_dead_end_rate` primary, only complete tokens decrease significantly | Any | Pass | No-Go |
| Both gated contrasts pass | Any | Pass | Go |
| Fail or inconclusive | Pass | Pass | No-Go |
| Fail or inconclusive | Fail or inconclusive | Pass | No-Go |
| Any | Any | Fail or inconclusive | No-Go |

## 10. Operations and reproducibility

Each study run emits a versioned manifest and public-safe summary binding
dataset digest, git revision, provider CLI version (`obelisk --version` when
applicable), model revision, per-arm coverage, unknown/missing telemetry counts
(kept `null`, never coerced to `0`), and paired statistical tables compatible
with `experiment_board.py`.

## 11. Normative delivery plan

| Milestone | Entry condition | Exit evidence |
| --- | --- | --- |
| M0 · Study contract & fixtures | Maintainer review of this bilingual RFC | Deterministic Tier-0 synthetic fixtures for `M4a`/`M4b`, solver-view leakage check, and public-safety payload check passing offline in `<15s` |
| M1 · Dual-model `microbench` study | Frozen M0 manifest and isolated dual-model API credentials | Complete paired report across `A0`, `A1`, `A2a`, `A2b`, `A3` and `T_passive`/`T_gated` on `Codex GPT` + `DeepSeek V4.1 Flash`, including sentinel overhead and Go/No-Go decision |
| M2 · `EdgeBench` checkpoint & full-budget study | M1 passes progression gate; Linux `x86_64` SForge host qualified | Paired checkpoint-fork (`1h–3h`) and selected full-budget `EdgeBench` golden-case results recorded on `experiment-board` with full-cost accounting |

## 12. Open decisions

1. **Shared external panel with Obelisk upstream.** Recommend inviting the
   Obelisk author (`tommy0103`) during M0/M1 to align on a frozen 3-repository
   chronological issue list and evaluate whether upstream Obelisk wants a native
   `--max-chars` / structured-chunk flag alongside LoopX's SPI truncation (`A2b`).
2. **Minimum worthwhile effect size for Stage 2 entry.** Recommend requiring at
   least a `>= 20%` relative reduction in `repeated_dead_end_rate` or `>= 15%`
   reduction in `uncached_input_tokens` at non-inferior pass rate on Stage 1B
   before allocating Linux `EdgeBench` compute. These thresholds are proposals
   only. Any adopted threshold must apply to the preregistered primary endpoint
   and cannot override §9. Uncached input tokens cannot substitute for complete tokens.

---

## Appendix A. Execution ledger

Dated execution checkpoints after merge belong in
`docs/architecture/rfcs/ledger/session-retrieval-benchmark-study-v0/`. None yet
(`Delivery maturity: Proposal`).

## Appendix B. Rejected alternatives

- **Jump directly to 18-hour `EdgeBench` or `SWE-Marathon` full runs:** Rejected
  for M1 because multi-hour container runs cost hundreds of dollars per arm and
  confound retrieval uptake, truncation size, and solver variance before basic
  mechanism signal is verified on `microbench`.
- **Merge Obelisk's SQLite database with Workbench's SQLite store:** Rejected due
  to AGPL-3.0 license incompatibility, unstable internal third-party schema
  coupling, and differing data lifecycles (LoopX hot managed events vs. external
  cross-host JSONL archives).

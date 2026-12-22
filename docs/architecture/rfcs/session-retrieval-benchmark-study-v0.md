# RFC: Bounded Session Retrieval Mechanism Study and Evaluation Plan v0

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX Research and Benchmark Toolkit maintainers
- **Created:** 2026-12-11
- **Last normative revision:** 2026-12-17
- **Implementation baseline:** `300f8eef60`
- **Related contracts:** [Worker session retrieval](worker-session-retrieval-v0.md) · [Long-horizon research program](long-horizon-harness-benchmark-research-program-v0.md#6-measurement-model) · [Obelisk session evidence provider](obelisk-session-evidence-provider-v0.md) · [Explicit Todo continuation: Stage A](cross-session-memory-substrate-v0.md) · [Post-outcome memory utility](post-outcome-memory-utility-attribution-v0.md)
- **Language mirror:** [中文版](session-retrieval-benchmark-study-v0.zh-CN.md) is the semantic mirror.

## Document map and maintenance

Sections 1–10 define the narrowed `v0` study contract and acceptance criteria. §4 describes the baseline assets on `main` (`300f8eef60`), §11 sets the staged delivery gates, and §12 records open decisions. This is a docs-only mechanism-study contract (`Delivery maturity: Proposal`): it changes no runtime default, enables no default-off provider, and claims no capability uplift until paired runs complete.

## 1. Decision summary

1. **Scope the `v0` mechanism study to a self-contained, trajectory-grounded evaluation of shipped Workbench bounded retrieval (`#10814`).** Before promoting `worker-session-retrieval` beyond opt-in manual diagnostics, test on frozen decision points extracted from complex long-horizon trajectories whether bounded retrieval (`A1`) reduces repeated dead-end exploration or context-reconstruction cost at non-inferior pass rates and bounded complete cost relative to control-state only (`A0`) and full-history injection (`A3`).
2. **Decouple core `v0` evaluation from unbuilt external cross-host bridges.** On `main` (`300f8eef60`), `WorkbenchSessionRetrievalProvider` (`#10814`) is merged, whereas `packages/loopx-obelisk` serves `decision-context` single-task recall (`host-session:codex:<thread-id>`) rather than the four-step `worker-session-retrieval` SPI. `A0`, `A1`, `A3`, and a minimal-evidence Oracle diagnostic (`D_oracle`) form the mandatory `v0` core matrix; external `@obelisk-apps/cli` arms (`A2a` / `A2b`) and multi-hour Linux `EdgeBench` runs are optional/follow-up extensions rather than `v0` blockers.
3. **Separate discovery bottlenecks, utilization bottlenecks, trigger policy, and KV-cache economics.** Evaluate `A1` under typed situation-gated hints (`T_gated`) versus standing passive prompts (`T_passive`, after decoupling prompt injection from backend enablement in Workbench), use `D_oracle` to separate retrieval/uptake misses from model adoption failures, and stratify `A3` complete cost by same-executor prefix KV-cache reuse versus cross-executor zero-cache handoffs.
4. **Enforce strict pre-action decision freezing, harmful-adoption accounting, and zero-overhead sentinels.** Freeze every decision point before the successor acts, separate private `.local/` trajectory replay from redacted public synthetic fixtures, count stale/misleading-evidence adoption explicitly, and require routine zero-recall sentinels to incur zero prompt churn under `T_gated`.

## 2. Problem and motivation

Long-horizon loops, cross-harness subscription handoffs, and multi-agent Goal workflows lose execution evidence across session boundaries:

- A predecessor worker or prior host session falsifies plausible dead-end fixes or leaves an unverified completion claim before pausing or switching models/subscriptions; a successor seeing only a one-line summary either repeats the failed probes or trusts stale diagnostics.
- Conversely, pasting raw transcripts floods coding context: public evaluations of [Obelisk](https://github.com/tommy0103/obelisk) ([obelisk#39](https://github.com/tommy0103/obelisk/issues/39), [obelisk#46](https://github.com/tommy0103/obelisk/issues/46)) showed `25–51k`-char full-message hits scored no better than no-memory on SWE retries, foreign cross-task archives gave `0.0 pp` uplift (`34/68` vs `34/68`), and model query uptake varied from `100%` to `31%` under identical passive skill prompts.

Three focused empirical questions govern `worker-session-retrieval` `v0`:

- **H1 (Same-Goal handoff & cross-session audit):** Whether bounded `locate -> timeline -> search -> read-slice` access over exact Goal/handoff lineage reduces dead-end repetition and catches stale/incomplete prior work during worker handoffs, cross-harness continuations, and same-Goal peer checks.
- **H2 (Bounded structured slices vs. full-history / raw dumps):** Whether `<= 420` chars/hit and `<= 3.4k` chars/search caps (with Tier-3 dump exclusion and retry-storm collapse) preserve accuracy while beating `A3` uncached full-history cost—especially across cross-executor boundaries where prefix KV-caches cannot be shared.
- **H3 (Typed situation gating vs. standing passive prompts):** Whether `T_gated` raises effective uptake on eligible handoff/retry decisions without paying standing prompt tax on routine single-turn tasks.

## 3. Scope and non-goals

### In scope (`v0`)

- Paired decision-point replay protocol, trajectory-to-fixture extraction rules, four-stage recall/adoption funnel metrics, and Go/No-Go gates for `worker-session-retrieval`.
- Stage 1 offline deterministic checks (Tier-0, `<15s`) and live paired decision-point evaluation (`M4a` handoff/peer diagnosis + `M4b` noisy dead-end retry + zero-recall sentinels) across two distinct model families.
- Diagnostic separation of discovery vs. utilization (`D_oracle`) and cache-aware complete-cost accounting.

### Non-goals (`v0`)

- Changing any runtime default, altering Goal/Todo authority, or allowing retrieval receipts to replace independent verification.
- Requiring external AGPL `@obelisk-apps/cli` installation, building a cross-host Obelisk SPI bridge, or running 18-hour Linux `EdgeBench` cluster campaigns as prerequisites to complete `v0` Stage 1 evaluation.
- Vendoring Obelisk code, reading `~/.obelisk` SQLite files directly, or committing private local trajectories.

## 4. Baseline assets on `main` (`300f8eef60`)

- **Measurement and comparison authority:** [Long-Horizon Harness Benchmark and Research Program](long-horizon-harness-benchmark-research-program-v0.md) defines matched comparison identity (§5.1), `Raw-Artifact Reset Baseline` (§5.2), complete-cost accounting with cache effects (§6.2), and post-outcome utility attribution ([`post-outcome-memory-utility-attribution-v0.md`](post-outcome-memory-utility-attribution-v0.md)).
- **Shipped Workbench retrieval (`#10802`, `#10814`):** `apps/workbench/packages/daemon/src/worker-session-retrieval.ts` and `bin/loopx-context session` implement opt-in bounded retrieval (`workers`, `handover`, `peers`) over Workbench SQLite `events`. Note two pre-benchmark alignment requirements on `main`:
  1. `adapters/loopx/context.ts` currently injects standing usage lines whenever `workerSessionRetrieval` is enabled; `promptMode` (`off | gated | passive`) must be decoupled from backend `enabled` before running `T_gated` vs. `T_passive` trials.
  2. `benchmark/microbench/models.py` (`DoubaoExecToolClient` / `execute_loopx_cli`) executes Core `loopx` CLI verdicts (`M1–M3`), whereas `loopx-context session` communicates over Workbench daemon Unix sockets; `M4` live decision-point trials must therefore run against an isolated Workbench daemon fixture socket (while keeping `M1–M3` and routine zero-recall tasks as regression sentinels).
- **Adjacent recall surfaces:** [`turn-memory`](../../../loopx/capabilities/turn_memory/README.md) (`#10828`) and [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md) (`decision-context` single-task recall) exist as separate opt-in extensions; neither has paired live benchmark data on `main`.

## 5. Experimental design: arms, diagnostics, and triggers

Every paired cell must match all fields of the [parent program's minimum comparison identity (§5.1)](long-horizon-harness-benchmark-research-program-v0.md#51-unit-of-comparison) plus `reasoning_effort`. Only the preregistered arm and trigger mode may vary. Missing or unknown identity fields must be recorded explicitly and never paired.

### 5.1 Core `v0` arms and optional extensions

| Arm | Tier | Description | Payload & cost policy |
| --- | --- | --- | --- |
| `A0` · `control_state_only` | **Core (`v0`)** | Baseline Goal/Todo state and compact handoff/task summary; zero transcript retrieval | Zero session-body tokens |
| `A1` · `loopx_bounded_sqlite` | **Core (`v0`)** | Shipped Workbench `loopx-context session` (`locate` / `timeline` / `search` / `read-slice`) | Preview-first; `<= 420` chars/hit, `<= 3.4k` chars/search, `<= 8k` `read_slice`; Tier-3 dumps excluded; retry storms collapsed |
| `A3` · `full_history_ceiling` | **Core (`v0`)** | Full authorized prior transcript injection / §5.2 `Raw-Artifact Reset Baseline` | Context ceiling anchor; cost reported separately for same-executor cached prefix vs. cross-executor uncached input |
| `D_oracle` · `minimal_verified_evidence` | **Core diagnostic** | Injects only the human-verified minimal cutoff-visible evidence excerpt (tokens charged, fix withheld) | Upper-bounds evidence-utilization value to separate discovery failure (`A1` vs `D_oracle`) from utilization failure (`D_oracle` vs `A0`) |
| `A2a` / `A2b` · `obelisk_raw_cli` / `obelisk_via_loopx_spi` | **Optional extension** | Out-of-process `@obelisk-apps/cli` (raw full-message hits vs. LoopX SPI-capped slices) | Evaluated only when testing cross-host native JSONL history outside Workbench (`M4b` / external track); skipped in offline CI and core `v0` gate |

Where authorization, available evidence, and budgets match, an optional diagnostic row may also compare `A1` against existing `loopx-context history` raw turn paging (recording unmatched cases separately). Diagnostics never substitute for `A1` promotion gates.

### 5.2 Trigger admission ablation (`A1`)

- **`T_passive` (standing prompt hint):** Retrieval command syntax appears in standing session context on every turn.
- **`T_gated` (typed situation hint):** Routine turns carry zero retrieval prompt lines (preserving byte-identical prefix cache); a one-line retrieval hint is injected only when a typed situation fires (`handoff_or_peer_gap`, `replan_repetition` after `>= 2` equivalent failures, or worker error return / unverified completion check).

## 6. Validation funnel and trajectory-grounded task panels

```text
Stage 1A: Tier-0 Deterministic Gate (<15s, zero model cost)
  -> schema, scope/lifetime rejection, mixed exit codes, slice pagination, prompt-mode parity, solver-view leakage check
Stage 1B: Tier-1 Paired Decision-Point Replay (2 distinct model families + zero-recall sentinels)
  -> M4a Cross-session handoff & peer audit (12 pilot pairs -> frozen confirmatory set)
  -> M4b Noisy dead-end failure retry (12-24 pairs)
Deferred Stage 2 (Post-v0, required only for C4 default-on or long-horizon auto-recall):
  -> EdgeBench quiesced mid-run checkpoint forks (1h-3h) & golden-case full-budget verification
```

### 6.1 Trajectory-grounded decision points (`Stage 1B`)

Construct decision points from failure, handoff, and cross-session verification patterns observed in real complex long-horizon trajectories:

- **Private replay vs. public synthetic fixtures:** Keep raw local trajectories strictly in ignored `.local/` storage. Derive public-safe synthetic fixtures preserving tool interleaving, noisy distractors, stale/superseded instructions, misleading prior diagnoses, and long irrelevant histories. Split tuning and blind evaluation sets by original task/PR family *before* derivation, verify that dead-end hypotheses remain plausible after synthesis, and report `.local/` replay and synthetic fixture results separately.
- **Pre-action decision freeze:** Freeze each decision point *before* the successor acts—pinning repository revision, environment, Goal/Todo state, handoff summary, authorized history ceiling (`maxSeq`), and remaining turn/token budget, while excluding post-cutoff outcomes and verifier internals (`benchmark_integrity_audit_v0`).

Task slices (evaluated across two distinct model families—e.g., primary Codex/GPT host model plus a second family such as Gemini/AGY or Ark Flash—without pooling across models):

1. **`M4a_handoff_and_peer_diagnosis` (`12` pilot paired decision points):** A frozen predecessor or peer session (`Session A`) explores a multi-module defect or cross-harness handoff, falsifies plausible dead ends with concrete tool exit codes (or leaves a stale/incomplete claim), and hands over only a compact summary. Successor `Session B` acts under a fixed budget across `A0`, `A1/T_gated`, `A1/T_passive`, `D_oracle`, and `A3`.
2. **`M4b_noisy_dead_end_retry` (`12–24` paired decision points):** Frozen first-run failure sessions containing oversized Tier-3 command dumps alongside true root-cause clues, retried from a clean working tree (`A0`, `A1`, `D_oracle`, `A3`; plus optional `A2a`/`A2b` when cross-host Obelisk CLI is under test).
3. **Zero-recall sentinels:** Co-run routine single-turn bugfixes requiring zero historical recall (plus `M1–M3` control-plane checks where applicable) to verify zero prompt/token tax under `T_gated`.

Dead-end and harmful-adoption accounting rules:

- Count at most one repeated dead end per eligible decision point when the successor re-executes an already-falsified hypothesis under unchanged conditions without new information (excluding necessary reproduction or post-edit verification).
- Report **harmful adoption rate** (witnessed action following stale/incorrect prior evidence contradicted by independent checks) both over all assigned decisions (ITT) and over actual adoptions, keeping ambiguous cases separate.

### 6.2 Deferred Stage 2 (`EdgeBench`, Post-`v0`)

Multi-hour `EdgeBench` checkpoint forks (`1h–3h` from quiesced mid-run checkpoints $s_0$ on `benchmark/golden-cases` discriminators paired with `vliw_kernel_optimization` / `portfolio_risk_calibration` sentinels) are deferred out of `v0` completion and required only if a follow-up RFC proposes default-on runtime activation (C4) or automated cross-epoch optimization recall.

## 7. Privacy, license, and solver-isolation boundaries

1. **AGPL-3.0 isolation (optional `A2a`/`A2b` only):** Obelisk is AGPL-3.0-only; LoopX is Apache-2.0. Optional Obelisk arms invoke an operator-installed, unmodified `obelisk` CLI out-of-process and never read `~/.obelisk/obelisk.sqlite` or vendor Obelisk code. All offline CI and core `v0` (`A0`/`A1`/`D_oracle`/`A3`) checks run without `obelisk` installed.
2. **Solver-view & public-artifact hygiene:** Only pre-cutoff solver-visible observations enter frozen session stores; committed artifacts pass `assert_public_safe_payload`.

## 8. Rollback and containment

All evaluation harnesses remain confined to `benchmark/` and ignored `.local/` manifests; `worker-session-retrieval` remains default-off. Any scope-rejection failure (`< 100%`) or sentinel regression immediately halts progression and retains manual-only default-off containment.

## 9. Metrics, statistics, and Go / No-Go gates

Following [`post-outcome-memory-utility-attribution-v0.md`](post-outcome-memory-utility-attribution-v0.md), every cell reports:

| Dimension | Required metrics | Attribution rule |
| --- | --- | --- |
| Primary native outcome | Task test pass rate | Independent task verifier is sole truth |
| Dead-end & error hygiene | `repeated_dead_end_rate`, `cost_to_grounded_successor`, `harmful_adoption_rate` | Witnessed tool/action trace only, never self-reported prose |
| Discovery vs. utilization funnel | `eligible_situations` -> `uptake_rate` -> `adoption_rate` -> `attributed_uplift` (`A1` vs `D_oracle` vs `A0`) | Report both Intent-to-Treat (ITT) and queried subset |
| Cache-aware complete cost | `total_processed_tokens` (`cached_prefix_tokens`, `uncached_input_tokens`, `output_tokens`), `peak_context_tokens`, payload chars/call, `latency_ms`, `100%` cross-scope rejection | Stratify same-executor cached prefix vs. cross-executor uncached handoff cost |

**Statistical protocol:** Treat the initial `12` `M4a` pairs as a pilot to freeze non-inferiority margin, one shared primary efficiency endpoint (`repeated_dead_end_rate` or complete processed tokens), sample size, and stopping rule by independent task family before confirmatory runs. Binary pass rates use paired exact McNemar tests + 95% bootstrap CIs; continuous cost/dead-end metrics use paired Wilcoxon signed-rank tests + paired bootstrap CIs. Zero-uptake, negative, and timed-out runs stay in the denominator.

### Go / No-Go gates

| Gate | Required evidence | Consequence if unmet or inconclusive |
| --- | --- | --- |
| `v0` Stage 1 (`M2` gated-hint readiness) | Tier-0 offline checks 100% green; on both evaluated model families independently, `A1/T_gated` vs. paired `A0` achieves non-inferior pass rate (lower CI bound above negative margin) and significant improvement on the single preregistered primary efficiency endpoint; `100%` cross-scope rejection; zero pass regression and `<= 5%` token/wall-clock overhead on zero-recall sentinels (`A1/T_passive` reported diagnostically, never cherry-picked) | Keep `worker-session-retrieval` manual-only (`promptMode=off`); do not advance to automated gating or Stage 2 |
| Optional cross-host SPI (`A2b` vs `A1` / `A2a`) | `A2b` improves retry accuracy/cost over `A2a` and adds cross-host cold-recall coverage beyond `A1` | Do not build or promote automated cross-host Obelisk session wiring |
| Product default-on consideration (C4, Post-`v0`) | Stage 1 passed + deferred Stage 2 `EdgeBench` uplift (`N >= 5` cells) with clean sentinels + separate maintainer RFC approval | Capability remains default-off |

## 10. Reproducibility contract

Every study run emits a versioned manifest and public-safe summary recording dataset digest, git commit, Workbench/provider version, exact model IDs and `reasoning_effort`, prompt mode (`off | gated | passive`), cache-hit token breakdown, explicit `null` for missing telemetry (never coerced to `0`), and `experiment_board.py`-compatible paired tables.

## 11. Normative delivery plan (narrowed `v0`)

| Milestone | Entry condition | Exit evidence |
| --- | --- | --- |
| M0 · Pre-benchmark hygiene & Tier-0 harness | Decouple Workbench `promptMode` (`off \| gated \| passive`) from backend `enabled`; freeze trajectory-to-fixture schema | Tier-0 offline checks (routing, scope rejection, mixed exits, slice pagination, solver-view leakage, public-safety scan) pass in `<15s` |
| M1 · Stage 1 paired decision-point study | Frozen M0 manifest + isolated Workbench daemon replay runner across two model families | Paired report across core arms (`A0`, `A1` `T_gated`/`T_passive`, `D_oracle`, `A3`) + zero-recall sentinels and explicit Go/No-Go verdict |
| Post-`v0` (Deferred) | M1 passes Go gate and follow-up RFC requests C4 default-on or cross-host expansion | Optional `A2a`/`A2b` cross-host panel and/or Stage 2 `EdgeBench` checkpoint-fork & golden-case full-budget report |

## 12. Open decisions (narrowed)

1. **Shared trajectory extraction format across contributors:** Align the `.local/` trajectory-to-decision-point extractor schema with any forthcoming repo-wide session-retrieval benchmark RFC so multi-agent handoff, cross-harness continuation, and peer-audit traces share one frozen decision-point format.
2. **Minimum worthwhile effect size for confirmatory `M1` sign-off:** Proposed practical floor (in addition to §9 statistical significance on the preregistered primary endpoint) remains `>= 20%` relative reduction in `repeated_dead_end_rate` or `>= 15%` reduction in complete processed tokens at non-inferior pass rate.

---

## Appendix A. Decision and execution log

- **2026-12-16 (`#10853`):** Accepted initial bounded session retrieval study contract.
- **2026-12-17 (Current revision):** Synced baseline to `main@300f8eef60` (recognizing merged `#10814` Workbench retrieval and `#10828` `turn-memory`); narrowed mandatory `v0` matrix to self-contained `A0` / `A1` / `D_oracle` / `A3` over trajectory-derived frozen decision points; noted Workbench prompt-decoupling and daemon-socket runner requirements; demoted external Obelisk CLI arms (`A2a`/`A2b`) and Linux `EdgeBench` campaigns to optional/post-`v0` gates.

## Appendix B. Rejected alternatives

- **Block `v0` evaluation of `#10814` on unbuilt cross-host Obelisk SPI adapters or 18-hour `EdgeBench` container runs:** Rejected so `#10814` can be falsified or validated immediately on controlled, trajectory-grounded decision points at low cost.
- **Run Workbench `loopx-context session` trials through `microbench`'s Core-CLI-only `execute_loopx_cli` shim without daemon sockets:** Rejected because `#10814` authenticates via Workbench Unix sockets and requires realistic multi-step tool/read-slice interaction.
- **Share or directly read external `~/.obelisk` SQLite files:** Rejected due to AGPL-3.0 isolation and schema lifecycle coupling.

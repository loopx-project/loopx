# RFC: Bounded Session Retrieval Mechanism Study and Evaluation Plan v0

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial (M0 Tier-0 harness and prompt-mode decoupling shipped in `#11513` / `#11515`; standalone `LoopX-SessionBench` published; Stage 1B two-model-family Go gate open)
- **Authors / owners:** LoopX Research and Benchmark Toolkit maintainers
- **Created:** 2026-12-11
- **Last normative revision:** 2026-12-24
- **Implementation baseline:** `fe528b4beb`
- **Related contracts:** [Worker session retrieval](worker-session-retrieval-v0.md) · [Long-horizon research program](long-horizon-harness-benchmark-research-program-v0.md#6-measurement-model) · [Obelisk session evidence provider](obelisk-session-evidence-provider-v0.md) · [Explicit Todo continuation: Stage A](cross-session-memory-substrate-v0.md) · [Post-outcome memory utility](post-outcome-memory-utility-attribution-v0.md) · [LoopX-SessionBench](https://github.com/loopx-project/LoopX-SessionBench) ([agentic retrieval RFC](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/AGENTIC_RETRIEVAL_RFC.md))
- **Language mirror:** [中文版](session-retrieval-benchmark-study-v0.zh-CN.md) is the semantic mirror.

## Document map and maintenance

Sections 1–10 define the narrowed `v0` study contract and acceptance criteria. §4 describes the baseline assets on `main` (`fe528b4beb`), §11 sets the staged delivery gates, and §12 records open decisions. This mechanism-study contract (`Delivery maturity: Partial`) records shipped M0 tooling while keeping runtime defaults unchanged (`promptMode=off`) and claiming no capability uplift until two-model-family Stage 1B paired runs clear §9 gates.

## 1. Decision summary

1. **Scope the `v0` mechanism study to a self-contained, trajectory-grounded evaluation of shipped Workbench bounded retrieval (`#10814`).** Before promoting `worker-session-retrieval` beyond opt-in manual diagnostics, test on frozen decision points extracted from complex long-horizon trajectories whether bounded retrieval (`A1`) reduces repeated dead-end exploration or context-reconstruction cost at non-inferior pass rates and bounded complete cost relative to control-state only (`A0`) and full-history injection (`A3`).
2. **Decouple core `v0` evaluation from unbuilt external cross-host bridges.** On `main` (`fe528b4beb`), `WorkbenchSessionRetrievalProvider` (`#10814`) is merged, whereas `packages/loopx-obelisk` serves `decision-context` single-task recall (`host-session:codex:<thread-id>`) rather than the four-step `worker-session-retrieval` SPI. `A0`, `A1`, `A3`, and a minimal-evidence Oracle diagnostic (`D_oracle`) form the mandatory `v0` core matrix; external `@obelisk-apps/cli` arms (`A2a` / `A2b`) and multi-hour Linux `EdgeBench` runs are optional/follow-up extensions rather than `v0` blockers.
3. **Separate discovery bottlenecks, utilization bottlenecks, trigger policy, and KV-cache economics.** Evaluate `A1` under typed situation-gated hints (`T_gated`) versus standing passive prompts (`T_passive`, enabled by `#11513` prompt-mode decoupling in Workbench), use `D_oracle` to separate retrieval/uptake misses from model adoption failures, and stratify `A3` complete cost by same-executor prefix KV-cache reuse versus cross-executor zero-cache handoffs.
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

## 4. Baseline assets on `main` (`fe528b4beb`)

- **Measurement and comparison authority:** [Long-Horizon Harness Benchmark and Research Program](long-horizon-harness-benchmark-research-program-v0.md) defines matched comparison identity (§5.1), `Raw-Artifact Reset Baseline` (§5.2), complete-cost accounting with cache effects (§6.2), and post-outcome utility attribution ([`post-outcome-memory-utility-attribution-v0.md`](post-outcome-memory-utility-attribution-v0.md)).
- **Shipped Workbench retrieval & M0 hygiene (`#10802`, `#10814`, `#11513`, `f1d3985a4b`):** `apps/workbench/packages/daemon/src/worker-session-retrieval.ts` and `bin/loopx-context session` implement opt-in bounded retrieval (`workers`, `handover`, `peers`) over Workbench SQLite `events`. `#11513` (`f9c9c022b1`) decoupled `promptMode` (`off | gated | passive`, default `off`) from backend `enabled` and added `--todo-id` / multi-value `--event-kind` parity; `f1d3985a4b` hardened remote CLI parsing, coercions, and live revocation.
- **Shipped M0 Tier-0 harness (`#11515`, `2f6099a1b2`):** `benchmark/microbench/m4_session_retrieval.py`, `m4_workbench_harness.mjs`, `m4_contribute.py`, `m4_cases/`, and `benchmark/tests/test_m4_session_retrieval_microbench.py` implement deterministic offline Tier-0 checks (`python -m benchmark.microbench.run --tier 0 --suite m4`). Because `benchmark/microbench/models.py` (`DoubaoExecToolClient` / `execute_loopx_cli`) executes Core `loopx` CLI verdicts (`M1–M3`) rather than Workbench Unix sockets, Stage 1B live decision-point trials require an isolated Workbench daemon fixture socket (keeping `M1–M3` and routine zero-recall tasks as regression sentinels).
- **Standalone long-history benchmark ([`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench)):** Routed from `benchmark/microbench/m4_cases/OPEN_EVALUATION.md` (`6a1a018d14`, `1ee79a88dd`). `LoopX-SessionBench` owns public long-history Core/Long/Native panels, removal-control review rules, and the multi-stage agentic retriever builder RFC ([`docs/AGENTIC_RETRIEVAL_RFC.md`](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/AGENTIC_RETRIEVAL_RFC.md)); `loopx/benchmark/microbench/` owns Workbench provider Tier-0 checks and isolated Workbench Unix-socket Stage 1B paired decision-point replay.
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

**Statistical protocol:** Lock **`repeated_dead_end_rate`** as the single preregistered primary efficiency endpoint across both model families. When `A0` aborts or fails early while `A1/T_gated` solves the task via bounded retrieval, successful trials naturally process more tokens than aborted `A0` runs, so absolute token count relative to failing `A0` is confounded by pass rate. Keep complete processed tokens, cache-stratified input tokens, and wall-clock time as mandatory secondary cost guardrails (comparing `A1/T_gated` against `A1/T_passive` and `A3`, plus enforcing `<= 5%` token/wall-clock overhead on zero-recall sentinels). Treat the initial `12` `M4a` pairs as a pilot to freeze non-inferiority margin, sample size, and stopping rule by independent task family before confirmatory runs. Binary pass rates use paired exact McNemar tests + 95% bootstrap CIs; continuous cost/dead-end metrics use paired Wilcoxon signed-rank tests + paired bootstrap CIs. Zero-uptake, negative, and timed-out runs stay in the denominator.

### Go / No-Go gates

| Gate | Required evidence | Consequence if unmet or inconclusive |
| --- | --- | --- |
| `v0` Stage 1 (`M2` gated-hint readiness) | Tier-0 offline checks 100% green; on both evaluated model families independently, `A1/T_gated` vs. paired `A0` achieves non-inferior pass rate (lower CI bound above negative margin) and significant reduction in the preregistered primary efficiency endpoint (`repeated_dead_end_rate`), with complete provider-reported telemetry; `100%` cross-scope rejection; zero pass regression and `<= 5%` token/wall-clock overhead on zero-recall sentinels (secondary cost guardrails compare `A1/T_gated` vs `A1/T_passive` and `A3`; `A1/T_passive` is reported diagnostically, never cherry-picked) | Keep `worker-session-retrieval` manual-only (`promptMode=off`); do not advance to automated gating or Stage 2 |
| Optional cross-host SPI (`A2b` vs `A1` / `A2a`) | `A2b` improves retry accuracy/cost over `A2a` and adds cross-host cold-recall coverage beyond `A1` | Do not build or promote automated cross-host Obelisk session wiring |
| Product default-on consideration (C4, Post-`v0`) | Stage 1 passed + deferred Stage 2 `EdgeBench` uplift (`N >= 5` cells) with clean sentinels + separate maintainer RFC approval | Capability remains default-off |

## 10. Reproducibility contract

Every study run emits a versioned manifest and public-safe summary recording dataset digest, git commit, Workbench/provider version, exact model IDs and `reasoning_effort`, prompt mode (`off | gated | passive`), cache-hit token breakdown, explicit `null` for missing telemetry (never coerced to `0`), and `experiment_board.py`-compatible paired tables.

## 11. Normative delivery plan (narrowed `v0`)

| Milestone | Entry condition | Exit evidence |
| --- | --- | --- |
| M0 · Pre-benchmark hygiene & Tier-0 harness | **Implemented on `main` (`#11513`, `#11515`)** — `promptMode` (`off \| gated \| passive`, default `off`) decoupled from backend `enabled`; M4 Tier-0 fixture harness and `LoopX-SessionBench` handoff merged | `python -m benchmark.microbench.run --tier 0 --suite m4` and `benchmark/tests/test_m4_session_retrieval_microbench.py` pass in `<15s` (routing, scope rejection, mixed exits, slice pagination, solver-view leakage, public-safety scan) |
| M1 · Stage 1 paired decision-point study | **Open** — requires isolated Workbench Unix-socket live replay across two independent model families with complete provider-reported telemetry and clean zero-recall sentinels | Paired report across core arms (`A0`, `A1` `T_gated`/`T_passive`, `D_oracle`, `A3`) + zero-recall sentinels and explicit Go/No-Go verdict (`promptMode` stays `off` until cleared) |
| Post-`v0` (Deferred) | M1 passes Go gate and follow-up RFC requests C4 default-on or cross-host expansion | Optional `A2a`/`A2b` cross-host panel and/or Stage 2 `EdgeBench` checkpoint-fork & golden-case full-budget report |

**2026-12-26 decision: No-Go for promotion.** The [live replay runner](../../../benchmark/microbench/m4_live_replay.py) shipped in #12364. Real Workbench socket and CLI tests verify the invocation path. The single-family pilot used estimated tokens, leaving independent replication and the §9 sentinel cost bound unverified. Keep retrieval manual (`promptMode=off`). Before confirmation, freeze the non-inferiority margin, sample size and stopping rule by independent task family. Reassess with paired five-arm results, provider-reported usage and zero-recall sentinel overhead for each model family separately.

## 12. Open decisions (narrowed)

1. **Shared trajectory extraction format across contributors — Resolved / Converged:** Public long-history task schemas, removal-control rules, and independent contributor review now live in [`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench) and [`benchmark/microbench/m4_cases/OPEN_EVALUATION.md`](../../../benchmark/microbench/m4_cases/OPEN_EVALUATION.md), while `loopx` owns Workbench-specific Tier-0 checks and Stage 1B Unix-socket replay fixtures.
2. **Minimum worthwhile effect size for confirmatory `M1` sign-off:** Proposed practical floor (in addition to §9 statistical significance on `repeated_dead_end_rate`) is `>= 20%` relative reduction in `repeated_dead_end_rate` at non-inferior pass rate, with `<= 5%` zero-recall sentinel overhead and bounded secondary cost relative to `A1/T_passive` and `A3`.

---

## Appendix A. Decision and execution log

- **2026-12-16 (`#10853`):** Accepted initial bounded session retrieval study contract.
- **2026-12-17 (`#11512`):** Synced baseline to `main@300f8eef60` (recognizing merged `#10814` Workbench retrieval and `#10828` `turn-memory`); narrowed mandatory `v0` matrix to self-contained `A0` / `A1` / `D_oracle` / `A3` over trajectory-derived frozen decision points; noted Workbench prompt-decoupling and daemon-socket runner requirements; demoted external Obelisk CLI arms (`A2a`/`A2b`) and Linux `EdgeBench` campaigns to optional/post-`v0` gates.
- **2026-12-24:** Synced baseline to `main@fe528b4beb`: marked M0 implemented (`#11513` prompt-mode decoupling, `#11515` Tier-0 M4 harness), linked standalone [`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench) (`6a1a018d14`, `1ee79a88dd`) to resolve Open Decision #1, locked `repeated_dead_end_rate` as the single preregistered primary efficiency endpoint in §9 (with complete/cache-stratified tokens and wall clock as secondary guardrails alongside `<= 5%` sentinel overhead), and kept `promptMode=off` pending two-model-family Stage 1B qualification.

### 2026-12-27 Two-family exploration, keep `promptMode=off`

At main `e80530e636`, #12585 separates no-probe exits from history followed by a probe and verified success without repeats. With fixed labels the original gate moved Astra from 18/24 to 23/24 and left 30B at 0/24. Structured arguments yielded 19/24 and 0/24 respectively. Early exits can lower the repeat rate.

Cells show passes out of 24 and tokens per success (input including cache once plus generation, including failures). The asterisk marks a lower bound due to missing failed-call usage.

|Permuted candidates|Qwen3-Coder-30B-A3B 4-bit|GPT-6.3 Astra|
|---|---:|---:|
|No history|6 / 6,023|10 / 205,329*|
|Automatic snippets|16 / 2,507|24 / 37,991|
|Automatic full search receipt|17 / 5,720|23 / 41,786|
|Prompted snippet lookup|19 / 2,610|24 / 53,340|
|Prompted full receipt lookup|15 / 6,900|24 / 55,198|

Automatic snippets minimized tokens per success on this template for both families. Full receipts also changed metadata. Pass differences versus snippets were inconclusive. Independent single-turn repairs (six opposing policy pairs sharing one baseline generation each) moved Astra from 6/12 to 11/12 and 30B from 1/12 to 0/12. Scoring required regression and target behavior without citation credit. Cross-task transfer and §9 qualification remain unproven.

### Automatic excerpt comparisons

Record which component supplied `auto_short` before comparing runs.

| Path | Read and accounting unit |
| --- | --- |
| M4 harness, [`_short_history`](../../../benchmark/microbench/m4_live_replay.py) | Request-scoped `locate`, then one `search --query probe --compact` on the first binding if available. Python slices each returned snippet to 420 Unicode code points and the newline-joined text to 3,400 code points, including separators. This command uses the provider’s default limit of five hits, so the joined text can be shorter. Sentinels skip prefetch. The executor receives the text without retrieval credentials. |
| [Workbench Goal prompt](worker-session-retrieval-v0.md#workbench-automatic-excerpts), #12991 at `026ac62c39` | One authorized timeline on a matching signal and at most one relevant clipped-row read. Up to 800 UTF-16 code units of excerpt bodies, plus references and framing. A supplementary character such as `U+20000` uses two units here and one Python code point. |

The command below runs only the serial M4 pair `A0` / `auto_short`. Seed 530 shuffles all 24 candidate permutations with the same mapping per pair and fixed display order. Prefetch measures delivery. Model adoption requires separate evidence. The historical experiment constrained model actions, so remeasure timing and tokens for the live executor.

```sh
uv run --extra test python -m benchmark.microbench.run --suite m4 --tier 1 --live --m4-pair-limit 24 --m4-permuted-comparison
```

**Workbench evaluation still open.** #12991 reports an exploratory three-pair replay on an earlier build. Its seeded worker reports and synthetic slice tests establish boundary behavior only. The following product comparison has **not run** as part of this documentation update.

| Paired inputs with identical authorization and cutoff | Compare `off` with `auto_short` on the same build |
| --- | --- |
| First lightweight fork, repeated failure, worker awaiting verification | Record source and cutoff fidelity, timeline and slice calls, evidence use, repeated dead ends and independently verified success. |
| Ordinary turn, recovered retry, stale Goal instance | Check for zero automatic reads and unchanged prompt text where applicable. Count local checks, wall time and full token cost, including failures and cache usage. |

Keep the §9 two-family gate separate. Neither the M4 pair nor this proposed comparison qualifies the full `A0`, `A1/T_gated`, `A1/T_passive`, `D_oracle`, `A3` matrix with sentinels. Keep `promptMode=off` as the default.

## Appendix B. Rejected alternatives

- **Block `v0` evaluation of `#10814` on unbuilt cross-host Obelisk SPI adapters or 18-hour `EdgeBench` container runs:** Rejected so `#10814` can be falsified or validated immediately on controlled, trajectory-grounded decision points at low cost.
- **Run Workbench `loopx-context session` trials through `microbench`'s Core-CLI-only `execute_loopx_cli` shim without daemon sockets:** Rejected because `#10814` authenticates via Workbench Unix sockets and requires realistic multi-step tool/read-slice interaction.
- **Share or directly read external `~/.obelisk` SQLite files:** Rejected due to AGPL-3.0 isolation and schema lifecycle coupling.

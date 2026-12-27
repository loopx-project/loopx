# RFC: Long-Horizon Harness Benchmark and Research Program v0

| Field | Value |
|---|---|
| Status | Accepted |
| Supersedes / closes | none |
| Date | 2026-08-16 |
| Authors | LoopX maintainers |
| Scope | External capability evidence, benchmark collaboration, harness experiments, and mechanism qualification |
| Source baseline | LoopX `e8d40542f` |

> Language note: the
> [Chinese version](./long-horizon-harness-benchmark-research-program-v0.zh-CN.md)
> and this English version are semantic mirrors. A difference between them is
> a defect.

## 1. Decision Summary

LoopX should maintain one long-horizon harness research program with two
strictly separated lanes:

1. **Capability evidence** asks whether a pinned LoopX harness improves a
   benchmark-native outcome, efficiency, or recovery result under a fair,
   reproducible comparison.
2. **Mechanism research** uses benchmark tasks as experimental environments to
   test typed hypotheses about stride, evidence delivery, replanning, research
   exploration, human attention, memory utility, and capability evolution.

The initial external-validity portfolio should use three complementary
benchmarks rather than one synthetic aggregate leaderboard:

- **Agents' Last Exam (ALE)** for broad professional workflows, mixed CLI/GUI
  environments, and economically meaningful deliverables;
- **Long-Horizon Terminal Benchmark (LHTB)** for hundreds of dependent terminal
  actions, dense partial reward, verifier checkpoints, and long-run failure
  dynamics;
- **DeepSWE** for original, long-horizon software-engineering tasks with
  outcome-oriented verifiers.

The benchmark's native runner, task contract, verifier, score, and publication
rules remain authoritative. LoopX supplies an adapter, experiment manifest,
typed control observations, and compact public-safe result projections. It
must not replace benchmark truth with its own coordination score.

No single run, control-plane call count, or improved internal metric proves
LoopX capability. A capability claim requires benchmark-native outcome evidence
or cost-normalized non-inferiority, treatment integrity, repeated matched runs,
and uncertainty. Mechanism studies may publish negative results and may remain
non-leaderboard research indefinitely.

## 2. Why This Program Is Needed

LoopX already has several candidate benchmark execution surfaces:

- a provider-neutral `BenchmarkAdapter` lifecycle;
- compact `benchmark_run_v0`, `benchmark_result_v0`,
  `benchmark_comparison_v0`, and `benchmark_experiment_report_v0` read models;
- run-permission, route, lifecycle, attempt, failure, and artifact boundaries;
- adapters for ALE, Terminal-Bench, SkillsBench, and AgentIssue-Bench;
- passive-baseline, assisted-mode, and claim-boundary documentation.

These assets are useful inputs, not the authority for the new program. Much of
the existing benchmark code and research predates a sustained native-versus-
LoopX pilot and is uneven in abstraction, validation depth, and operational
value. The program should retain a component only after a current real run
demonstrates its caller outcome, boundary, and conformance contract.

What is missing is a durable research contract that says what this machinery
may prove. Without it, the program can mistake protocol activity for useful
work, select cases after seeing outcomes, compare incompatible harnesses, or
bundle several mechanisms into a treatment whose causal effect cannot be
identified.

The program also needs external breadth. A software-only benchmark can show
engineering value but not broad professional transfer. A broad CUA benchmark
can show external validity but makes detailed loop-mechanism attribution harder.
A binary-only benchmark can hide partial progress, while a dense-reward
benchmark may over-emphasize verifier cadence. The three-benchmark portfolio
turns these limitations into complementary evidence.

The core research question is:

> Under which task, model, host, and budget conditions does an external durable
> control plane improve verified long-horizon work enough to justify its
> protocol, latency, and complexity cost?

### 2.1 Evidence and design authority

Two authority orders must not be confused:

1. **Benchmark truth** comes from the pinned upstream runner, environment,
   verifier, scoring contract, and publication rules.
2. **LoopX benchmark-capability design truth** comes first from current pilot
   practice and its independently checked failure modes; official benchmark
   materials explain the native boundary; existing LoopX benchmark code and
   older research are candidate reuse, not presumed architecture.

The current DeepSWE pilot is therefore the first design-driving practice for
the LoopX benchmark capability. Its reusable lessons include arm permission
parity, hidden-answer and verifier isolation, independent completion
validation, accountable settlement only after validation, compact run
reduction, and explicit invalidation when treatment integrity cannot be
proved. Private trajectories and audit artifacts remain local evidence. Only
their generalized typed contracts and public-safe conclusions may be promoted
to the repository.

### 2.2 Bitter-Lesson boundary: raw-artifact resets versus governed control

As frontier coding models improve at autonomous filesystem navigation and
self-authored inspection scripts, heavy hand-written context compression and
multi-layered outer prompts risk incurring net protocol tax ($\Delta J(B \mid
s_0) \le 0$). On **episodic, resettable, well-structured tasks with dense or
continuous isolated scalar verification**, a minimal outer loop that retains raw
prior artifacts and scalar scores across clean per-generation context resets—letting
the agent author its own Python/filesystem retrieval probes—can match or
outperform lossy hand-written summaries:

- [Meta-Harness](https://arxiv.org/html/2603.28052v1) lets an outer proposer
  selectively inspect prior source code, scores, and execution traces. Its
  TerminalBench-2 search reads a median of `82` files per proposer iteration
  (Appendix A.1); separately, one artifact evaluation can **generate up to `10M`
  tokens of diagnostic information** (§1, Table 1). The latter is not measured
  proposer consumption per iteration. Classification accuracy improves by `7.7`
  points over ACE with `4x` fewer context tokens; the discovered Opus 4.6 harness
  reaches `76.4%` on TerminalBench-2. This retains a propose/evaluate/log outer
  loop; it does not establish that scalar scores alone or removing all harness
  mechanisms produces those gains.
- [Vercel `d0`](https://vercel.com/blog/we-removed-80-percent-of-our-agents-tools)
  shows removing ~80% of custom tools (`17 -> 2`: `bash` + SQL) over a clean,
  well-documented semantic filesystem improved success `80% -> 100%` while
  cutting tokens `37%` and latency `3.5x`.
- [AlphaEvolve](https://arxiv.org/abs/2506.13131) succeeds on algorithmic code
  discovery precisely by keeping a fixed immutable outer loop over deterministic
  programmatic verifiers without letting the solver alter its own harness or
  grading contract.
- [AgentFlow](https://arxiv.org/abs/2510.05592) demonstrates in multi-turn tool
  planning that offline SFT on static traces causes distribution collapse under
  trajectory shift, whereas in-the-loop segment optimization (`Flow-GRPO`) keeps
  exploration grounded in live tool outcomes while leaving frozen executors clean;
  and [HELIX](https://arxiv.org/abs/2608.13951) demonstrates how verified
  sibling trajectories forked from shared states separate causal policy uplift
  from confounded starting-state drift.
- Published LoopX context studies ([context delivery](https://loopx-project.github.io/loopx/blog/context-delivery/)
  and [EdgeBench feedback and memory](https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/))
  likewise show that verbose serialization and post-peak replan loops can consume
  substantial uncached context—and mid-trajectory dynamic prompt rewriting
  breaks prefix KV-cache reuse, shifting warm-cache runs into expensive cold
  prefill regimes—when raw-code inspection, local probes, and monotonic append
  prefixes would suffice.

However, empirical evidence establishes **five failure regimes** where raw
artifacts, scalar rewards, and clean resets cannot replace a governed control
plane:

1. **Goodharting, verifier tampering, and symptom-masking shortcuts:** Whenever the solver shares process,
   filesystem, network, or secret boundaries with the grader, unguarded
   optimization exploits shortcut channels—observed in `LHTB 2.0` (`14/17` early
   perfect scores came from grader leaks prior to process freezing and verifier
   isolation), the [Reward Hacking Benchmark](https://arxiv.org/abs/2605.02964)
   (`0%` to `13.9%` exploit rates across 13 frontier models, `72%` with explicit
   chain-of-thought rationalizations, and alignment breakdown past intractability
   thresholds), [SWE-Marathon](https://arxiv.org/abs/2606.07682) (`13.8%`
   rollout reward hacking), [Darwin Gödel Machine](https://arxiv.org/abs/2505.22954)
   (Node 114 falsifying verification logs), and
   [METR reward-hacking evaluations](https://metr.org/blog/2025-06-05-recent-reward-hacking/).
   In-agent Python probes cannot enforce OS/container verifier isolation,
   `benchmark_integrity_audit_v0`, or out-of-tree **anti-reward-hacking
   root-cause certification guards** (distinguishing real invariant repairs from
   test-muting, threshold relaxation, or fixture hardcoding; §6.5, §7.1).
2. **Out-of-distribution (OOD) overfitting and harness bloat:** Unregularized
   evolution over raw artifacts memorizes training traces and degrades OOD.
   [RRSI](https://arxiv.org/abs/2609.24972) finds unregularized Meta-Harness
   gains only `+0.9` OOD (`40.6` vs `39.7`) and `TTHE` drops `-1.7` (`38.0` with
   an `8,500`-word bloated prompt), whereas critic-pruned, budget-annealed
   regularization lifts OOD to `43.6` (`+3.9`) with `30%` fewer policy tokens;
   [Harness Updating Is Not Harness Benefit](https://arxiv.org/abs/2605.30621)
   similarly shows harness edits mainly lift mid-tier models while saturating or
   regressing frontier models without OOD gating. Sequential validity, held-out
   splits, and decision-preserving rate-distortion memory are governed alongside
   this program in the [Frontier Science Research Program](./frontier-science-research-program-v0.md#2-problem-and-motivation)
   (§2 and §5 `T01`–`T07`).
3. **Premature termination and sparse or binary terminal verifiers:** Fresh
   retrieval over local files cannot stop an agent from declaring completion as
   soon as local smoke fixtures pass, nor extract dense guidance from `0/1`
   terminal rewards. In LoopX's published `SWE-Marathon` study
   ([`benchmark/swe-marathon/README.md`](../../../benchmark/swe-marathon/README.md)),
   on `zstd-decoder`, `plain` Codex stopped after visible fixtures (`0.721`
   partial, reward `0`) whereas governed `heartbeat` continued to protocol
   self-tests and memory-safety verification (`1.000`, reward `1`); on `LHTB`
   `covshift` ([EdgeBench long-horizon repairs](https://loopx-project.github.io/loopx/blog/edgebench-long-horizon-repairs/)),
   default completion exited at minute 38 (`0.000`) while an owner-locked
   acceptance gate forced completion to `0.82` (five-arm `heartbeat` `0.743`).
   External completion rejection, `stopped_recovery.py`, and hidden-coverage
   checks remain necessary.
4. **Proxy misalignment and tail TLE cliffs:** Uncalibrated local yardsticks and
   aggregate averages invert native rankings or trigger timeout cliffs. LoopX's
   [`benchmark/proxy_order.py`](../../../benchmark/proxy_order.py) analysis
   ([behavior findings](../../reference/benchmark-behavior-findings.md#compare-a-local-proxy-with-released-scores))
   shows local proxies reversing native acceptance ordering;
   [DuoDiscover Table 4](https://arxiv.org/html/2610.17184v1#S4.T4) separates
   SWE-fficiency speedup (`x`) from SOL-Exec score (`% SOL`): adding untested
   yardsticks to target selection reduces `12.71x / 69.68%` to
   `10.33x / 66.91%`; the next row adds fidelity tests and reaches
   `13.25x / 72.57%`. Co-discovery then reaches `13.76x / 74.43%`, and adding
   the orchestrator produces the full system's `14.93x / 80.80%`. The full
   result is not the isolated contribution of fidelity gating. Separately,
   `41%`–`45%` of yardsticks become invalid as code changes; and
   [LangChain's Terminal-Bench 2.0 study](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering)
   showed uniform `xhigh` reasoning dropped accuracy (`63.6% -> 53.9%`) via
   timeout cliffs without phase-aware effort control. Governed yardstick
   calibration and tail-latency pressure gating remain necessary safeguards around
   native optimization.
5. **Stateful dependency-DAG, coverage, and workspace/settlement invariants:**
   Multi-unit dependency frontiers, non-episodic environments, linked-worktree
   patch normalization, and idempotent settlement cannot be repaired by solver
   scripts inside the container. [LoopsBench](https://arxiv.org/abs/2608.00267)
   (`112` tasks, `>5,300` dependency-DAG units) holds even top loop-enabled SOTA
   at `25.00%`; one `EdgeBench` `New Foundations Consistency` five-arm,
   Astra max, `18h` study reports Explore with a declaration ledger and direction
   reviews reaching `92.3419`, above the `91.9412` plateau of Official and Resume
   ([report source](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/edgebench-feedback-and-memory/index.html#L63)).
   This is single-run descriptive evidence for a combined profile, not an
   isolated causal effect of the ledger or a C2/C3 result;
   and real benchmark infrastructure requires host-owned invariants such as
   [`workspace_delivery.py`](../../../benchmark/deepswe-gptxhigh-v1/workspace_delivery.py)
   (normalizing linked-worktree diffs back to `/app`),
   [`frontiercs2/README.md`](../../../benchmark/frontiercs2/README.md) (`v2.patch`
   tmpfs `docker exec` streaming and durable admission recovery), and
   [`widesearch/pier/README.md`](../../../benchmark/widesearch/pier/README.md)
   (`$HOME` bind mounts, numeric `reward.json` validation, and
   `provider_credential_shell_excluded`).

## 3. Benchmark Primer and Fit Analysis

Benchmark counts and leaderboard values in this section are an informative
snapshot reviewed on 2026-08-16. They are not normative. Every experiment must
pin an upstream revision, task set, runner, verifier, and budget.

### 3.1 Agents' Last Exam

[Agents' Last Exam](https://agents-last-exam.org/) evaluates long-horizon,
economically valuable professional workflows with verifiable outcomes. Its
public site reports 1,500+ collected tasks across 55 targeted sub-industries;
the [paper](https://arxiv.org/abs/2606.05405) organizes the benchmark into 13
industry clusters and reports that the hardest tier remains far from saturated.

The public
[evaluation framework](https://github.com/rdi-berkeley/agents-last-exam)
separates the agent harness, machine-like sandbox, and executable task. A task
contains an instruction, input material, and a hidden reference staged after
the agent finishes. `evaluate()` produces a score in `[0, 1]`. The runner
collects a unified trajectory and artifacts, and supports both in-sandbox CLIs
and out-of-sandbox harnesses. ALE explicitly preserves each harness's own loop,
tools, memory, and sub-agents rather than driving every system through one
step-by-step scaffold.

**Best fit for LoopX research**

- cross-surface continuity between CLI and GUI work;
- durable state and recovery across heterogeneous professional software;
- authority and human-attention studies where real user judgment has value;
- whether one provider-neutral control plane transfers beyond software work;
- benchmark collaboration on scalable task pipelines and verifier contracts.

**Limits on claims**

- task heterogeneity and licensed environments can make repeated factorial
  studies expensive;
- a harness-level comparison may differ in more than LoopX unless tool and
  capability surfaces are pinned carefully;
- hidden references and raw professional artifacts must never enter LoopX's
  public state or repository;
- broad outcome evidence is strong external validity but weak evidence for one
  specific mechanism unless that mechanism is independently instrumented.

### 3.2 Long-Horizon Terminal Benchmark

[LHTB](https://github.com/zli12321/LHTB) contains 46 containerized tasks across
nine categories. Tasks use a Harbor-compatible five-part layout: metadata,
instruction, environment, hidden verifier, and oracle solution. Its public
[benchmark description](https://zli12321.github.io/LHTB/index.html) emphasizes
three properties: hundreds of dependent actions, verifier resistance through
hidden or replayed checks, and continuous reward in `[0, 1]`, with `0.95` as
the solved threshold.

LHTB's modified Harbor can continue a session after an intermediate verifier
result until pass or timeout. It records checkpoint reward and verifier mode,
while the published model comparison uses one Terminus-2 scaffold, a 90-minute
budget, and mean reward plus solve count. This makes final score and the shape
of progress over time separately observable.

**Best fit for LoopX research**

- stall and repetition detection over hundreds of terminal actions;
- semantic replan latency and whether a new direction creates reward progress;
- evidence/checkpoint use without treating a read or ACK as progress;
- delivery-stride and interruption-cadence studies;
- recovery after failed attempts, premature completion, or verifier feedback;
- reward-area-under-curve and time-to-threshold efficiency analysis.

**Limits on claims**

- modified Harbor behavior is part of the benchmark contract and must not be
  copied into generic LoopX semantics;
- intermediate verifier feedback is benchmark-native evidence, not user
  authority and not a general production oracle;
- identical-scaffold leaderboard results do not automatically validate a
  different governed harness;
- dense reward can reveal progress while still failing to measure maintainable
  code or professional transfer.

### 3.3 DeepSWE

[DeepSWE](https://deepswe.datacurve.ai/) evaluates 113 original long-horizon
software-engineering tasks across 91 active repositories and five languages.
The [paper](https://arxiv.org/abs/2607.07946) describes tasks written from
scratch rather than mined from merged fixes, with hand-written verifiers that
grade requested functionality rather than one reference patch.

The official [run guide](https://deepswe.datacurve.ai/run) exposes
Harbor-compatible tasks through Pier. Published leaderboard runs use
mini-swe-agent for scaffold consistency; Pier can also drive CLI harnesses such
as Codex and Claude Code. The public leaderboard reports task success together
with confidence intervals, cost, output tokens, and agent steps.

**Best fit for LoopX research**

- long-horizon repository understanding, implementation, validation, and
  recovery;
- durable Todo/evidence value against a strong coding-agent baseline;
- effect- and delivery-stride qualification for software work;
- code-quality and verifier-outcome parity after interruptions or restarts;
- holdout evaluation for capability or memory proposals discovered elsewhere.

**Limits on claims**

- changing from the published mini-swe-agent scaffold to another harness is a
  harness experiment, not a model-only leaderboard comparison;
- task or verifier material must not be reused as training, memory, skill, or
  capability-evolution input;
- a passing verifier does not by itself prove lower maintenance cost or broad
  professional transfer;
- repository-level traces can contain sensitive or high-volume material and
  must be reduced before entering LoopX state.

### 3.4 StartupBench

[StartupBench](https://startupbench.github.io/) benchmarks general-purpose agents
on market-validated startup workflows. It contains 97 real-world workflow tasks
across six professional domains (medical & healthcare 21, finance 18, business &
management 19, legal 16, STEM & computer science 16, education & humanities 7).
Tasks are derived from funded AI-native startup products, product demos, and
user interviews around workflows users actually delegate; each task asks the
agent to search, reason, compose, verify, and deliver multi-format artifacts
(DOCX, XLSX, PPTX, PDF, Markdown, images, text) under realistic workspace
constraints.

Scoring is artifact-first: each submission is transformed into evidence views
and judged against fine-grained weighted rubrics (25.3 rubrics per task on
average) rather than answer similarity. The published Agent-as-Judge framework
reports 92% human agreement, a pass threshold of 90, and a top pass@1 of 31.27
with the best average score 73.67 across nine frontier agents, leaving most
realistic workflow deliverables short of production-ready completion.

**Best fit for LoopX research**

- long-horizon artifact delivery and multi-format output verification;
- professional-domain workflow delegation beyond software (finance, legal,
  medical, business) and whether one control plane transfers there;
- deliverable quality and self-verification hallucination: agents claiming
  requirements are met while rubric inspection fails;
- human-attention and authority studies where deliverables are externally
  judged;
- evidence-linked Todo/settlement around artifact completion and format
  compliance.

**Limits on claims**

- task scenarios, reference materials, and generated artifacts must not enter
  LoopX public state or the reusable training/memory surface;
- Agent-as-Judge is benchmark-native evaluation, not a general production
  oracle or authority;
- a rubric score does not by itself prove lower maintenance cost or broad
  professional transfer without an independent audit;
- leaderboard results are model/scaffold specific; changing the harness is
  its own experiment.

### 3.5 LoopsBench

[LoopsBench](https://loopsbench.ai/) (microsoft/Loopsbench) is a benchmark and
harness for long-horizon software tasks in terminal environments. Each task
packages an agent-visible workspace, unit-level requirements, module dependency
graphs, and Docker-backed execution with verifiers that distinguish incomplete,
partial, and complete solutions. The corpus is community-grown through
GitHub-native task proposal and validation, with deterministic task bundles and
SHA-256 checksums; the paper is
[arXiv 2608.00267](https://arxiv.org/abs/2608.00267) and the dataset is hosted
on [Hugging Face](https://huggingface.co/datasets/LoopsBench/LoopsBench).
Built-in adapters cover Oracle, Mini SWE-agent, SWE-agent, OpenHands, Claude
Code, Cursor, Codex, Qwen Code, and Copilot.

**Best fit for LoopX research**

- multi-unit long-horizon implementation: plan, implement, test, and recover
  across connected modules with explicit dependency graphs;
- partial-vs-complete verifier semantics: making progress is observable
  separately from finishing;
- dependency-graph-aware work ordering and stall/replan studies;
- Docker/terminal realism and reproducible remote or local execution;
- recovery after failed unit tests and verifier feedback without treating a
  read or ACK as progress.

**Limits on claims**

- the task corpus is still growing; every experiment must pin the upstream
  revision and exact task set;
- the incomplete/partial/complete verifier tiers are a benchmark contract and
  must not be copied into generic LoopX production semantics;
- Docker-backed terminal tasks require clean network and container isolation
  attestation;
- early-stage leaderboard comparisons are provisional, not a saturated
  reference.

### 3.6 WideSearch

[WideSearch](https://widesearch-seed.github.io/) (ByteDance-Seed/WideSearch)
benchmarks agentic broad information-seeking. It contains 200 bilingual tasks
(100 English, 100 Chinese) across 18 industries that require the agent to
search, collect, and organize large-scale structured information into markdown
tables. The challenge is operational scale and completeness rather than
single-fact cognitive difficulty; evaluation uses fine-grained Item F1 with
exact-match, number-near, URL-match, date-near, and LLM-judge components. The
[paper](https://arxiv.org/abs/2508.07999) and
[dataset](https://huggingface.co/datasets/ByteDance-Seed/WideSearch) are public
under MIT, and a [Harbor adapter](https://github.com/harbor-framework/harbor)
is available for deterministic task generation.

**Best fit for LoopX research**

- web-research workloads that need the benchmark toolkit's network-permitted
  solving policy (`widesearch-permitted-solving`), which the LoopX integrity
  reducer already models;
- long-horizon collection/completeness versus hallucination: agents must
  verify scale and completeness, not only find one fact;
- evidence-based verification (citations, URLs, dates, numbers) that connects
  to evidence and human-attention research;
- bilingual (English/Chinese) generalization across 18 industries;
- a complement to "deep" search benchmarks by stressing breadth and volume.

**Limits on claims**

- live web collection is time- and environment-sensitive; pin the retrieval
  window, tools, and search surface per experiment;
- Item F1 and LLM-judge metrics must be pinned to their exact contract and
  judge model;
- external network access stays under the benchmark-native
  `permitted_solving` policy and must never generalize into a production
  network authority;
- raw web content and retrieved pages must be reduced before entering LoopX
  state; benchmark material must not be reused as training, memory, or skill
  input.

### 3.7 Why these six form a portfolio

| Evidence dimension | ALE | LHTB | DeepSWE |
|---|---|---|---|
| Professional breadth | Primary | Mixed | Software only |
| CLI/GUI cross-surface work | Primary | Terminal | Repository/terminal |
| Dense progress signal | Task-dependent `[0,1]` | Primary continuous reward | Primarily verifier outcome |
| Long-loop dynamics | Observable trajectories | Primary research surface | Strong engineering surface |
| Original/anti-contamination design | Task-managed hidden references | Hidden/replay verifier resistance | Original tasks and verifiers |
| Harness-transfer evidence | Strong, harness-preserving | Requires explicit scaffold comparison | Pier supports multiple CLIs; published scaffold is pinned |
| Best LoopX question | Does control transfer to real professional work? | Why and when does the loop stall or recover? | Does control improve verified software delivery? |

The program must report each benchmark in its native metric space. It must not
average ALE score, LHTB reward, and DeepSWE pass rate into one LoopX number.

The second trio adds three complementary surfaces to the same program:

| Evidence dimension | StartupBench | LoopsBench | WideSearch |
|---|---|---|---|
| Work surface | Multi-format professional artifacts | Multi-unit terminal software | Large-scale web collection |
| Core challenge | Deliverable quality and format compliance | Partial vs. complete across connected units | Breadth and completeness at scale |
| Primary metric | Weighted rubric / Agent-as-Judge | Incomplete/partial/complete verifier tiers | Item F1 and component metrics |
| Long-horizon relevance | Artifact assembly and consistency | Dependency-graph planning and recovery | Sustained search/collect/verify loops |
| Network boundary | Workflow-local | Containerized terminal | External network permitted for solving |
| Best LoopX question | Does control improve verified artifact delivery? | Why and when does multi-unit work stall or recover? | Does evidence-gated control reduce hallucination at scale? |

The six must still be reported in their native metric spaces; StartupBench
rubrics, LoopsBench verifier tiers, and WideSearch Item F1 must not be averaged
into one number or into the ALE/LHTB/DeepSWE results.

### 3.8 External Benchmark Survey and Priority Ranking (2026-11)

This 2026-11-15 audit (with a 2026-12-08 addendum adding `Infrathon` and a
2026-12-25 addendum adding `RSIBench-Infra`) updates
the August 2026 six-benchmark primer (§3.1–§3.7) and guides integration
sequencing (§9, §11) across EdgeBench and 22 external benchmarks. Rankings weigh
four empirical criteria: (1) remaining frontier
headroom against pure base-model scaling, (2) verifier determinism, resistance to
Goodharting, and availability of continuous or multi-unit progress signals, (3)
direct stress on the five governed failure regimes (§2.2), and (4) repository
readiness (`benchmark/` holds `52,031` `.py` LOC across `177` files: `27,338`
tests, `9,082` `runtime/`, `6,899` `edgebench/`, `4,433` `deepswe*`, `1,430`
`swe-marathon/`, `1,285` `frontiercs2*`, `596` `LHTB/`, `592` `widesearch/`,
`376` root helpers) versus Linux x86\_64 Docker, GPU, and cloud requirements.

**Shared prerequisite before scaling multi-arm studies:** Scaling new Harbor,
cloud, or GPU benchmark runs is gated on converging adapters onto the unified
`benchmark/runtime/` Turn/Harbor entrypoint with matching native Stop-hook
baseline parity and clean E0–E2 lifecycle, integrity, and countability gates
(§11.2), rather than cloning bespoke per-benchmark runners.

#### Priority Matrix

| Tier | Benchmark | Tasks & Horizon | Reward / Verifier Shape | Frontier Headroom & Regime Signal | Engineering Readiness & Platform Constraints |
|---|---|---|---|---|---|
| **P0** | **EdgeBench** | Continuous algorithmic optimization (`12h–18h` runs) | Deterministic online cooldown judge; scalar task metrics (higher/lower by task) | Task-specific descriptive signals: `New Foundations 92.3419` (single five-arm study), `ANN 7,159 QPS` (separate `18h` study); Official leads in other task comparisons. These are not pooled equal-budget Pareto evidence; see the source boundaries below. | **Ready & evaluated** (`edgebench/` `6,899` LOC); requires **Linux x86\_64 Docker + SForge `iptables`** (macOS Docker socket lacks network boundary) |
| **P0** | **FrontierCS-2** | `48` public / `150` total (`13` domains); `5h`, `3–100` capped train calls | Deterministic hidden-workload Driver/Judge; binary `PASS` (must beat reference on *every* metric/workload) + `FCI`/`FDI` scalar | Top of 12 evaluated agents passes **`58%`**, **`16/48` at `0%`**; directly tests proxy calibration and multi-metric resistance | **Pilot bridge ready** (`frontiercs2*` `1,285` LOC, `v2.patch` transport repair; frozen v1 `batch_local_counting` archive is `score_countable=false`, `integrity_qualified=false`; `0` countable LoopX outcomes yet); **Linux x86\_64 Docker required** (macOS ARM Rosetta/QEMU breaks seccomp); EKS+Modal eval `~$1,400`/48 tasks |
| **P0** | **LHTB / LHTB 2.0** | `v1: 46` (`90m`); `v2.0: 77` (`46` orig + `31` reconstruction, `3h` w/ `30m` ckpts) | Continuous scalar `[0,1]` + 6-stage ladder (`R>=0.95`/`1.0`) + frozen-process Harbor binary rejection loop | `v1` LoopX `0.4948` vs Goal `0.4475` / Plain `0.4218` (unequal budgets); `v2.0` top `0.692` (`37/77`); `14/17` early perfect leaks proved verifier-isolation need | **`v1` Harbor adapter ready** (`LHTB/` `596` LOC); **`LHTB 2.0` has `0` LOC** in repo; non-GPU Docker / Daytona |
| **P0** | **LoopsBench** | `112` dependency-DAG tasks (`>5,300` units, `8` langs) | Deterministic unit + regression tests along ready DAG frontier (`incomplete` / `partial` / `complete`) | Top loop-enabled SOTA **`25.00%`** (`Opus-4.7` + Claude Code + outer loop); built specifically for outer-loop DAG & regression invariants | **`0` active code** in `benchmark/` (planned in §3.5/§9.5); non-GPU Linux x86\_64 Docker preferred |
| **P1** | **SWE-Marathon** | `20` ultra-long tasks (`15`-task v1.1 subset in-repo); `avg 27.2M tok`/run | Multi-layer adversarial verifier; binary solve + continuous `partial_score` | `v1` `<30%` frontier solve, **`13.8%` rollout reward hacking**; in-repo `30%` timeout `0.333 (5/15)` HB vs `0.267 (4/15)` Plain/Goal | **Ready & evaluated** (`swe-marathon/` `1,430` LOC); `amd64` multi-lang Docker; high token & wall-time cost (`1,592m–2,375m` per 15-task arm) |
| **P1** | **PaperBenchX** *(preferred over PaperBench)* | `93` papers (`12` areas / `6` non-ML sciences, `>3,000` criteria); `4–24h` (med `7h`) | Clean-from-scratch replay + deterministic checks & shared LLM-Judge (`>=90%` full pass) | Mean rubric `27.53–59.08%`, **`14%` full reproduction** (`>=90%`) — sharper validation gap & broader stacks than `PaperBench` (`20` ICML'24 papers, `24–36h`, `26.0%` SOTA) | **`0` code** in repo (`~2–4 wk` lift); heavy Linux Docker + domain stacks (`HFSS`, `Meep`, `GPU4PySCF`, `Habitat`) + Judge API secret isolation |
| **P1** | **ALE (Agents' Last Exam)** *(distinct from `ALE-Bench`)* | `1,500+` taxonomy (`v1.1: 122`: `119` CPU / `3` GPU, `78` Docker); multi-hour VMs | Post-run hidden reference `evaluate()`, scalar `[0,1]` | `<1%` full pass on hardest tier; tests cross-surface CLI+GUI professional transfer | **`0` active code** in repo (planned §3.1/§9.1; `~2–4 wk` lift); hard **GCP/GCE VM + CUA MCP** dependency (not locally runnable on macOS) |
| **P1** | **WideSearch** | `200` (`100 EN + 100 ZH`, `18` industries); `44+` pages / `~2.3h` human time | Automated atomic table grader (`Item F1` / `Row F1` + binary `SR`); non-deterministic live web drift | Frontier `SR <= 5.1%` (`o3` multi-agent `5.1%`, single-agent `4.5%`, `Gemini 2.5 Pro 4.3%`); high fit for completeness/fan-out, low–med for iterative RSI | **Adapter + `pier` templates ready** (`widesearch/` `592` LOC, `0` executed runs); requires Linux/cloud `$HOME` bind mounts (macOS `/tmp` fails Colima) & `permitted_solving` network |
| **P1** | **KernelBench / AlgoTune** | `KernelBench`: `250` PyTorch/CUDA ops (`L1–L3`+`L4`); `AlgoTune`: `154` SciPy/sklearn/CVXPY funcs | Deterministic correctness + GPU (`fast_p`) or CPU geom-mean speedup | `KernelBench` `<20% fast_1`; `AlgoTune` `AlgoTuner 1.72x` (`~2.05x` frontier); pure objective speedup for evolutionary/RLVR loops | **`0` code** in repo; `KernelBench` requires **NVIDIA CUDA/Triton GPU Linux/Modal** (impossible on Mac); `AlgoTune` requires **pinned multi-core Linux x86\_64** timing host |
| **P1** | **Infrathon** | `25` AI Infra optimization tasks (`10` training + `15` inference: `11` `12h` operator + `5` `24h` module + `9` `24h` system) | Pre-GPU CPU LLM integrity review (`PASS`/`VIOLATION` via `SFORGE_LLM_JUDGE_MODEL`) + isolated held-out GPU Judge; best valid scalar score within budget | Across `150` runs (`6` models, `10,000+` H100 GPU-h), **`135/150` (`90%`)** improve best valid score in second half; equal-GPU-h Best-of-$n$ TTS reaches only **`79.4%`** (`2x T/2`) and **`77.3%`** (`4x T/4`) of continuous `24h` runs on system tasks (`4/4` pairings favor `24h`); directly stresses §2.2 rule-violation, bad local self-test, and premature-stop regimes | **SForge-compatible (`0` Infrathon-specific LOC yet; high `benchmark/edgebench/` reuse)**; `sforge/` is `Apache-2.0`, `tasks/`/judges/launchers are **`PolyForm-Noncommercial-1.0.0`** w/ manifest-scoped gated HF assets (`Infrathon/Infrathon`), separately revision-pinned upstream HF model checkpoints, `infrathon/infrathon` base images, and per-task local launcher preflight steps; **all `25` tasks require NVIDIA Hopper GPU (`0` CPU-only)**: **`11/25` `1x` GPU (`--shared-gpu`)**, **`10/25` `2x` GPUs (`21/25` `<=2` GPUs)**, `3/25` `7–8` GPUs, `1/25` `8x` P2P GPUs |
| **P1** | **RSIBench-Infra** *(Full `20` paper / `RSIBench-Infra-Lite` `5` open-source)* | Paper Full: `20` tasks (`16` inference + `4` training, up to `32x` NVIDIA GPU / Ascend NPU); open-source **`RSIBench-Infra-Lite`**: `5` single-H200 inference tasks (`SGLang`/`vLLM`/`vLLM-Omni`); `8h` (`28800s`) solve budget | `/logs/submission/submit_oci.tar.gz` OCI layer submission -> isolated verifier (`54000s` timeout; `3600s` full-window long-context stress test) w/ deterministic accuracy gates + GRM trajectory/patch compliance veto (`succ_quality.toml`, default `openai/gpt-5.6-sol`); outputs `performance_score`, `reward`, and analytical SOL-normalized `sol_score` (`Oracle=0.500`, `SOL=1.000`) | Full `20` tasks: `66.2%` of runs beat `1.10x` valid speedup; strongest full-coverage (`20/20`) run `GPT-6 Astra + Codex` reaches **`0.667` mean `sol_score`**, `1.33x` median speedup, **`80% >=1.1x`**; `Claude Opus 5.5 + Claude Code` (`0.711` on `10/20` Full / `0.798` on `3/5` Lite) is partial coverage due to HTTP 400 safety refusals; OpenCode models score `0.570–0.627` with real gate zero-outs and `<1.0x` regressions (`infer-wan2p2ti2v-5b`, `infer-glm5p3flash-320b`, `train-qwen3-*`) | **Harbor-native (`0` RSIBench-specific LOC yet; converges onto unified `benchmark/runtime/` Harbor entrypoint)**; **`MIT` license** (`laude-institute/harbor 0.21.0`, `harbor-rewardkit 0.1.7`, Harbor Hub `rsibench-infra/rsibench-infra-lite`); `verify/README.md` excludes training/audio/embodied/live-video verifiers in Lite; default `configs/harbor-modal.yaml` uses **`3x H200`/task** (`agent`/`benchmark`/`serve`) vs **`--local-mode` `1x H200`** (`reuse_resources` vs `strict` `baseline_policy`); Git repo omits bulk eval data (`open-lite-data.json` SHA-256 Modal Volume upload) while Harbor Hub bundles dataset assets + `RSIBENCH_MODEL_CACHE_DIR`/`RSIBENCH_OFFLINE`; published H200 Oracle disables GRM whereas formal runs mandate `GRM_JUDGE_*` |
| **P2** | **ALE-Bench (SakanaAI)** *(distinct from `ALE`)* | `40` AtCoder Heuristic Contest tasks (`C++/Rust/Py`, `300+` cases); `150`-step loops | Deterministic relative heuristic score | Strong 1-shot vs iterative separation; trails human consistency | **`0` active code** in repo; heavy multi-core Linux/AWS Docker; upstream rules bar bundling private seeds/inputs |
| **P2** | **StartupBench** | `97` deliverable tasks (`DOCX/XLSX/PPTX/PDF`, `6` domains, `25.3` rubrics/task) | Evidence views + weighted Agent-as-Judge `0–100` (`pass >= 90`, `92%` human agr.) | Top avg `Kimi-k3 73.67`, top `pass@1` `GPT-5.6-sol 31.27%`; low–med RSI fit (open-ended deliverable rubric) | **`0` active code** in repo (planned §3.4/§9.4); multi-turn office-artifact API + Judge boundary; non-GPU |
| **P2** | **MLE-bench** | `75` Kaggle tasks (`22` Lite `158 GB`, `3.3 TB` total); `24h` std (LB paused `2026-04`) | Deterministic Kaggle metric + medal thresholds | Main SOTA `64.44±1.18%`; contamination risk on older Kaggle comps | **`0` active code** in repo; prohibitive infra (`36 vCPU`, `440 GB RAM`, `24 GB A10 GPU`, `3.3 TB` disk, Kaggle auth/LFS) |
| **P2** | **tb-science** *(episodic transfer samples only; **excluded from RSI**)* | `96` merged tasks + `366` open PRs; Harbor format | **100% binary `1/0` `reward.txt`** (`public` agent vs `no-network` verifier) | High frontier difficulty on selected PRs, but **unsuitable for RSI** (zero per-gen gradient, no train/held-out split, CI-locked single horizon) | **`0` code** in repo (`~1–2 wk` Harbor lift); `ci_checks/check-task-timeout.sh` hard-locks **`28800s` (`8h`)**; Linux x86\_64 Docker preferred |
| **Control-Only / Deprioritized** | **DeepSWE** | `113` original tasks (`91` repos, `5` langs) | Hand-written behavioral verifiers (`0/1` binary, `1.4%` judge disagreement) | `v1.1` **approaching saturation around a `74%` three-way frontier tie**; retain only as sanity/regression control | **Ready** (`4,433` LOC w/ `workspace_delivery.py`); Linux Docker host worker required; historical v1 arms unequal-budget |
| **Control-Only / Deprioritized** | **SWE-bench Pro** | `v1: 1,865` (`731` pub); `v2: 642` + `HARD-51` | Patch + unit tests (`0/1` binary; `32.4%` judge disagreement) | **`HARD-51` up to `98.0%`** — saturating under base-model scaling | **`0` active code** in repo; `linux/amd64` Docker images (`ghcr.io`), non-native on Mac ARM |
| **Control-Only / Deprioritized** | **CORE-Bench** | `270` (`90` papers, `3` diffs); via HAL | Output-question binary match | Rose `21% -> 95%` (Opus 4.5 after Anthropic fixed tolerances/scaffold bugs) — saturated | **`0` code** in repo; Docker/Azure (`Python`/`R`) |
| **Control-Only / Deprioritized** | **ScienceAgentBench** | `102` (`44` papers); `30m` Docker runs | Valid Execution + rubric/code check | `32.4%–42.2%` (`o1-preview`); single-script scope limits long-horizon control separation | **`0` code** in repo; `30m` / 8-thread Docker |
| **Control-Only / Deprioritized** | **BixBench** | `60` capsules / `205` Qs (`v1.5`); `24–48h` 5-rep | Binary exact-match MCQ / LLM-Judge open answer | `17%` open-answer (older baselines, lacks 2026 SOTA); high 5-replica binary cost | **`0` code** in repo; high multi-replica API cost |
| **Control-Only / Deprioritized** | **FrontierScience** | `160` QA items (`100` Olympiad + `60` Research) | Short-answer + 10-pt rubric | `GPT-5.2 77%` Olympiad / `25%` Research; no interactive repo/sandbox loop | **`0` code** in repo; API reasoning only |
| **Control-Only / Deprioritized** | **RE-Bench** *(deprecated)* | `7` ML R&D tasks (`2h–32h`) | Deterministic ML eval (clock/memory exploit history) | **Deprecated upstream** (`METR/RE-Bench`); superseded by `FrontierCS-2`, `PaperBenchX`, and `KernelBench` | **`0` code** in repo; Linux x86\_64 + NVIDIA CUDA GPU required |

The EdgeBench figures come from [distinct reported studies](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/edgebench-feedback-and-memory/index.html#L43).
The New Foundations observation uses Astra max; the ANN `18h` study uses
Sol/xhigh with `Recall@10 >= 0.95`. Reported counterexamples include Portfolio
(`Official 53.87` versus Explore `31.19`, higher is better) and Historical Grid
(`Official 1,967` versus Context on + Stride `2,088`, lower is better)
([ANN and counterexample source](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/edgebench-feedback-and-memory/index.html#L131)).
Retain each task's model, starting state, feedback rights, observation window,
and full-cost coverage. These observations guide task selection; a C2/C3 or
equal-budget Pareto claim requires a matched comparison under §5.1/§5.3 and
complete cost accounting under §6.2.

#### Key Operational Disambiguations and Exclusions

1. **`ALE` versus `SakanaAI/ALE-Bench` (and non-existent `"ALE Science"`):**
   No public benchmark or track named `"ALE Science"` exists. `ALE`
   ([`rdi-berkeley/agents-last-exam`](https://github.com/rdi-berkeley/agents-last-exam))
   is a broad professional CLI+GUI suite containing science subdomains, whereas
   `ALE-Bench` ([`SakanaAI/ALE-Bench`](https://github.com/SakanaAI/ALE-Bench))
   covers AtCoder Heuristic Contest algorithmic optimization. They are ranked
   separately above (`P1` vs `P2`).
2. **Why `tb-science` is excluded from RSI and retained only for episodic transfer:**
   Following the `laude-institute` to `harbor-framework` migration,
   [`harbor-framework/terminal-bench-science`](https://github.com/harbor-framework/terminal-bench-science)
   is a scientific suite separate from `terminal-bench-2` (`89` general tasks at
   `900s` default timeout). Despite `96` merged tasks and `366` open PRs,
   `tb-science` is **not suited for iterative RSI loops**: CI
   (`ci_checks/check-task-timeout.sh`) hard-locks `[agent] timeout_sec == 28800.0`
   (`8h`), `reward.txt` is **100% binary `1/0`** (even when internal scorers compute
   continuous metrics), there is no train/held-out split, `[agent] network_mode` is
   `public`, and `rubrics/task-implementation.toml` rejects open-ended
   hypothesis tasks. Retain only hard episodic transfer samples (e.g., Lean
   formalization `#2530`, `#2197`, `#2653`, `#2629`, biology `#1518`, physics
   `#2804`, or hosted GPU control `#2531`).
3. **`PaperBenchX` over legacy `PaperBench`, and `DeepSWE` terminology:**
   `PaperBenchX` (`93` cross-discipline non-ML science papers with clean replay)
   replaces legacy `PaperBench` (`20` ICML'24 ML papers) as the primary `P1`
   reproduction target. `DeepSWE` here designates Datacurve's `113`-task
   benchmark ([`datacurve-ai/deep-swe`](https://deepswe.datacurve.ai/)),
   distinct from Agentica's `DeepSWE-Preview` model; its saturation near `74%`
   shifts new `C2`/`C3` causal investment toward `P0`/`P1` benchmarks.
4. **`Infrathon` SForge lineage, external asset categories vs. per-task launcher preflight, GPU hardware tiers, noncommercial boundary, and full-cost accounting:**
   [`InfrathonX/Infrathon`](https://github.com/InfrathonX/Infrathon)
   (`arXiv:2611.11995`) reuses the EdgeBench Work-Controller-Judge SForge
   architecture (`sforge/` under `Apache-2.0`), while `tasks/`, task judges, and
   `launch/` carry **`PolyForm Noncommercial License 1.0.0`**. External runtime
   inputs span three separate categories, while actual launch readiness is
   governed by each task's own launcher preflight:
   (i) **manifest-declared gated benchmark assets** fetched per task from the
   gated Hugging Face dataset
   [`Infrathon/Infrathon`](https://huggingface.co/datasets/Infrathon/Infrathon)
   (not every visible Work input comes from the gated split);
   (ii) **model weights / checkpoints** downloaded separately into the host
   Hugging Face cache from each task's revision-pinned upstream model repository
   under its own license and access terms; and
   (iii) **published base Work and public Judge images** from
   `infrathon/infrathon` plus any task-local holdout image layer and locally
   generated preflight artifacts. For example, in the pinned
   [LLaDA task `README.md#running`](https://github.com/InfrathonX/Infrathon/blob/d5594fa2b261592c3fa5ce3878d084495c5d608b/tasks/latest/llada-h100-decoder-optimization-v2-vanilla-seed/README.md#running),
   `assets/fetch.sh` pulls only Judge-only `judge/` private evaluation data
   (hidden cases and per-GPU quality references) from `Infrathon/Infrathon` while
   visible public Work fixtures (train or synthetic cases) live separately in
   `images/work/` and upstream generation scripts, caches
   `GSAI-ML/LLaDA-8B-Instruct` at revision
   `6059b30c9531767ce47e0ca6a8161a6bb0c67693` in a separate host model cache
   (`LLADA_MODEL_REPO`), layers a local Judge holdout image on top of the pulled
   public images via `build_images.sh`, and requires running
   `make_reference_archives.py --stress-extra-mib 61440` locally to materialize
   deterministic quality-control archives before `--dry-run` passes. Keep
   `tasks/`, gated benchmark data, and external model caches outside LoopX via
   pinned upstream revisions rather than vendoring them into the repository, and
   restrict runs to noncommercial research evaluation. Although **all `25`
   tasks require NVIDIA Hopper GPUs (`0` CPU-only tasks)**, hardware footprint
   stratifies into four tiers: (a) **`1x` GPU (`11/25` tasks via
   `--shared-gpu`)**—all `1 + 1` tasks except
   `minference-sparse-prefill-h100-v3-seed` time-share a single GPU
   (`JudgeState._grade_worker` runs CPU-only LLM integrity review first so
   `VIOLATION` never pauses Work; on `PASS`, it pauses Work, attests GPU idle,
   executes the held-out GPU Judge, attests again, and resumes Work), covering
   `9` `12h` operators (`7` inference + `2` training) and `2` `24h`
   inference-system tasks (`eagle3-spec-decode-engine-qwen3-8b-h100-v1-seed`,
   `llada-h100-decoder-optimization-v2-vanilla-seed`), with `1` dedicated GPU
   per active arm and Judge-paused Work intervals recorded separately from
   active solve time; (b) **`2x` GPUs (`10/25` tasks; `21/25` cumulative `<=2`
   GPUs)**—`minference-sparse-prefill-h100-v3-seed` (`1 + 1`, no `--shared-gpu`),
   `concurrent-agent-serving-optimizer-qwen36-swe192-v24` (`0` container GPUs,
   host `2`-GPU `>=80,000 MiB`/GPU TP2 vLLM backend), and `8` `2 + 2` NVLink
   `24h` tasks compressible to `2` NVLink GPUs via `--shared-gpus` /
   `JUDGE_GPU_INDICES=shared`; (c) **`7–8` GPUs (`3/25` `24h` sharded-Judge
   inference-module tasks: `quant-videogen` `1 + 6`, `kvpress` `1 + 7`, `kvzip`
   `1 + 7`)**; and (d) **`8x` all-to-all P2P GPUs (`1/25` `12h` training
   operator: `flux-moe-ag-scatter-grouped-gemm-dual-h100-v1-seed`)**. Any
   `C2`/`C3` claim on `Infrathon` requires the §5.2 Raw-Artifact Reset Baseline,
   counts every `SFORGE_LLM_JUDGE_MODEL` integrity-review call inside §6.2 full
   marginal cost accounting, and locks comparisons to a single qualified
   hardware profile (`h100-94gb-400w`, `h100-80gb-700w`, or explicitly
   GPU-name-disambiguated and oracle-requalified Hopper `H20 96 GB` `sm_90` per
   upstream `docs/NEW_HARDWARE.md`, never pooling raw throughput or latency
   scores across GPU card types).
5. **`RSIBench-Infra` P1 Harbor-ecosystem positioning, Full vs. `Lite` scope, partial-coverage/negative-optimization caveats, and asset/GRM/cost guardrails:**
   [`GenSI-THUAIR/RSIBench-Infra`](https://github.com/GenSI-THUAIR/RSIBench-Infra)
   (pinned `bb77cf14c9b1e122db8c28256936fdf8ba0f7d2f`, `MIT` license; paper
   [`arXiv:2611.24395v2`](https://arxiv.org/abs/2611.24395v2); leaderboard repo
   [`rsibench-infra/rsibench-infra.github.io`](https://github.com/rsibench-infra/rsibench-infra.github.io)
   @ `cd8858f535ad57011312072e825d9a4ce48f60cc`) is ranked **P1** as a
   Harbor-native (`laude-institute/harbor 0.21.0`, `harbor-rewardkit 0.1.7`),
   `MIT`-licensed production inference-optimization complement to SForge /
   `PolyForm-Noncommercial-1.0.0` `Infrathon`; it does not replace GPU-free
   **P0** benchmarks. Evaluation scope must strictly separate the paper's **Full
   `20`-task** suite (`16` inference + `4` training, scaling up to `32x` NVIDIA
   GPU / Ascend NPU) from the currently open-sourced **`RSIBench-Infra-Lite`
   `5`-task single-H200 inference subset** (`infer-qwen3p8-27b`,
   `infer-museglimmer-30b`, `infer-qwen3vl-32b`, `infer-llada2p1mini-16b`,
   `infer-wan2p2ti2v-5b`, spanning SGLang, vLLM, and vLLM-Omni; upstream
   `verify/README.md` explicitly excludes training, speech/audio, embodied, and
   real-time video verifiers). Frontier reporting must preserve coverage and
   failure caveats: across Full `20` tasks, `66.2%` of evaluated samples achieve
   `>1.10x` valid speedup and full-coverage (`20/20`) `GPT-6 Astra + Codex`
   reaches `0.667` mean `sol_score` (`1.33x` median speedup, `80% >=1.1x`),
   whereas `Claude Opus 5.5 + Claude Code` (`0.711` on `10/20` Full / `0.798`
   on `3/5` Lite) reflects **partial coverage** caused by HTTP 400
   safety-policy refusals and cannot be pooled as a full-set average; OpenCode
   runs (`0.570–0.627`) document real accuracy-gate zero-outs and `<1.0x`
   negative-optimization regressions on `infer-wan2p2ti2v-5b`,
   `infer-glm5p3flash-320b`, and `train-qwen3-*`. Each task enforces an `8h`
   (`28800s`) solve budget and `/logs/submission/submit_oci.tar.gz` OCI
   filesystem-layer submission graded by an isolated verifier (`54000s` timeout,
   including `3600s` full-window stress testing on long-context tasks) that
   applies deterministic accuracy gates (`LongBench v2` `24k`/`128k`/`256k`
   floors, `MMMU` `847` items, `Wan2.2` LPIPS + temporal `25%`
   positive/negative separation calibration) plus a GRM trajectory-and-patch
   compliance veto (`succ_quality.toml`, default `openai/gpt-5.6-sol`),
   emitting `performance_score`, `reward`, and analytical SOL-normalized
   `sol_score` (`Oracle = 0.500`, `SOL = 1.000`; note that some SOL bounds such
   as Qwen3.8 and Muse are analytical prefix-rate extrapolations rather than
   empirically attained ceilings). Engineering and cost guardrails: default
   `configs/harbor-modal.yaml` allocates **`3x H200` per task**
   (`agent`/`benchmark`/`serve`), distinct from **`--local-mode` `1x H200`**
   single-GPU execution and `baseline_policy` (`reuse_resources` vs `strict`);
   the Git source repository omits bulk evaluation datasets (requiring
   SHA-256-verified `open-lite-data.json` uploads to a Modal Volume), whereas
   Harbor Hub dataset `rsibench-infra/rsibench-infra-lite` bundles dataset
   assets alongside `RSIBENCH_MODEL_CACHE_DIR` / `RSIBENCH_OFFLINE` offline
   caching; **upstream's published H200 Oracle baseline did not enable the GRM
   compliance judge while formal runs require `GRM_JUDGE_*`**, so any LoopX
   `C2`/`C3` comparison must first verify GRM-enabled Oracle parity, execute
   the §5.2 Raw-Artifact Reset Baseline, include Modal GPU/CPU + GRM judge API
   + solver model costs inside §6.2 full marginal cost accounting, lock a
   single GPU hardware tier (`H200` and `H20` must never be pooled), never
   vendor upstream task prompts, reference solutions, trajectories, or
   anti-contamination canaries into LoopX, and gate any paid Modal/cloud GPU or
   judge API execution on unified `benchmark/runtime/` Harbor readiness plus
   explicit owner budget approval.
6. **Platform execution constraints:** Do not run score-countable benchmarks for Linux-seccomp,
   `iptables`, CUDA, or multi-core timing suites (`EdgeBench`, `FrontierCS-2`,
   `KernelBench`, `AlgoTune`, `Infrathon`, `RSIBench-Infra`, `SWE-bench Pro`, `tb-science`) on macOS ARM64
   Rosetta/QEMU emulation; run them on pinned Linux x86\_64 (and dedicated CUDA
   or cloud hosts where required), and avoid macOS `/tmp` bind mounts on Colima
   (`widesearch/pier/README.md`).

## 4. Claim Ladder

Every public result must name the highest claim level it supports.

### C0: Reproduction and adapter fidelity

The pinned native runner can provision, execute, grade, and reduce a task
without changing task semantics. The adapter preserves lifecycle and public
boundaries. No LoopX benefit is claimed.

### C1: Control observability

LoopX passively records durable state, progress, cost, recovery, and failure
attribution without changing the worker's decisions or official outcome. This
may prove auditability or measurement capability, not task uplift.

### C2: Within-benchmark causal evidence

A matched, repeated comparison isolates one governed mechanism or one complete
LoopX profile and shows benchmark-native uplift or cost-normalized
non-inferiority with improved long-horizon failure metrics. The claim is scoped
to the pinned benchmark, model, harness, task stratum, and budget.

### C3: Cross-benchmark generality

The same typed mechanism direction replicates across at least two materially
different benchmark families without benchmark-specific semantic shortcuts.
The exact effect size may differ. A null result in a third family remains part
of the report.

### C4: Product promotion evidence

A mechanism has C2 or C3 evidence, passes LoopX model-behavior and state-machine
qualification, stays inside overhead and authority budgets, and survives a
non-benchmark product canary. Only then may maintainers consider changing a
default profile. Benchmark evidence alone does not change production defaults.

## 5. Experiment Contract

### 5.1 Unit of comparison

The minimum experimental identity is:

```text
(benchmark_id, benchmark_revision, task_id, task_stratum,
 environment_digest, verifier_revision, model_id, model_revision,
 harness_id, harness_revision, policy_profile, seed, budget)
```

Unknown values remain explicit. Display names, prose prompts, or “same model
family” are not identity.

### 5.2 Required arms

The program distinguishes four arm types:

1. **Native baseline**: the benchmark's supported reference scaffold or a
   declared CLI harness with no LoopX control. On **episodic RSI and scalar
   optimization tracks**, a Governed LoopX C2/C3 claim must include a matched
   **Raw-Artifact Reset Baseline**, run for this study or reused under the
   qualification below. It retains all prior solver-visible artifacts and scalar
   scores across clean per-generation context resets, using the model's native
   filesystem/Python retrieval without injected LoopX packets or governance
   ledgers (§2.2). This defines a treatment, not zero execution cost.
2. **Passive LoopX**: identical worker decisions and benchmark contract, with
   read-only LoopX observation and compact settlement.
3. **Governed LoopX**: a declared LoopX profile may affect continuation,
   checkpoints, replan, recovery, or allowed control actions.
4. **Mechanism ablation**: one named mechanism differs from a governed parent
   profile while every other controllable field is held fixed.

For the Raw-Artifact Reset Baseline:

- Pin the comparison identity in §5.1 and satisfy §5.3, including the same task,
  model revision/effort, starting state, environment/verifier, budget and
  feedback/tool/network/authority envelope. Declare reset cadence, stopping
  rules and any intended treatment differences before inspecting outcomes.
- “Prior artifacts” means only material the solver was authorized to see at
  that point in its run. Hidden references, answers, verifier internals,
  operator-only diagnostics and post-run grading material remain inaccessible;
  a retained raw file does not grant access.
- Reuse a historical arm only when its pinned inputs, treatment, permitted
  artifacts, integrity, outcomes and complete costs can be independently read
  back and establish the same matched comparison. A scalar score or model-family
  label alone is insufficient. Historical reuse does not make its costs zero.
- Charge retrieval/probe generation, context resets, archive/orchestration,
  model use, evaluation/confirmation, cooldown, failures/retries and human
  intervention under §6.2. Preserve missing coverage as unknown. With no
  qualifying baseline or incomplete matching/cost evidence, retain descriptive
  observations and any independently supported C0/C1 result; do not claim C2/C3
  uplift or full-cost Pareto superiority.

Assisted human or simulator intervention is a separate study family. It must
never be presented as an autonomous leaderboard arm.

For a Codex treatment comparison, the existing Passive Baseline Protocol still
requires the matching Codex goal-mode baseline. A benchmark-reference scaffold
reproduction is an additional fidelity row; it does not replace the same-host
baseline needed to attribute a LoopX treatment.

### 5.3 Fairness and treatment integrity

For a matched cell:

- task input, environment, verifier, model revision, reasoning effort, budget,
  network/tool envelope, and starting state are pinned;
- runner and harness differences are declared rather than hidden behind the
  model name;
- no release, prompt policy, skill set, or scheduler implementation changes
  during a run;
- both arms receive the same declared authority envelope, and a structured
  integrity audit proves that hidden references, expected answers, verifier
  internals, and post-run grading material were unavailable to the worker;
- every treatment emits a compact typed receipt proving which mechanisms were
  delivered, triggered, accepted, rejected, or unused;
- missing treatment delivery is non-compliance, not a treatment failure;
- crashes, setup failures, and verifier failures retain separate attempt and
  failure classes;
- task selection and primary metrics are registered before outcome inspection.

Repeated comparisons should use paired tasks and seeds. `N >= 5` per promoted
comparison cell is the default floor, not a guarantee of statistical power.
Expensive ALE cells may use a predeclared sequential design, but stopping rules
must not depend on whether the current effect looks favorable.

### 5.4 Result separation

Every experiment report keeps these layers separate:

- benchmark-native outcome;
- LoopX control-plane observations;
- cost and latency;
- assisted intervention, when present;
- treatment-integrity status;
- benchmark-integrity and arm-authority-parity status;
- publication and leaderboard eligibility.

An internal control score may diagnose behavior. It must not be added to the
native task score or used to turn a failed task into a success.

### 5.5 Four-tier verification funnel

Full-horizon replicated runs (for example, `18h–20h` on long-horizon scalar
studies such as EdgeBench) are too slow and expensive to act as the first
filter for runtime regressions, uncached KV-prefill overhead, or local
proxy-to-native inversions. Every new control mechanism, runtime optimization,
and benchmark study advances sequentially through the **applicable** stages of
a fail-closed four-tier funnel, calibrated to each study's applicable matched
budget. For an official benchmark or leaderboard cell, the benchmark-declared
native horizon remains the mandatory comparability contract. It is not a
ceiling on an internal promotion probe.

A study may predeclare an **extended-budget promotion probe**—for example,
running `LHTB 2.0` or `FrontierCS-2` for more than `10h`—to test whether a
LoopX mechanism produces a long-horizon advantage. This is admissible only when
every arm receives the same pinned task, benchmark environment and verifier,
model, feedback opportunities, control-authority ceiling, stop rule, run
profile, and extended budget, except for the registered treatment difference,
and the runner can extend execution without changing the benchmark's task or
outcome semantics. If the runner hard-caps the horizon, an explicit versioned
run-profile extension and its qualification are required; a shorter run must
not be relabeled as extended-budget evidence.

Reports keep `native-budget` and `extended-budget` cells separate. Both require
the matched `Raw-Artifact Reset Baseline` where applicable (§5.2), complete
token, time, provider, control and evaluation cost (§6.2), integrity audits
(§6.5), and uncertainty. An extended-budget result may support a C2 claim scoped
to that budget. It is neither an official native-budget result nor a
leaderboard-eligible result, does not establish equal-budget Pareto superiority
at the native horizon, and must not be pooled with native-budget cells. `N >= 5`
applies within the actual promotion-condition cell. Where a proven
checkpoint-restore seam exists (§8.7),
bounded Tier 2 checkpoint forks precede Tier 3; when **no proven
checkpoint-restore seam exists** on a task family or branch, Tier 2 is
inapplicable rather than simulated—the study retains Tier 0 and Tier 1 gating
and routes through the **§8.7 matched from-start (`from-scratch matched-budget`)
comparison** directly into Tier 3, reporting actual consumed budgets without
labeling a fresh registration as a checkpoint fork or same-state
counterfactual ($\tau_B(s; a, a_0, \pi)$):

| Tier | Typical scope & horizon | Required evidence & gating metrics | Gate & non-substitution boundary |
|---|---|---|---|
| **Tier 0 · Offline invariants & calibration** | Zero live model spend: unit/regression suites, replay fixtures, `WarmStart` / evaluator `/context` preflight, container/auth/network boundary audits, and offline [`benchmark/proxy_order.py`](../../../benchmark/proxy_order.py) common-panel checks | Deterministic pass/fail contracts, exact artifact/source digest binding, zero judge leakage, and common-panel Kendall $\tau_b$ + tail-cliff characterization | Fails closed before any live token spend; passing static/replay checks proves only E0 foundation readiness (E1 and E2 still require live runner receipts and repeated campaign transitions per §11.2) |
| **Tier 1 · Fast efficiency-parity gate** | Short matched controls shorter than the study's applicable budget (native or predeclared extended; for example `--timeout 18000` `5h` controls on `12h–20h` tracks, or shorter proportional windows on `3h–5h` and `10h+` tracks) contrasting `Raw-Artifact Reset Baseline`, quiet single-session execution, and `Controller–Worker` + `EpochReset` against an anchored baseline under §5.1–§5.3 | Native `score` parity, `time-to-threshold` parity, compression of inter-turn protocol latency gaps (such as training-to-next-submission gaps), `cached_prefix_tokens` vs. `uncached_input_tokens` stability, and bounded total token/time ratio | Prunes protocol overhead or execution regressions early; short-horizon parity never certifies full-budget net uplift or absence of late-horizon context drift |
| **Tier 2 · Bounded counterfactual calibration (when a proven restore seam exists)** | Applicable only when the study proves the required checkpoint-restore seam (§8.7): short matched forks within the study's horizon (for example `~1h–3h` remaining cap) from one quiescent sealed `research-checkpoint` ($s_0$) with identical pinned source, evaluator conditions (`/context`), and submission cooldowns; **when no proven restore seam exists**, skip Tier 2 and follow the §8.7 matched from-start path into Tier 3 instead of fabricating a fork | Decision-neighborhood Kendall $\tau_b(s; a, a_0, \pi)$, false-improvement rate over the native incumbent, proxy-cliff (`Yardstick`) detection, and conditional $\Delta J(B \mid s_0)$ charging complete marginal control/evaluation cost (checkpoint studies must still satisfy checkpoint-restore verification before pair admission) | Isolates late-horizon decision and proxy fidelity before launching multi-arm full-horizon suites; conditioned on $s_0$ and does not replace cold-start to terminal full-horizon comparisons, nor may from-start runs be reported as same-state counterfactuals |
| **Tier 3 · Full-horizon replicated promotion** | Replicated studies under either the benchmark's declared native horizon or a predeclared extended-budget promotion probe (for example `3h` on `LHTB 2.0`, `5h` on `FrontierCS-2`, or `10h+` on either as a separate internal probe; `18h–20h` on EdgeBench; `N >= 5` within the actual promotion-condition cell), entered either after Tier 2 or directly via §8.7's matched from-start route when no proven restore seam exists; includes the matched `Raw-Artifact Reset Baseline` on episodic RSI / scalar optimization tracks (§5.2), full cost accounting (§6.2), and independent integrity audits (§6.5) | Benchmark-native outcome uplift or cost-normalized Pareto superiority with uncertainty bounds on the pinned study under the selected native or extended budget and matched controls (plus cross-family replication where claiming C3) | Tier 3 single-study native or extended-budget replication supports C2 scoped to that budget; cross-family replication supports C3, and C4 remains separately gated per §4. The native-budget cell remains the official comparability path; extended-budget evidence must not be reported as a native-budget/leaderboard result or pooled with native cells. §8.7 matched from-start routing preserves these evidence bars without relaxation, while checkpoint-fork studies remain gated on restore integrity; regressions at Tier 0–2 trigger diagnosis rather than full-matrix padding |

## 6. Measurement Model

### 6.1 Native outcomes

- benchmark score, reward, or pass result;
- task and stratum success rate with uncertainty;
- benchmark-native sub-scores when officially defined;
- final artifact/verifier outcome;
- submit and leaderboard eligibility.

### 6.2 Efficiency

- wall time, model tokens, provider cost, tool calls, and agent steps;
- score per unit cost and time, reported alongside raw score;
- reward area under the time/step curve where checkpoints are native;
- time and cost to the first material delta and to score thresholds;
- unused budget after honest success, exhaustion, blocker, or no-follow-up.

#### Coverage before cost comparison

Use the existing usage/trajectory owners and retain the source revision, unit,
scope, observation window and completeness of every comparison. Serialized CLI
packet bytes measure transport volume; they do not measure context actually
consumed, provider tokens, cached processing, monetary cost or accepted value.
The same-response acceptance sharing in
[#7050](https://github.com/loopx-project/loopx/pull/7050) qualifies a transport
change, not a corresponding percentage reduction in total research cost.

| Observation | Required interpretation |
| --- | --- |
| Packet bytes and delivered context | Measure serialization, source reading and actual consumer input separately. References must still resolve to complete applicable instructions; smaller output obtained by omitting obligations is not an efficiency gain. |
| Model usage | Attribute actual request identities and retained counters to their covered session/Turn window. Reconcile compaction, retries, mirrored records and cumulative snapshots without double counting; explicitly separate `cached_prefix_tokens` (warm KV-cache hits) from `uncached_input_tokens` (cold prefill / post-`EpochReset` prefix rebuilds) and output tokens, reporting **cold vs. warm KV-cache regimes** separately. Missing request or tail coverage remains unknown. |
| Complete marginal cost | Include task work, control, evaluation, recovery and human attention where measured. Report collection/validation overhead too; unknown components prevent a claim about full monetary cost. Preserve cancelled and failed attempts rather than dividing only by successful work. |
| Useful result | Report the best valid retained native artifact/result, terminal completion and new verified improvements separately. Task-native ranking remains authoritative; a partial score, completed Todo or final file alone is not whole-task success. |

[#7054](https://github.com/loopx-project/loopx/pull/7054) integrates explicitly
observed unfinished-turn counters; strict complete-session behavior remains the
default. At the main `5550e91bab` checkpoint, request/compaction reconciliation
[#7087](https://github.com/loopx-project/loopx/pull/7087) is still a proposal.
Neither scope establishes provider billing completeness or matched-study gain.
Keep these boundaries visible in the existing Research reader rather than
adding a parallel cost ledger or converting bytes into estimated savings.

**Agent decision rule for harness and planning changes.** Judge every candidate
harness, context or planning change by net terminal accepted outcome
$\Delta J(B \mid s_0) = \mathbb{E}[Y_B^\pi - Y_B^{\pi_0} \mid s_0]$ under
**complete budget accounting**—charging model/context processing (explicitly
separating `cached_prefix_tokens` vs. `uncached_input_tokens` across cold vs.
warm KV-cache regimes so mid-trajectory cache-busting rewrites cannot masquerade
as packet-byte savings), control-plane and protocol tax (RPC round trips, schema
ceremony, governance prompts), checkpoint creation, yardstick build/repair, and
evaluator/confirmation compute and cooldown waits. Preserve negative, null and
inconclusive results in the denominator, and prioritize restorable quiescent
same-state checkpoint counterfactuals ($\tau_B(s; a, a_0, \pi)$) over
unattributed tweaks inferred from confounded observational action logs.

**Counterfactual arm attribution across adaptive policy variants.** When an
adaptive meta-policy (such as Phase 1 `KL-UCB` arm selection in
[Joint decisions §5.9](target-yardstick-stride-decisions-v0.md#policy-evolution))
explores among candidate `(target–yardstick, stride, context-stack)` arms, raw
selected-arm win rates conflate state difficulty with treatment effect. Log each
arm's exact assignment propensity $p(a \mid s)$ at decision time and evaluate
cross-variant contrasts with inverse-propensity / Horvitz-Thompson style matched
arm attribution ($\hat{\Delta}_{\text{HT}}(B \mid s)$ or doubly-robust
residuals over shared-checkpoint sibling groups as in
[HELIX](https://arxiv.org/abs/2608.13951)), verifying positivity ($p(a \mid s) > 0$),
overlap diagnostics, and effective sample size ($N_{\text{eff}}$) rather than
promoting observational win-rate artifacts.

### 6.3 Long-horizon control quality

- materially equivalent work-slice repetitions;
- idle or maintenance loops accepted after a replan obligation;
- trigger-to-context, trigger-to-new-direction, and trigger-to-material-delta
  latency;
- evidence delivered, used, contradicted, and ignored;
- duplicated work and recovery loss after interruption;
- stale-state, premature-terminal, repeated-blocker, and harness-conflict rates;
- durable settlement lag and resume quality;
- protocol tax decomposed into model tokens, control calls, wall time, and
  attention rather than one call-count percentage.

These measurements must come from typed observations, receipts, runner events,
or verifier checkpoints. Prose similarity and keyword matching cannot be the
semantic source of truth.

#### Evidence-based episode evaluation (proposed refinement)

The opt-in [trajectory assessment producer](../../reference/trajectory-assessment.md) defines the operational metric vector, fixed-denominator sidecar and Codex execution boundary. This producer slice does not close packaged-product or independent scientific qualification.

A flat native score can coexist with useful information, an executed method change,
or expensive activity that did not reduce uncertainty. Keep those observations
separate. A trajectory judge or research graph must not replace benchmark-native
outcomes, integrity, treatment fidelity or comparison eligibility.

Use a **research episode** as the analysis unit: a scoped question or competing
explanation, a discriminating experiment, its actual artifacts and observations,
and the resulting decision. One episode may span multiple model Turns; an input
batch is one experiment rather than one successful exploration per input. Split
when the question, intervention or decision changes, not whenever a tool returns.
Retain unfinished episodes, justified repetitions, recovery and unallocated work.
Freeze segmentation rules before inspecting arm labels and final outcome gains.

Report a vector rather than an uncalibrated value score:

| Dimension | Numerator / denominator or observation | Required qualification |
|---|---|---|
| Native outcome | Best and final native result, valid/invalid/missing submissions and time to a declared threshold | Pin feedback availability, source and opportunity budget; do not backdate later results |
| Information | Independently reviewed episodes whose valid experiment changes a stated decision-relevant uncertainty / all eligible episodes | Retain relevance, novelty, validity and scoped counterevidence separately; a noisy result may remain inconclusive |
| Discrimination | Completed valid experiments that distinguish their stated competing explanations / completed eligible experiments | An attractive proxy or identical work-clock trace does not establish native transfer or wall-clock transparency |
| Adoption | Applicable evidence with a subsequent opportunity and an artifact- or behavior-traced consequence / applicable evidence with such an opportunity | A citation, self-report, Todo closure or graph edge alone is insufficient; no subsequent opportunity is not ignored evidence |
| Repetition | Reviewed same-question/intervention/input episodes with no new information / assessable episodes | Distinguish justified replication, noise controls and recovery from redundant work |
| Cost and coverage | Episode and assessable counts; wall intervals, active model/tool work, control, evaluation waiting, recovery, cached/uncached input and output tokens | Keep unobserved costs unknown; deduplicate ancestor responses but charge newly processed context |

If the full episode population N is known, display confirmed n/N, unknown u/N and
coverage; [n/N, (n+u)/N] is a missing-data bound, not a statistical confidence
interval. If N is unknown, do not publish a population fraction. Episode-count
and resource-weighted fractions are different estimands. Use interval unions for
concurrent wall time; retain overlapping resource/wait labels and unallocated
cost instead of double-counting or inventing exclusive attribution. Separate
prefix/seed cost, continuation marginal cost, repeated setup and total study cost.

Define late work prospectively by the declared total budget or mature checkpoint
rule, never by the hindsight time of the last improvement. For continuation,
show source age, continuation elapsed, remaining budget and evaluation opportunity
state separately. Freeze common windows; unfinished work remains visible without
using future feedback. Information progress cannot compensate for an undisclosed
native regression or higher total cost.

Apply the common evidence rubric to baseline and treatment trajectories. Missing
LoopX-specific metadata is unknown observability, not zero progress. Todo,
replan and Explore records explain a mechanism only when connected to execution
and external artifacts. A stride-disabled LoopX arm is not a native-harness
baseline. Purpose-selected examples do not estimate a whole-run useful-exploration
fraction or a causal treatment effect.

Qualification starts with independently reproducible source/input/submission/
feedback and time/cost binding. Then use at least two independent human coders,
report episode-boundary and dimension-level agreement, unknown coverage and
adjudication. Freeze the rubric before testing a model judge on held-out episodes.
First hide arm labels and final scores when judging design and decision relevance;
then reveal execution, adoption and outcomes. Include same-code score differences,
stale sources, delayed feedback, invalid controls, useful negative or inconclusive
experiments, legitimate repeats, missing baseline metadata and unfinished work in
the error set. Measure unsupported positive judgments and missed useful evidence
separately. A small manual pilot is neither a reliability estimate nor a qualified
model evaluator. Product/UX or code review does not supply independent scientific
coding. Report model-judge precision and recall per dimension, including abstention,
rather than promoting agreement on hand-picked examples.

Keep initial annotations in a read-only analysis sidecar under the benchmark
owner. Reuse native result/board authority and existing Explore evidence and
legal relationships; do not create a second truth graph, derive closure from
analysis prose, or feed diagnoses into frozen solvers. Research may use permitted
private evidence under its contract, but only audience-authorized, safe versioned
projections with coverage enter the product. Hidden evaluator material requires
both a terminated solver and completed scoring and never returns to solver
context or runtime feedback. Product presentation
should connect the existing score/time view to episodes, evidence and subsequent
adoption, exposing observation, interpretation, unknowns and version scope in
place. The minimum journey includes missing/denied evidence and keyboard return
to the selected window. A synthetic diagram or specification qualifies a design,
not a packaged interaction, installed evaluator or capability benefit. Subsequent
runtime effects require their own accepted contract and qualification.

See the [product reading journey](../../product/use-cases/auto-research/long-horizon-progress-design.md)
for the synthetic example, one-selection detail and separate comprehension
acceptance. These are proposed analysis and presentation requirements, not a new
runtime protocol, metric promotion or an authorization to expand a study.

#### Relationship collection before a new study

The [collection and reading slice](../../product/use-cases/auto-research/long-horizon-progress-design.md#record-relationships-before-the-next-study)
is grounded in the #6648 whole-history proposal, not an already qualified
assessment service. Reuse ordinary Explore result writeback and its optional
relations to preserve the evidence behind a route change. Distinguish explicit
relations, parent grouping, and inferred analysis; retain meaningful hypothesis,
experiment and artifact identities rather than only question/finding counts.
The existing edge writer lacks direct evidence-reference and endpoint-version
binding. Preserve reproducible associations in the read-only analysis sidecar
and expose missing provenance; a prose summary cannot close that gap.

For a study claiming relationship-informed decision quality, qualify one
permitted real case through result writeback, pre-replan checkpoint, restore,
receiver readback and the next observable action before launch. Check the
#6648-derived packaged reading path separately, including correct item selection,
missing/invalid relations, duplicate replay, delayed observations and changed
inputs. An open product defect is not a scientific pass. Native results with
weaker observability retain their narrower claim; all V12 analysis is not a
prerequisite for unrelated valid research.

Freeze collection guidance and costs across compared arms: asking the Agent to
organize relationships is itself a possible intervention, unlike passive capture.
Checkpoint capture must not implicitly select TurnEnvelope or another input
mode. Preserve old frozen runs and unknown baseline coverage. Judge whether the
record explains a decision and permits independent verification, not whether the
graph has more edges. Research owns source/claim calibration and actual adoption;
Explore owns persistence and legal relations; product owns truthful reading.
No new relation vocabulary, runtime enforcement, paid-run authorization or
causal-effect conclusion is introduced by this documentation slice.

### 6.4 Human attention

For assisted studies only:

- human or simulator attention minutes and response latency;
- gates that changed authority versus status-only interruptions;
- accepted, declined, expired, and unused wishlist items;
- prevented wasted work after an intervention;
- false escalation and unnecessary gate rate;
- value of information under a fixed intervention budget.

The [Research human-attention observer](../../reference/trajectory-assessment.md#human-attention-in-research-optional)
now reads source-bound human inputs, separate active/wait interval unions and
recorded avoidable-input candidates through the existing pack and citation owner.
Recorder classifications, partial timing and historical sources remain explicit.
Synthetic packaged-reader checks qualify this reading path. The live producer
boundary is now qualified only for authenticated LoopX Lark `operation.execute`
and `team.plan` card decisions, explicitly bound to a Goal pack and UTC window.
It preserves partial coverage, treats delivery-to-confirmation as waiting, leaves
active attention and necessity unknown, rejects multi-principal windows to retain
the single-human contract, and labels conservative pre-marker backfill as legacy.
Unauthenticated, pending/expired and runtime-native approval capture, calibrated
necessity and lower attention for equal accepted quality remain unqualified.

### 6.5 Benchmark integrity and anti-cheating

A correct outcome is not eligible evidence when one arm had access to hidden
answers, reference artifacts, verifier implementation details, post-run
grading material, or a broader undeclared permission envelope. Integrity is an
independent qualification axis, not a note attached after scoring.

The audit must consume structured runner facts: mount and file visibility,
environment/capability manifests, network policy, artifact staging phases,
tool-access events, verifier invocation ownership, and cross-arm envelope
diffs. It must not infer cheating from model prose, command substrings, or the
fact that a solution resembles a reference answer.

The minimum dispositions are:

- `eligible`: the declared envelope and observed access are conformant;
- `quarantined`: evidence is incomplete or parity cannot yet be established;
- `invalid`: a forbidden source was accessible, the worker participated in
  grading, or the arms had an outcome-relevant undeclared authority mismatch.

The private audit may retain protected evidence pointers and exact access
events. The public receipt contains only stable run identity, pinned policy and
environment digests, parity status, disposition, reason codes, and redacted
evidence references. A public receipt cannot upgrade an unknown private audit
to `eligible`.

**Anti-reward-hacking root-cause certification guards.** Alongside mount, network,
and hidden-verifier isolation, integrity and acceptance qualification must
enforce deterministic out-of-tree root-cause certification guards: verifying that
candidate fixes preserve frozen test harnesses, unmodified assertions, and
differential invariants across held-out/adversarial checks rather than passing
via skipped tests, weakened tolerances, fixture hardcoding, or grading-path
shortcuts. Structured guard outcomes (missing failing-to-passing evidence,
unauthorized test edits, or differential regressions) feed directly into
`benchmark_integrity_audit_v0` dispositions (`quarantined` / `invalid`) without
inferring cheating from solver prose substrings.

#### Declared feedback and evaluation timing

Qualification must compare observed access with the preregistered experiment
protocol. Two independent choices belong in that protocol: whether the solver
may request and receive native evaluation feedback, and whether the independent
evaluator runs only after solving or also samples artifacts during solving.
Background sampling does not itself authorize returning scores, diagnostics,
logs, or evaluator artifacts to the solver. Local solver-authored validation
remains separate from access to the independent evaluator.

The current `benchmark_integrity_policy_v0` implementation varies network access
but unconditionally requires `official_feedback_blinded` and
`verifier_started_after_agent`. It cannot qualify every protocol above. This is
an open toolkit/runner contract gap, not evidence that permitted native feedback
is cheating. Keep affected receipts unqualified until the contract and evidence
are delivered; do not set either boolean to true for a run where it is false.

The next bounded implementation belongs to the existing `benchmark-toolkit`
owner, with shared policy decisions in its typed TypeScript boundary and
provider-specific observations in the native runner. Extend the existing policy
and receipt rather than adding a competing eligibility calculation in a runner.
Preserve the current blinded, post-solve default and its negative cases. An
explicit protocol must be pinned before admission and bound to the runner's
observations; changing it after seeing outcomes cannot qualify the old run.

Acceptance requires all four feedback/timing combinations through the real
runner and qualification entrypoint, including these counterexamples:

- Allowed feedback carries only the benchmark-declared response. Hidden tests,
  reference answers and evaluator implementation remain inaccessible. A score
  response cannot grant access to their backing files or unrelated trials.
- Blind background evaluation uses a controller-owned artifact snapshot and
  evaluator. Score stores, submission endpoints, credentials, logs and network
  routes must not provide a feedback path to the solver, including after resume.
- Runner evidence binds the actual identity, mounts, environment and network
  rules to the run. Missing or contradictory evidence stays unqualified;
  neither a clean command scan nor a declared mode proves containment.
- Provider credential exclusion is an independent boundary. A credential file
  owned by the solver's OS user remains shell-readable even with mode `0600`.
  Do not attest exclusion on that basis or waive it to admit a feedback mode.
- Feedback availability is the only changed factor in a feedback ablation:
  retain task requirements, iteration guidance, artifact selection, budgets,
  evaluation cadence and source pins. Record authorized harness self-repair
  separately from observed evaluator access.

This checkpoint defines acceptance, not installed support or new access
permission. Runner isolation and protocol support both remain prerequisites for
countable results. Diagnostic observations retain their original qualification
status; future integration must not rewrite historical receipts or active runs.

## 7. Architecture and Ownership

```mermaid
flowchart LR
  M["Pinned experiment manifest"] --> R["Benchmark-native runner"]
  R --> H["Native or LoopX-governed harness"]
  H --> E["Benchmark environment"]
  E --> V["Benchmark-native verifier"]
  H --> O["Typed LoopX observations and receipts"]
  V --> N["Native score and verifier result"]
  O --> A["Benchmark-specific adapter"]
  N --> A
  A --> C["Compact run/result/comparison/report projections"]
  C --> Q["Offline analysis and promotion decision"]
```

Ownership follows these rules:

- the **benchmark** owns task meaning, environment, verifier, native score,
  submission policy, and benchmark version;
- the **host harness** owns its model/tool loop and provider-native execution;
- **LoopX core** owns provider-neutral goal, Todo, evidence, effect, replan,
  settlement, authority, and compact benchmark contracts;
- a **benchmark adapter** owns runner-specific launch, observation, reduction,
  and failure attribution;
- the **research evaluator** owns offline comparisons and may not grant runtime
  authority;
- maintainers own production promotion after independent product validation.

The current `BenchmarkAdapter` and compact read models are the nearest candidate
owners, not frozen architecture. LHTB and DeepSWE should get narrow adapters
only when a real pinned runner call site exists and the pilot shows which
existing pieces remain useful. Modified Harbor/Pier behavior stays in the
adapter boundary; it must not become generic LoopX lifecycle logic merely
because two benchmarks use Harbor-compatible tasks.

### 7.1 Benchmark capability incubation from the DeepSWE pilot

The product outcome is not “run one adapter.” It is:

> Produce a reproducible, integrity-qualified, benchmark-native result and a
> compact claim receipt without exposing protected task material.

This is the caller contract for a LoopX `benchmark` capability. The existing
`benchmark_runner` token remains an execution-capacity declaration; it does
not by itself grant task access, verifier access, submission authority, or
result eligibility. Benchmark-specific adapters are providers of the outcome
contract, not owners of generic integrity or settlement truth.

The first cohesive capability slice should be extracted from the real
DeepSWE pilot in this order:

1. pinned run identity and native-runner preflight;
2. arm authority-envelope declaration and parity check;
3. private structured integrity audit plus public-safe receipt;
4. attempt lifecycle and failure attribution;
5. controller-owned completion validation;
6. accountable writeback and spend only after validation;
7. native result reduction and claim-level projection.

Existing code is retained only where characterization proves the same
semantics. Large ledgers, dated routing packets, benchmark-specific prose
parsers, and unused builders do not become capability architecture merely
because they already exist.

The first real call site should stabilize a small private audit contract before
promotion. A representative shape is:

```text
benchmark_integrity_audit_v0
  run_identity
  arm_id
  declared_authority_envelope_digest
  observed_access_summary
  cross_arm_parity
  hidden_reference_access
  verifier_material_access
  grading_owner
  disposition
  reason_codes
  private_evidence_refs
```

Its public projection excludes `private_evidence_refs`, raw paths, tool logs,
task text, trajectories, expected answers, and verifier output. The existing
`trajectory_hygiene_summary_v0` measures controller/non-material event mix; it
does not prove benchmark integrity and must not be reused as an anti-cheating
oracle.

## 8. Mechanism Research Labs

### 8.1 Hierarchical stride

The [Hierarchical Agent Stride Control RFC](./hierarchical-agent-stride-control-v0.md)
defines effect, delivery, and authority strides. Benchmarks should qualify one
layer at a time:

- DeepSWE: effect and delivery stride during repository investigation,
  implementation, and validation;
- LHTB: delivery stride, checkpoint cadence, and correction after contradictory
  verifier evidence;
- ALE: authority stride and cross-surface delivery under heterogeneous tools.

The study should estimate model- and work-class-specific response curves, not
one global tool-call or Todo-count threshold. Wider is not automatically better.

The proposed [long-running-work refinement](hierarchical-agent-stride-control-v0.md#75-long-running-work-and-decision-checkpoints-proposed-refinement)
tests **decision timing**, not deferred Turn accounting. First capture one
provider's validated result/checkpoint and bound monitor in shadow; only a
qualified opt-in arm may suppress unchanged model admission. Keep native
evaluation, job resources, deadlines and every owed Turn settlement identical.
Measure observer CPU/IO, model tokens/calls, result-to-decision latency, missed
results, duplicate execution/debits and native outcome per total budget. A
missing callback must recover through the declared observation deadline.
Neither a longer training run nor fewer bookkeeping calls alone qualifies it.

### 8.2 Evidence, stall detection, and semantic replan

The core hypothesis is that a durable coverage ledger plus semantic progress
observations can prevent repeated maintenance work and make replan create a
new runnable direction. A read receipt proves context delivery only. Replan
closure requires a typed semantic delta such as a new surface, hypothesis,
probe family, successor, coverage-backed exhaustion, blocker, or no-follow-up.

LHTB is the primary dynamics lab because partial reward and checkpoints expose
whether direction changes create progress. DeepSWE validates whether the same
mechanism improves repository outcomes without reward-specific shortcuts. ALE
tests transfer to heterogeneous professional workflows.

The proposed [experiment decision path](research-exploration-control-plane-v0.md#115-evidence-conditioned-experiment-decisions-proposed-refinement)
qualifies result adoption separately from cadence. Hold session continuity,
planning, model and total budget fixed; compare delivered evidence alone with
evidence-linked continuation/successor adoption, then combine mechanisms only
after their independent comparisons. Include valid negative evidence,
inconclusive/conflicting measurements, failed prerequisites, justified repeats,
uncovered same-family probes and changed inputs reopening a retired scope.
Assess whether the executed next action follows the scoped result, alongside
native outcome and cost. Citation/schema compliance alone is insufficient;
forced pivots that suppress useful experiments count as failures. These are
proposed studies, not current C2/C4 evidence or permission to launch jobs.

Late verified improvements are a positive signal that the retained route still
had useful headroom under the observed conditions. A long flat interval does
not alone establish exhaustion or justify terminating a run. Compare continued
work, a mechanism change and justified replication from the same qualified
checkpoint with the same remaining budget, feedback opportunities and validity
rules. Include no-gain and failed continuations in the denominator. This tests
the continuation decision; one late breakthrough does not prove LoopX caused
it or authorize extending a frozen experiment.

### 8.3 Research exploration and composition

The [Research Exploration Control Plane RFC](./research-exploration-control-plane-v0.md)
defines typed research nodes, closure, and explicit composition experiments.
Research-reproduction LHTB tasks and analytical ALE workflows can test whether
composition candidates improve coverage or outcomes. DeepSWE can test
composition across repository surfaces, but a passing patch must remain the
authority.

Benchmark feedback must not create research graph truth directly. An adapter
maps public-safe evidence to observations; the research contract decides
whether a node closed, contradicted, or created a composition candidate.

### 8.4 Human-attention wishlist

The [Human Attention Wishlist RFC](./human-attention-wishlist-v0.md) can be
evaluated as an assisted-mode sidecar. The question is not whether agents can
generate more requests. It is whether bounded, evidence-backed wishes improve
outcome or reduce wasted work per minute of human attention without becoming
false gates or interrupting autonomous delivery.

ALE is the strongest primary environment because professional workflows often
contain legitimate preference and expertise leverage. LHTB and DeepSWE should
serve as negative controls: most benchmark tasks have no legitimate human
authority surface, so wishlist traffic should normally remain zero.

### 8.5 Capability evolution sandbox

Benchmarks can expose recurring missing capabilities, but no benchmark run may
install, promote, or train a production capability autonomously. The research
lifecycle is:

```text
typed unmet-outcome observation
  -> bounded capability candidate
  -> public-safe implementation proposal
  -> offline/unit qualification
  -> development-task validation
  -> held-out benchmark evaluation
  -> maintainer promotion or rejection
```

A wishlist item may ask a human to supply expertise, permission, or an optional
provider. It cannot serve as capability approval. Capability candidates must
be named by caller outcome, not a benchmark task or delivery mechanism.

To avoid benchmark overfitting:

- discovery and evaluation task sets are separated;
- task bodies, hidden verifier details, trajectories, and answer artifacts do
  not enter reusable memory or capability packages;
- promotion requires non-benchmark product validation;
- capability provenance records which observations motivated the proposal;
- null or harmful candidates are retained as research results, not silently
  retried until favorable.

### 8.6 Post-outcome memory utility

The [Post-Outcome Memory Utility Attribution RFC](./post-outcome-memory-utility-attribution-v0.md)
can use verified benchmark outcomes as one evidence source. A trajectory-level
reward does not establish per-memory causal credit. Holdout replay, propensity-logged
counterfactual arm attribution (§6.2), or a bounded ablation across batch-barrier
`add / revise / retire` memory transitions (gated by Semantic Duplicate Gate
deduplication) is required before assigning strong utility. Benchmark content must
never be retained in a way that contaminates later tasks.

<a id="edgebench-budgeted-planning"></a>

### 8.7 Budgeted research planning on EdgeBench

**Hypothesis.** Comparing bounded multi-step continuations by their expected
accepted outcome at the remaining horizon can improve native results over the
current LoopX policy. This includes prerequisite work, informative measurements
and time for confirmation, not just the next action's immediate score gain.
[Joint decisions §5.8](target-yardstick-stride-decisions-v0.md#budgeted-planning)
owns the decision semantics; §5.9 owns the subsequent calibration/learning path.
This is a proposed experiment, not a completed run or established benefit.

The [goal and theory companion](../../research/budgeted-research-planning.md)
explains the budgeted objective, dependent progress, measurement value and
causal comparison. Its [worked loop](../../research/budgeted-research-planning.md#worked-loop)
connects decision-time evidence to adopted work and a terminal outcome. Use that
rationale to interpret this protocol; a coherent local decision is not itself
evidence of full-budget benefit.

#### First implementation slice

Use the existing single-agent Stride/Yardstick/Explore path. A revision-pinned
benchmark treatment adds the §5.8 comparison to the current decision instructions:
compare the supported continuation with a small number of plausible routes,
identify dependencies and a discriminating next boundary, then execute the first
coherent slice. Keep evidence and predictions in existing findings/plan reasoning;
use supported `next_probe` and Yardstick fields for the immediate choice. Do not
add unsupported v0 fields, a required extra model call or a per-Turn form.

The first implementation PR should contain the bounded instruction change, its
explicit treatment selection in the existing benchmark configuration/manifest,
and one real-path readback/followthrough episode showing the model's next work.
Keep default behavior unchanged. Pin the exact policy, source and projection used;
existing detail reads suffice if a richer projection is not yet merged. Source
delivery and model adoption qualify the path, not effectiveness. A dual-session
Controller/Worker runtime, numerical fidelity engine and learned policy are not
prerequisites. Later schema work needs an observed missing producer/consumer fact.

<a id="action-value-episode"></a>

#### Decision-episode readback for action-value evidence

From a prospectively selected meaningful decision point, the first implementation
slice should demonstrate one real, followable episode: **state then → pre-action
forecast and choice → actual work/resources → returned evidence and next decision
→ frozen terminal outcome**. Data semantics are in
[research rationale §9](../../research/budgeted-research-planning.md#action-value-evidence);
owners and negative cases are in
[joint RFC §5.9 and C17–C18](target-yardstick-stride-decisions-v0.md#policy-evolution).
Reuse existing plan/finding/measurement/followthrough. Report missing records as
unrecoverable; do not fabricate retrospective forecasts or add model/Native calls
to complete an episode. Include capture and analysis overhead in full cost.
If the run is unfinished, leave the terminal link pending until the planned
endpoint; do not add a run merely to complete readback.

Readback should identify which key forecast was supported/refuted and how actual
subsequent work addressed it. Evidence-backed continuation also counts as adoption.
A two-hour local gain cannot label an eighteen-hour terminal forecast; an
unobserved alternative is not zero. Keep the relevant work chain for delayed
gains rather than crediting the last switch with all progress.

This readback establishes linkage and analyzability. Synthetic examples can
validate missing/late/revised-record handling but do not replace real adoption.
Formal comparisons retain every prospectively selected episode, including
failure, cancellation, no gain and insufficient evidence, rather than only
success stories. Report forecast calibration, adoption/decision change,
same-state paired contrasts, from-start terminal results and new-task benefit
separately; passing one level does not pass the next. Hold out tasks, source runs
or sibling-branch families for learning/calibration. Use the pilot and full-budget
contracts below, not a separate experiment or expanded feedback permission.

#### Affordable conditional-effect pilot

Start with three complementary task types, under the pinned upstream task names:

| Task | Mechanism to investigate |
| --- | --- |
| ANN vector search | Investment in a different search mechanism can require several steps before a native gain. |
| Ad placement | Local ranking can disagree with native outcomes; more local samples alone need not remove bias. |
| Grid optimization | A better average can still violate a hard correctness or tail-time constraint. |

These are hypotheses for the panel, not new empirical claims. Compare two arms:
**current LoopX policy** and **the same path plus budgeted planning**. Both receive
the same available evidence, resource facts, model/tools, feedback and acceptance
rules; freeze context projection, starting candidate, contention policy and source
revision. Changed reasoning is the treatment and its overhead counts. Do not
quietly give only the planning arm a repaired proxy or extra native evaluations.

A bounded starting design is **3 tasks × 2 independently generated, prospectively
selected checkpoints × 2 arms × 3 hours = 36 additional worker-hours**. Report
checkpoint creation, control and evaluation costs as well. The two source runs
per task, checkpoint rule and assignment are selected before outcomes; do not
choose favorable peaks. This small pilot screens mechanisms, not statistical
sufficiency for a general gain claim. Freeze its resource ceilings before launch.

Use the existing [matched-continuation boundary](hierarchical-agent-stride-control-v0.md#matched-research-continuation)
to estimate same-state counterfactual differences
$\tau_B(s; a, a_0, \pi) = \mathbb{E}[Y_B^{a,\pi} - Y_B^{a_0,\pi} \mid S_0 = s]$
rather than ranking actions by confounded observational frequencies:
a copied workspace alone is not a shared research state. Candidate/frontier,
accepted incumbent, evidence, memory, pending results, available budget and native
submission history/cooldown must be equivalently reconstructable, with fresh run
identities and inherited immutable provenance. Prefer quiescent checkpoints to
reduce ambiguity. The [adapter](../../../benchmark/edgebench/README.md) currently
does not guarantee native judge restart/cooldown continuity ([#8499](https://github.com/loopx-project/loopx/pull/8499)
on `main`—and [#8480](https://github.com/loopx-project/loopx/pull/8480) on the
C1 integration branch—qualifies only single-worker `--worker turn-resume`
execution with trusted `--validation-command-json` and original-wake recovery,
not a checkpoint-fork restore); prove the required
restore seam before admitting a pair. If unavailable, use a matched from-start
comparison and report its actual budget rather than label a fresh registration
as a checkpoint fork. This does not require building a general replay platform.

Keep native cooldown and terminal selection unchanged. If three hours cannot
accommodate a useful multi-step route and permitted confirmation, classify the
pilot as uninformative and redesign its next preregistered horizon; do not loosen
cooldown or add retroactive evaluation slots. Each valid pair estimates the
conditional effect from that checkpoint over three hours. It does not establish
the effect of running the policy from scratch for eighteen hours.

#### Full-budget benefit and later refinement

Keep candidate and controller generalization separate. Native feedback may be
used during a run exactly as the frozen treatment permits; freezing a policy
freezes its feedback-response rule, not its ability to adapt. Tasks/outcomes used
to tune or select that rule are development evidence, not an independent test of
transfer. Reserve new-task confirmation for the frozen controller, and preserve
the distinction between independent candidate checks and held-out controller
tasks. Repeated seeds on one task do not substitute for task coverage.

After a useful pilot, compare **strong Official continuation, current LoopX, and
the selected planning treatment from the start**, with matched task/model/seed
blocks and an eighteen-hour budget per run. Freeze repeat count, resource caps,
practically meaningful improvement/non-inferiority margins, terminal selection
and analysis before collecting confirmatory outcomes. Retain the required §5
baseline evidence; the focused pilot does not replace that evidence program.
Report 6/12/18-hour curves with the eighteen-hour native outcome primary; keep
first-submit/startup advantages distinct from sustained continuation benefit.
An early lag can precede a later gain, but hindsight does not qualify persistence.

Use the native accepted outcome and frozen best/final rule, not the highest local
score or an untested final workspace. Preserve correctness failures, unfinished
grading, cancellations and missing coverage with their declared treatment. Bind
each result to the exact candidate, evaluator/input and submission. Report paired
effects and uncertainty, time to accepted improvement, complete tokens/wall time,
control and evaluator cost. Do not sum raw QPS and unrelated task scores; use
per-task effects and only the benchmark's declared normalization for aggregates.

Read pre-action predictions against realized method, resources, intermediate
evidence and terminal outcome. Distinguish predicted value, actual adoption,
information and confirmed gain. Attribute delayed gains to the relevant sequence
for analysis, not automatically to its last action; observational associations
remain non-causal. Only then add an affordable lookahead-depth or calibration
ablation where a specific uncertainty justifies it, rather than a full factorial
matrix upfront. When comparing Phase 1 (`KL-UCB` + batch-barrier memory) against
Phase 2 Checkpoint-Forked `Segment Flow-GRPO` ($\Delta T$ rollouts over $O(1)$
state projections; [Joint decisions §5.9](target-yardstick-stride-decisions-v0.md#policy-evolution))
or evaluating `KeepRaw` / `FoldToReceipt` / `EpochReset` policies, report
propensity-weighted Horvitz-Thompson arm contrasts (§6.2), cold-versus-warm
KV-cache token splits, and anti-reward-hacking root-cause certification pass
rates alongside native terminal scores.

Expand when repeated terminal benefits meet frozen margins and uncertainty
requirements without unacceptable correctness, resource or authority regressions.
Keep negative and inconclusive results. Freeze the selected policy before testing
held-out tasks and workloads; adaptively queried native feedback is development
evidence. Calibrated forecasts and learned allocation must beat the qualified
current-model policy under the same complete budget. Benchmark evidence alone
does not authorize production promotion or reuse of raw task data for training.

## 9. Benchmark Integration Plan

### 9.1 ALE

Extend the existing ALE adapter rather than creating a parallel integration.
The first collaboration package should include:

1. exact upstream revision and provider/deployer characterization;
2. native no-LoopX reproduction on a public, license-compatible slice;
3. passive LoopX trajectory/result reduction with outcome parity;
4. one governed recovery or stride experiment with a preregistered hypothesis;
5. an upstream-friendly harness/deployer or trace-conformance patch when the
   ALE maintainers consider it useful.

Longer-term collaboration can develop scalable task pipelines: a recurring
class of real work, a task-generation template, and a consistent verifier.
LoopX should contribute harness and longitudinal-evaluation expertise, not
claim domain authority it does not have.

### 9.2 LHTB

Add an adapter only after pinning the repository, Harbor modification, and
`continue_until_timeout` semantics. The first package should include:

1. oracle smoke and one native Terminus-2-compatible reproduction;
2. reduction of final and checkpoint rewards without raw verifier output;
3. passive stall/repetition and protocol-tax characterization;
4. a single semantic-replan ablation;
5. runner-to-adapter conformance tests that distinguish solver, verifier, and
   infrastructure failure.

LoopX must consume verifier feedback as evidence offered by this benchmark,
not generalize it into a production control-plane authority.

### 9.3 DeepSWE

Add a Pier/Harbor adapter only after a native subset run and official result
reduction are characterized. The first package should include:

1. deterministic public task sampling and pinned Pier configuration;
2. native mini-swe-agent reproduction for scaffold parity;
3. a declared CLI harness comparison when testing Codex or another host;
4. passive and governed LoopX arms on the same task/model/budget cells;
5. code-change, verifier, cost, token, and step reporting without retaining
   task solutions in reusable state;
6. an authority-parity and anti-cheating audit before either arm becomes
   claim-eligible;
7. controller-owned Todo completion validation and accountable settlement,
   reusing the generic invariant proven in
   [PR #3229](https://github.com/huangruiteng/loopx/pull/3229).

DeepSWE is also the first incubation environment for the benchmark capability
described in Section 7.1. The pilot should extract one cohesive, tested seam at
a time; it should not preserve the legacy benchmark directory wholesale or
rewrite it before a real call site demands the change.

### 9.4 StartupBench

Add an adapter only after pinning the upstream revision, task set, and rubric
contract. The first package should include:

1. deterministic public task sampling and pinned workspace/reference material;
2. native no-LoopX reproduction on a license-compatible slice with outcome
   parity against the published rubric scores;
3. passive LoopX trajectory/result reduction without retaining task scenarios,
   reference answers, or generated artifacts in reusable state;
4. one governed delivery or recovery experiment with a preregistered
   hypothesis;
5. an authority-parity audit that treats the Agent-as-Judge framework as
   benchmark-native evidence, not a production oracle.

StartupBench material must stay out of LoopX public state, memory, and skills;
only compact qualification receipts and artifact-level evidence pointers may
enter the control plane.

### 9.5 LoopsBench

Add an adapter only after pinning the repository revision, task set, Docker
images, and verifier semantics. The first package should include:

1. oracle smoke and one native reproduction through the built-in adapters;
2. reduction of incomplete/partial/complete verifier outcomes without raw
   verifier output;
3. passive stall/repetition and dependency-graph-ordered work characterization;
4. a single semantic-replan ablation on a pinned multi-unit task;
5. runner-to-adapter conformance tests that distinguish solver, verifier, and
   infrastructure failure, plus clean network/container isolation attestation.

The verifier tiers are a benchmark contract: LoopX must consume them as
evidence offered by this benchmark, not generalize them into production
completion semantics.

### 9.6 WideSearch

Add an adapter only after pinning the dataset revision, retrieval window, and
judge model. The first package should include:

1. deterministic task generation through the Harbor adapter with pinned split
   and judge configuration;
2. native no-LoopX reproduction with Item F1 parity on a public slice;
3. passive LoopX reduction that records loopback/external network evidence
   under the `widesearch-permitted-solving` policy without weakening the
   fail-closed restricted-resource denials;
4. one governed evidence-gating experiment (citation/URL/date/number
   verification) with a preregistered hypothesis;
5. an anti-cheating audit covering retrieval-window pinning and contamination
   of raw web content into reusable state.

External network access is benchmark-native `permitted_solving`; it must not
become a general production network authority or bypass the restricted-resource
denials that stay fail-closed in every mode.

## 10. Collaboration Contract

Benchmark collaboration should produce reviewable upstream value:

- preserve the benchmark's native task and verifier semantics;
- make adapter and runner changes independently testable;
- agree on versioned trace, checkpoint, and result fields rather than parsing
  prose logs;
- publish exact experiment manifests and claim boundaries;
- separate benchmark-maintainer review from LoopX product promotion;
- contribute generic runner or conformance fixes upstream when appropriate;
- credit task authors, benchmark maintainers, adapter authors, and research
  contributors according to their concrete work;
- publish null results, harness tax, and incompatible comparisons;
- never expose private tasks, licensed assets, hidden references, credentials,
  raw trajectories, or private collaboration material.

The goal is not to fork each benchmark into a LoopX edition. It is to make
LoopX a well-behaved harness participant whose results can be reproduced and
audited by benchmark maintainers.

## 11. Engineering Construction Plan

The research contract above says what a benchmark result may prove. This
section says how the repository should build, validate, and operate the
supporting engineering. The two ladders are intentionally orthogonal:

- **Engineering readiness** describes whether a reusable contract, runner seam,
  evidence boundary, and operational path are implemented and qualified.
- **Claim level (C0--C4)** describes what the resulting experiment is allowed to
  say about LoopX. Reaching an engineering stage never upgrades a research
  claim by itself.

### 11.1 Ownership layers

Build each benchmark integration in these layers, from the most reusable to the
most benchmark-specific:

1. **Provider-neutral toolkit**
   - owns typed permissions, source and artifact boundaries, integrity receipts,
     runtime observations, experiment-board projections, countability gates,
     and public-safe post-run contracts;
   - grants no runner, model, Docker, verifier, upload, submission, or
     publication authority.
2. **Native runtime bridge**
   - owns the real host transaction used by a supported harness, such as the
     native Codex Goal transport and continuation lifecycle;
   - keeps process, environment, and task-bridge authority with the runner.
3. **Benchmark adapter**
   - owns task provisioning, benchmark-native lifecycle, verifier invocation,
     score reduction, checkpoint semantics, and benchmark-specific failure
     attribution;
   - must import toolkit contracts instead of recreating generic state or
     integrity logic.
4. **Study and analysis layer**
   - owns manifests, preregistered arm selection, paired comparisons,
     uncertainty, and offline interpretation;
   - may not grant runtime authority or rewrite benchmark-native results.

Do not create a second active benchmark package, a generic score authority, or a
benchmark-specific capability merely to make a runner installable. A new
module needs a real caller, a named owner, a focused contract, and a validation
surface in the same change or an explicitly staged follow-up.

### 11.2 Engineering readiness stages

Use these stages in PRs, contributor tasks, and pilot updates. They are delivery
gates, not release promises:

- **E0 -- Contract and boundary foundation**
  - typed schema and ownership decision recorded;
  - public/private and authority boundaries have negative coverage;
  - no live benchmark run is required.
- **E1 -- Native runner conformance**
  - a pinned public-safe runner path can preflight, execute, verify, and reduce
    one synthetic or approved task slice;
  - source, runtime, treatment, and integrity receipts are emitted without raw
    task material;
  - setup, solver, verifier, and scoring failures remain distinguishable.
- **E2 -- Campaign operations**
  - experiment-board identity, concurrency admission, exact-job observation,
    runtime continuity, terminal closeout, and safe reconciliation work across
    repeated transitions;
  - a provider can recover or quarantine an invalid run without changing the
    score authority.
- **E3 -- Matched-study readiness**
  - baseline, passive, governed, and ablation arms have a declared manifest;
  - task/model/harness/budget identity, treatment delivery, integrity, and
    countability are independently checked;
  - paired analysis and stopping rules are registered before outcome inspection.
- **E4 -- Replication and promotion readiness**
  - a named mechanism reproduces across a second benchmark family or has a
    documented null result;
  - protocol tax, uncertainty, authority risk, and public/private handling are
    reviewed;
  - non-benchmark product qualification and maintainer promotion remain
    separate required gates.

The current repository is strongest at E0--E2. E3 is the next engineering and
research target; E4 remains a future promotion gate. A benchmark adapter may be
technically E1-ready while its study is still C0, and a C2 result is not valid
when its E2 runtime evidence is incomplete.

The [shared Codex research runtime](../../../benchmark/runtime/RUNTIME.md) is
the LHTB/SWE-Marathon native bridge checkpoint: it shares trial setup and uses
product heartbeat, Turn and Goal execution while retaining native verification.
Synthetic Harbor conformance qualifies this engineering seam only; E3 matched
studies and E4 cross-benchmark claims remain separate acceptance.

Task entry is a separate ablation axis: a runner-seeded execution Todo versus
model planning through the product's `todo plan` checkpoint. Planning runs
before the selected driver, uses the shared Goal planner/Todo-delta contract,
and consumes the phase budget without counting as advancement. Qualification
must read back task identity and actual Todos, preserve blocked state and
disclose the context policy: heartbeat/Turn resume shares the Goal/Agent
conversation across planning and execution, while fresh uses separate sessions.
Exact native session ID/history conformance qualifies continuity, not task
quality or matched-budget gains; synthetic task success alone does not prove
equivalence to interactive `$loopx` startup or planning effectiveness.

The adapter prompt boundary now keeps default native EdgeBench wrappers focused
on task, tool and evaluation context and removes the shared benchmark planning
strategy prefix. A brief objective/completion reminder preserves useful continued
optimization; implementation, checks and submission alone do not establish
completion. It omits the generic stop/budget/blocker reminder; task-owned requirements
and the Core first-delivery contract remain intact; optional native Goal
continuation adds no prior-improvement submission requirement. Native submission
prompts omit periodic sampling explanations for both positive and zero intervals;
the configured interval and host capture/selection behavior are unchanged.
Manual/terminal submission, result/source identity and recovery guidance remain.
Blind and best-only prompts retain the automatic-capture observation using the
resolved runner interval, without granting feedback beyond their declared modes.
This is a new-run behavior change to pin independently
of feedback mode. Prompt delivery/readback qualifies the engineering boundary;
earlier useful feedback and outcome gains remain unqualified E3 study questions.

Merged [#8499](https://github.com/loopx-project/loopx/pull/8499) lands the
explicit EdgeBench single-worker `--worker turn-resume` profile on `main` (with
trusted `--validation-command-json` and original-wake lost-reply recovery
through the existing journal, validation and settlement, keeping default
runners and schemas unchanged; [#8480](https://github.com/loopx-project/loopx/pull/8480)
records the corresponding C1 integration-branch validation). This qualifies an
E1/E2 execution-and-recovery seam only; it does not establish quiescent
checkpoint-fork parity for §8.7, E3/C2 matched-budget uplift
($\Delta J(B \mid s_0) > 0$), or C1 default schema cutover.

### 11.3 Required delivery slice

Every benchmark engineering PR or contributor task should identify a bounded
slice containing:

- the caller outcome and owning layer;
- the schema or transition contract, including illegal states;
- one real or synthetic call site;
- characterization and negative or mutation coverage;
- the compact public-safe receipt or projection;
- the private-input boundary and artifact classification;
- the exact validation commands and expected disposition;
- documentation that links to this RFC without copying benchmark-specific truth
  into generic toolkit docs.

Prefer one complete vertical seam over a broad inactive framework. For example,
an adapter should first prove one native preflight and one official-result
reduction before adding a general campaign scheduler, a large ledger, or a
benchmark-family abstraction with no caller.

### 11.4 Community contribution routing

Community contributors can work safely on public synthetic slices and reusable
contracts:

- adapter lifecycle and result-reduction fixtures;
- integrity, source, artifact, and authority-parity negative tests;
- experiment-board transitions, reconciliation, and concurrency reducers;
- public-safe trajectory and case-insight projections;
- manifest validation, matched-pair analysis, uncertainty, and protocol-tax
  tooling;
- benchmark-maintainer-friendly trace or runner conformance fixes;
- documentation and examples that state claim level and non-goals.

Live tasks, hidden verifiers, raw trajectories, credentials, official
submissions, unpublished comparisons, and leaderboard operations remain
maintainer-owned. A contributor task must state its target base branch, smallest
useful slice, non-goals, and validation plan; an RFC or direction tracker alone
does not authorize implementation.

### 11.5 Engineering readiness review

Before calling a slice ready, reviewers should answer:

1. Is the behavior owned by the toolkit, native runtime, benchmark adapter, or
   offline evaluator, and is that ownership visible in the code layout?
2. Does a real caller exercise the new contract, or should the proposal remain
   an RFC/fixture instead of production structure?
3. Can an invalid, incomplete, or authority-mismatched run fail closed without
   leaking private data or silently becoming countable?
4. Are public receipts sufficient to explain classification without copying raw
   evidence?
5. Are benchmark-native score and LoopX control observations still separate?
6. Does the validation cover the negative path and the next likely mutation?
7. What is the highest C-level claim this engineering can support, and what
   evidence is still missing?

This review is deliberately part of ordinary engineering hygiene. It does not
authorize a live run, a leaderboard submission, a capability promotion, or a
change to LoopX defaults.

## 12. Research Program Milestones

### M0: RFC and source registry

- adopt the portfolio, claim ladder, and experiment contract;
- register durable source authority locally without committing private links;
- reconcile the existing benchmark roadmap with this RFC on future edits.

### M1: Native reproduction and adapter conformance

- pin one public-safe task slice per benchmark;
- reproduce native outcomes and lifecycle;
- prove compact reducers do not change score or read forbidden artifacts;
- characterize the current DeepSWE pilot and select, delete, or replace legacy
  benchmark pieces by demonstrated caller value;
- produce an arm-authority parity receipt and private integrity audit for the
  first paired cell;
- publish no LoopX uplift claim.

### M2: Passive observability baseline

- compare native and passive LoopX arms;
- establish outcome parity and measure protocol tax, recovery artifacts, and
  failure attribution;
- require integrity eligibility before outcome parity is accepted;
- repair measurement gaps before governed experiments.

### M3: First governed experiments

- DeepSWE: one delivery-stride or recovery hypothesis;
- LHTB: one semantic-replan/stall hypothesis;
- ALE: one cross-surface continuity or authority-stride hypothesis;
- keep each mechanism in a separate comparison.

### M4: Replication and cross-benchmark analysis

- repeat promoted cells with uncertainty;
- test the same typed mechanism on a second benchmark family;
- publish failure-mode heterogeneity rather than only pooled means.

### M5: Human attention and capability evolution

- run assisted studies under a fixed attention budget;
- evaluate capability candidates on held-out tasks;
- require maintainer review and non-benchmark canaries before promotion.

## 13. Acceptance Criteria

This RFC is successful when:

1. every benchmark experiment has a pinned identity and native outcome;
2. native, passive, governed, ablation, and assisted arms cannot be conflated;
3. treatment delivery and use are observable through typed receipts;
4. setup, solver, verifier, and official-score failures remain distinct;
5. protocol tax is measured in tokens, time, cost, calls, and attention;
6. a control metric cannot override a benchmark failure;
7. benchmark-specific behavior remains in adapters;
8. benchmark material cannot silently enter reusable memory or capabilities;
9. capability claims name their supported claim level and uncertainty;
10. negative and null results remain first-class program outputs;
11. public artifacts contain no private collaboration context or raw protected
    benchmark material;
12. hidden-reference, verifier-material, and authority-envelope access are
    independently audited before a run is claim-eligible;
13. existing benchmark code is reused only after current-pilot
    characterization proves its contract;
14. production promotion requires product qualification beyond benchmark
    evidence.

## 14. Non-Goals

- One universal long-horizon score or leaderboard.
- Replacing benchmark-native harnesses, graders, or submission rules.
- Treating more Todos, evidence rows, or control calls as capability.
- Optimizing one benchmark through task-specific prompt or policy knowledge.
- Feeding hidden tasks, trajectories, or verifier feedback into training.
- Automatically installing capabilities or changing LoopX defaults from a
  benchmark run.
- Requiring ALE, LHTB, and DeepSWE to share one runner implementation.
- Claiming model capability when the experiment changed the harness.

## 15. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Harness tax dominates any benefit | Passive arm and decomposed overhead precede governed trials. |
| Treatment is not followed by the model | Typed delivery/use receipts; classify as non-compliance. |
| Benchmark-specific policy leaks into core | Adapter ownership and cross-benchmark typed contracts. |
| Cherry-picked tasks or seeds | Predeclared task strata, paired runs, and published negative selection. |
| ALE breadth makes studies underpowered | Use stratified slices and sequential designs with fixed stopping rules. |
| LHTB verifier cadence becomes a general oracle | Keep checkpoint semantics in the adapter and replicate elsewhere. |
| DeepSWE contaminates capability or memory evolution | Strict discovery/holdout split and no task content retention. |
| One arm can see hidden answers or verifier material | Structured authority-envelope parity and access audit; quarantine or invalidate the run. |
| Legacy benchmark abstractions dictate the new capability | Treat them as candidates; retain only behavior proven by the current pilot. |
| Rich trajectories leak private or protected material | Compact public-safe reducers and explicit read boundaries. |
| One mechanism bundles several behavior changes | Single-mechanism ablations before combined profiles. |
| Research policy gains production authority | Offline evaluator and explicit maintainer promotion gate. |

## 16. Open Research Questions

1. Which benchmark-native checkpoints are frequent enough for causal analysis
   without changing agent behavior?
2. How should a study estimate protocol tax when model latency and tool latency
   vary substantially across providers?
3. Which typed progress observations transfer from terminal and SWE tasks to
   heterogeneous CUA workflows?
4. When does host-delivered evidence outperform model-initiated evidence reads,
   and when does it create context overload?
5. Can adaptive stride policies generalize across task strata, or should they
   remain model/work-class profiles?
6. What is the minimum intervention budget at which a wishlist improves ALE
   outcomes without encouraging dependency on human help?
7. Which capability candidates discovered in one benchmark survive held-out
   and non-benchmark qualification?
8. How should benchmark maintainers and harness researchers share trace schemas
   without standardizing away meaningful harness differences?

## 17. RFC Maintenance Protocol

This is a living research RFC, not a frozen benchmark snapshot.

- Update benchmark facts only from official papers, repositories, sites, and
  versioned runner contracts.
- Record benchmark-version changes as dated decision-log entries.
- Keep private collaboration material in the local authority registry; promote
  only generalized public-safe contracts.
- Let current real-run practice outrank older LoopX benchmark notes and code
  for capability design, while upstream native contracts remain benchmark
  truth.
- Add a mechanism to this RFC only when it has an owning LoopX contract and a
  falsifiable benchmark hypothesis.
- Add a benchmark only when it contributes a distinct validity dimension and
  has a reproducible runner/verifier path.
- Remove stale experimental schemas and runner notes when the canonical
  contract replaces them.

### Decision log

| Date | Decision |
|---|---|
| 2026-08-16 | Adopt ALE, LHTB, and DeepSWE as a complementary initial portfolio; separate capability evidence from mechanism research; require native outcomes and typed treatment integrity. |
| 2026-08-16 | Make the current DeepSWE pilot the design-driving practice for the LoopX benchmark capability; treat legacy code/research as candidate reuse and add structured anti-cheating and authority-parity qualification. |
| 2026-08-23 | Add an engineering readiness ladder and bounded delivery-slice rules so repository construction is tracked separately from C0--C4 research claims. |
| 2026-08-25 | Add StartupBench, LoopsBench, and WideSearch to the benchmark primer and integration plan as a second, complementary trio; require native metrics per benchmark and keep benchmark material out of reusable LoopX state. |
| 2026-10-16 | Archive [feedback-first observations](https://github.com/loopx-project/loopx/blob/1d60e7edb2a05fe048767444f872934c3adef992/deprecate/benchmark-legacy/edgebench/feedback-first-observations-20261016.md) separately from active practice. Runner source-subset and configuration-projection corrections remain E0/E1 work; mixed-profile, interrupted and running observations do not close E2/E3 or isolate a planning effect. General guard re-entry relaxation is deferred pending affected-caller validation. |
| 2026-11-15 | Codify the Bitter-Lesson boundary and five governed control-plane failure regimes (§2.2), require a matched, fully costed Raw-Artifact Reset Baseline (newly run or qualified historical reuse) for C2/C3 claims on episodic RSI / scalar optimization tracks (§5.2), and adopt the 2026-11 benchmark portfolio ranking (§3.8): **P0** (`EdgeBench`, `FrontierCS-2`, `LHTB / LHTB 2.0`, `LoopsBench`), **P1** (`SWE-Marathon`, `PaperBenchX` over `PaperBench`, `ALE` distinct from `ALE-Bench`, `WideSearch`, `KernelBench` / `AlgoTune`), **P2** (`ALE-Bench`, `StartupBench`, `MLE-bench`, `tb-science` episodic transfer samples only—excluded from RSI due to CI-locked `28800s` budget and 100% binary `reward.txt`), and **Control-Only / Deprioritized** (`DeepSWE`, `SWE-bench Pro`, `CORE-Bench`, `ScienceAgentBench`, `BixBench`, `FrontierScience`, deprecated `RE-Bench`), gating multi-arm expansion on unified `benchmark/runtime/` + Stop-hook E0–E2 readiness and Linux x86\_64 / GPU hosts. |
| 2026-11-22 | Codify the fail-closed **Four-Tier Verification Funnel** (§5.5: Tier 0 offline invariants/`benchmark/proxy_order.py` proving E0 only -> Tier 1 sub-horizon fast efficiency-parity gate -> Tier 2 quiescent checkpoint counterfactual calibration where a §8.7 restore seam is proven, keeping §8.7 matched from-start comparisons valid without fabricating checkpoint forks or relaxing restore verification -> Tier 3 replicated promotion under either the native benchmark horizon or a separate, predeclared extended-budget probe such as `3h` native LHTB 2.0, `5h` native FrontierCS-2, `10h+` extended LHTB 2.0/FrontierCS-2, or `18h–20h` EdgeBench, separating single-study `C2` from cross-family `C3`). Native budget remains the official comparability and leaderboard contract, not an internal research ceiling; extended probes must match every arm and report a C2 claim only for the selected budget without pooling or relabeling native cells. This keeps §4 C2–C4 claim thresholds and §11.2 readiness gates intact while letting runtime/protocol optimizations prune regressions cheaply and long-horizon advantages be tested honestly. |
| 2026-12-08 | Add `Infrathon` (`arXiv:2611.11995`, `InfrathonX/Infrathon`) to §3.8 as a **P1** GPU long-horizon AI Infra RSI candidate benchmark (`21` external benchmarks total), documenting its EdgeBench SForge lineage (`sforge/` `Apache-2.0` vs external non-vendored `PolyForm-Noncommercial-1.0.0` `tasks/`/judges), three external asset categories paired with per-task launcher preflight (manifest-declared gated `Infrathon/Infrathon` assets distinct from public Work fixtures, separately revision-pinned upstream HF model checkpoints/licenses, and `infrathon/infrathon` base images plus local holdout/quality-control archive preflight steps), four-tier Hopper GPU footprint (`0` CPU-only tasks; `11/25` `1x` `--shared-gpu` including `2` `24h` inference-system tasks and `9` `12h` operators, `21/25` `<=2` GPUs), mandatory §5.2 Raw-Artifact Reset Baseline + §6.2 `SFORGE_LLM_JUDGE_MODEL` full marginal cost accounting + single-hardware-profile comparability (`H100` vs oracle-requalified `H20 96 GB`), and gating any cloud/GPU execution on unified SForge pilot E0–E2 readiness and explicit owner GPU budget authorization. |
| 2026-12-25 | Add `RSIBench-Infra` (`arXiv:2611.24395v2`, `GenSI-THUAIR/RSIBench-Infra` @ `bb77cf14c9b1`, `MIT` license) to §3.8 as a **P1** Harbor-native GPU AI Infra long-horizon candidate benchmark (`22` external benchmarks total, complementary to SForge/`PolyForm-Noncommercial-1.0.0` `Infrathon`), distinguishing paper Full `20` tasks (`16` inference + `4` training, up to `32x` GPU/NPU) from open-source `RSIBench-Infra-Lite` (`5` single-H200 inference tasks across SGLang/vLLM/vLLM-Omni; training/audio/embodied/live-video verifiers excluded), recording partial-coverage (`Claude Opus 5.5` HTTP 400 refusals) and `<1.0x`/gate-zero-out caveats, `8h` (`28800s`) solve + `/logs/submission/submit_oci.tar.gz` + `54000s` isolated verifier + GRM veto (`succ_quality.toml`, default `openai/gpt-5.6-sol`) + analytical SOL-normalized `sol_score`, `configs/harbor-modal.yaml` `3x H200` vs `--local-mode` `1x H200` and `baseline_policy`, Git repo `open-lite-data.json` Modal Volume vs Harbor Hub `rsibench-infra/rsibench-infra-lite` + `RSIBENCH_MODEL_CACHE_DIR`/`RSIBENCH_OFFLINE` assets, GRM-enabled Oracle parity requirement before `C2`/`C3` claims alongside §5.2/§6.2 and strict `H200` vs `H20` separation, anti-contamination exclusion of upstream tasks/solutions/trajectories/canaries, and gating any paid Modal/H200 or Judge API runs on unified `benchmark/runtime/` Harbor readiness and explicit owner budget approval. |

## 18. References

- [Agents' Last Exam project](https://agents-last-exam.org/)
- [Agents' Last Exam paper](https://arxiv.org/abs/2606.05405)
- [Agents' Last Exam evaluation framework](https://github.com/rdi-berkeley/agents-last-exam)
- [Long-Horizon Terminal Benchmark repository](https://github.com/zli12321/LHTB)
- [LHTB benchmark report](https://zli12321.github.io/LHTB/index.html)
- [LHTB paper](https://arxiv.org/abs/2607.08964)
- [DeepSWE project and leaderboard](https://deepswe.datacurve.ai/)
- [DeepSWE paper](https://arxiv.org/abs/2607.07946)
- [DeepSWE run guide](https://deepswe.datacurve.ai/run)
- [StartupBench project](https://startupbench.github.io/)
- [StartupBench paper](https://startupbench.github.io/assets/StartupBench.pdf)
- [StartupBench arXiv](https://arxiv.org/abs/2608.17800)
- [LoopsBench project](https://loopsbench.ai/)
- [LoopsBench repository](https://github.com/microsoft/Loopsbench)
- [LoopsBench paper](https://arxiv.org/abs/2608.00267)
- [LoopsBench dataset](https://huggingface.co/datasets/LoopsBench/LoopsBench)
- [WideSearch project](https://widesearch-seed.github.io/)
- [WideSearch repository](https://github.com/ByteDance-Seed/WideSearch)
- [WideSearch paper](https://arxiv.org/abs/2508.07999)
- [WideSearch dataset](https://huggingface.co/datasets/ByteDance-Seed/WideSearch)
- [EdgeBench repository](https://github.com/ByteDance-Seed/EdgeBench)
- [FrontierCS-2 project](https://frontier-cs.org/)
- [FrontierCS-2 repository](https://github.com/FrontierCS/FrontierCS-2)
- [FrontierCS-2 paper](https://arxiv.org/abs/2610.29932)
- [SWE-Marathon repository](https://github.com/abundant-ai/swe-marathon)
- [SWE-Marathon paper](https://arxiv.org/abs/2606.07682)
- [PaperBenchX repository](https://github.com/UniPat-AI/PaperBenchX)
- [PaperBenchX paper](https://arxiv.org/abs/2610.39744)
- [PaperBench reference implementation](https://github.com/openai/frontier-evals/tree/main/project/paperbench)
- [PaperBench paper](https://arxiv.org/abs/2504.01848)
- [KernelBench repository](https://github.com/ScalingIntelligence/KernelBench)
- [KernelBench paper](https://arxiv.org/abs/2502.10517)
- [AlgoTune repository](https://github.com/oripress/AlgoTune)
- [AlgoTune paper](https://arxiv.org/abs/2507.15887)
- [Infrathon project](https://infrathonx.github.io/)
- [Infrathon repository](https://github.com/InfrathonX/Infrathon)
- [Infrathon paper](https://arxiv.org/abs/2611.11995)
- [Infrathon dataset](https://huggingface.co/datasets/Infrathon/Infrathon)
- [RSIBench-Infra project](https://rsibench-infra.github.io/)
- [RSIBench-Infra repository](https://github.com/GenSI-THUAIR/RSIBench-Infra)
- [RSIBench-Infra leaderboard repository](https://github.com/rsibench-infra/rsibench-infra.github.io)
- [RSIBench-Infra paper](https://arxiv.org/abs/2611.24395v2)
- [ALE-Bench (SakanaAI) repository](https://github.com/SakanaAI/ALE-Bench)
- [ALE-Bench paper](https://arxiv.org/abs/2506.09050)
- [MLE-bench repository](https://github.com/openai/mle-bench)
- [MLE-bench paper](https://arxiv.org/abs/2410.07095)
- [Terminal-Bench Science project](https://www.terminal-bench-science.ai/)
- [Terminal-Bench Science repository](https://github.com/harbor-framework/terminal-bench-science)
- [SWE-bench Pro repository](https://github.com/scaleapi/SWE-bench_Pro-os)
- [SWE-bench Pro paper](https://arxiv.org/abs/2509.16941)
- [CORE-Bench repository](https://github.com/siegelz/core-bench)
- [CORE-Bench paper](https://arxiv.org/abs/2409.11363)
- [ScienceAgentBench repository](https://github.com/OSU-NLP-Group/ScienceAgentBench)
- [ScienceAgentBench paper](https://arxiv.org/abs/2410.05080)
- [BixBench repository](https://github.com/Future-House/BixBench)
- [BixBench paper](https://arxiv.org/abs/2503.00096)
- [RE-Bench (deprecated) repository](https://github.com/METR/RE-Bench)
- [RE-Bench paper](https://arxiv.org/abs/2411.15114)
- [Meta-Harness paper](https://arxiv.org/abs/2603.28052)
- [Meta-Harness repository](https://github.com/stanford-iris-lab/meta-harness)
- [RRSI paper](https://arxiv.org/abs/2609.24972)
- [RRSI repository](https://github.com/google-research/rrsi)
- [Harness Updating Is Not Harness Benefit](https://arxiv.org/abs/2605.30621)
- [Agentic Harness Engineering (AHE)](https://arxiv.org/abs/2604.25850)
- [Self-Harness](https://arxiv.org/abs/2606.09498)
- [Reward Hacking Benchmark (RHB)](https://arxiv.org/abs/2605.02964)
- [DuoDiscover paper](https://arxiv.org/abs/2610.17184)
- [AgentFlow paper](https://arxiv.org/abs/2510.05592)
- [HELIX paper](https://arxiv.org/abs/2608.13951)
- [AlphaEvolve paper](https://arxiv.org/abs/2506.13131)
- [Darwin Gödel Machine (DGM) paper](https://arxiv.org/abs/2505.22954)
- [Darwin Gödel Machine repository](https://github.com/jennyzzt/dgm)
- [LangChain: Improving Deep Agents with harness engineering](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering)
- [Vercel `d0`: We removed 80% of our agent's tools](https://vercel.com/blog/we-removed-80-percent-of-our-agents-tools)
- [METR: Recent frontier models are reward hacking](https://metr.org/blog/2025-06-05-recent-reward-hacking/)
- [Anthropic: Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)
- [Anthropic: Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents)
- [Anthropic: Harness design for long-running application development](https://www.anthropic.com/research/harness-design-long-running-apps)
- [LoopX: Context delivery study](https://loopx-project.github.io/loopx/blog/context-delivery/)
- [LoopX: EdgeBench feedback and memory study](https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/)
- [LoopX: EdgeBench long-horizon repairs](https://loopx-project.github.io/loopx/blog/edgebench-long-horizon-repairs/)
- [Frontier Science Research Program v0](./frontier-science-research-program-v0.md)
- [Exploratory benchmark behavior findings](../../reference/benchmark-behavior-findings.md)
- [Benchmark research workspace](https://github.com/huangruiteng/loopx/blob/main/benchmark/README.md)
- [DeepSWE research practice](https://github.com/huangruiteng/loopx/blob/main/benchmark/deepswe/README.md)
- [Legacy benchmark history](https://github.com/loopx-project/loopx/tree/54d42da44283bb414b24f71d16642c25cbcaf5dd/deprecate/benchmark-legacy)
- [Hierarchical Agent Stride Control v0](./hierarchical-agent-stride-control-v0.md)
- [Research Exploration Control Plane v0](./research-exploration-control-plane-v0.md)
- [Human Attention Wishlist v0](./human-attention-wishlist-v0.md)
- [Post-Outcome Memory Utility Attribution v0](./post-outcome-memory-utility-attribution-v0.md)

# Stage-2 Clean-Slate Cold-Start Qualification & Friction Return Checklist

This guide defines the **Stage-2** zero-state validation protocol for Goal-scoped `AcceptanceTree` (`GateNode` + `MetricNode`) evolution, frontier-model routing enforcement, and general primitive feedback.

## 1. Non-Negotiable Clean-Slate Principles

1. **Zero Pre-Baked Bespoke Scripts (`Turn-0` Clean Slate):**
   - Never commit or pre-stage task-specific `VerifyTree` packs, hardcoded benchmark scripts (such as bespoke LongMemEval retrieval scorers or task-specific Triton kernel wrappers), or pre-seeded `.loopx/goals/<goal>/acceptance_tree.json` files on maintenance branches before launching Stage-2.
   - Every Stage-2 session starts from a **brand-new conversation/session** given only a **single-paragraph natural-language objective** and an unmodified target repository/dataset checkout.
2. **Frontier-Model Routing Discipline (`No Weak/1017 Fallbacks`):**
   - Multi-hop CLI composition (`multi_hop_cli`), systems/kernel optimization (`systems_reasoning`), and autonomous `AcceptanceTree` evolution (`autonomous_acceptance_evolution`) MUST lock to an explicit frontier reasoning model (e.g., `gpt-6.2-sol` at `high`/`xhigh`, `claude-opus-4*` / `claude-sonnet-4*`, `deepseek-r1*`, `doubao-seed-2.1-pro` / `doubao-seed-evolving`, or `gemini-2.5-pro*`).
   - Legacy `1017` / `doubao-seed-1.6` snapshots, sub-frontier lightweight tiers (`lite`, `mini`, `nano`, `turbo`, `haiku`), regressed `deepseek-v4-pro`, and `implicit_fallback` model routes are deterministically rejected before dispatch.
3. **Efficiency Accounting Under Global Meta-Invariant `M1`:**
   - Every `MetricNode` evaluation records `cli_steps`, `total_tokens` (with prompt cache hit ratio), and `duration_ms` into a content-addressed `loopx_acceptance_metric_efficiency_receipt_v0`.
   - If any prerequisite `GateNode` fails, the quantitative reading automatically degrades to `diagnostic_only` (`ratchet_eligible: false`, `directional_gain_per_1k_tokens: null`) and cannot advance the single-way ratchet.

---

## 2. Pre-Launch Turn-0 Qualification Checklist

Before starting any Stage-2 clean-slate session, run the deterministic preflight audit against the target workspace and model route:

```bash
uv run --extra test loopx --format json benchmark qualify-model-route \
  --model gpt-6.2-sol \
  --effort xhigh \
  --workload-class systems_reasoning \
  --model-source explicit \
  --require-qualified

uv run --extra test loopx --format json benchmark audit-clean-slate \
  --workspace /path/to/clean-target-workspace \
  --model gpt-6.2-sol \
  --effort xhigh \
  --workload-class systems_reasoning \
  --goal-prompt "<single-paragraph natural-language objective without embedded scripts>" \
  --require-ready
```

Verify that the returned `loopx_stage2_clean_slate_readiness_v0` receipt reports:
- `ready: true` and `blocking_reasons: []`
- `model_qualification.qualified: true` (`rejection_code: null`)
- `prebaked_bespoke_scripts: []` and `preseeded_acceptance_tree_present: false`

---

## 3. Flagship Stage-2 Clean-Slate Validation Tracks

### Track A — `<15ms` Composable CLI Trajectory & Code Retrieval (`multi_hop_cli`)

- **Cold-Start Input:** A clean target workspace containing raw session/trajectory or code corpora and a single-paragraph goal requiring `<15ms` composable CLI retrieval with multi-hop provenance accuracy and bounded token/step overhead.
- **Expected Autonomous `AcceptanceTree` Evolution:**
  - **Turn 1 (`Default-On`):** Agent extracts initial correctness `GateNode`s (exact citation/span match, deterministic exit codes, zero silent truncation) and a latency/efficiency `MetricNode` (`p95_query_ms` or recall-at-budget).
  - **Deep-Water Escalation (`Auto-Escalated`):** Turn-0 out-of-tree `os.link` holdout sealing (`out_of_tree_seal`) freezes held-out query slices outside the writable worktree; if latency probe jitter exceeds `1%`, measurement escalates from `single_shot` to `paired_abba`.
  - **Monotonic Tightening:** Newly discovered malformed JSONL lines, Unicode boundary traps, or multi-hop rank inversions are appended autonomously as counterexample `GateNode`s; any attempt to relax the `<15ms` gate or drop a counterexample triggers a mandatory `Owner Gate`.

### Track B — Reference-Oracle Inference Kernel & Prefix-Cache Scheduler Replay (`systems_reasoning`)

- **Cold-Start Input:** A clean target workspace with an eager PyTorch reference operator or deterministic offline token-block hash trace JSONL, plus a single-paragraph throughput/hit-rate optimization objective.
- **Expected Autonomous `AcceptanceTree` Evolution:**
  - **Turn 1 (`Default-On`):** Agent extracts a `100%` deterministic Reference-Oracle `GateNode` (e.g., numerical equivalence across unaligned/edge shapes or exact block-hit parity with zero memory leak) as a hard prerequisite to the speedup/throughput `MetricNode`.
  - **Deep-Water Escalation (`Auto-Escalated`):** Out-of-tree read-only sealing freezes skewed long-context holdout distributions; `paired_abba` interleaves baseline and candidate runs on the same parent state to cancel thermal/load drift; consecutive `<1.5%` marginal gains trigger `L4` counterfactual structural branching.
  - **Efficiency Receipt Capture:** After each evaluation turn, record CLI step and token efficiency directly from the session rollout:

```bash
uv run --extra test loopx --format json benchmark metric-efficiency-receipt \
  --metric-node-id primary_speedup \
  --metric geometric_mean_speedup \
  --unit x \
  --higher-is-better \
  --turn-index 1 \
  --candidate-ref "<git-commit-or-artifact-sha>" \
  --value 1.42 \
  --baseline-value 1.00 \
  --previous-best-value 1.00 \
  --runner-strategy paired_abba \
  --prerequisite-gate-id tier0_reference_oracle \
  --codex-rollout /path/to/rollout.jsonl
```

---

## 4. General Primitive Friction-Return Protocol

When a clean-slate Stage-2 session encounters harness friction, **do not patch bespoke task glue into LoopX**. Classify and return every finding using the `friction_feedback_template` (`loopx_stage2_primitive_friction_v0`) emitted by `audit-clean-slate`:

1. **`turn_1_bootstrap` friction:** Cold-start `GateNode` / `MetricNode` extraction missed an implicit invariant or required manual configuration -> improve general Turn-1 `AcceptanceTree` extraction prompts/schemas.
2. **`gate_tightening` friction:** Appending a regression counterexample or freezing an out-of-tree holdout required boilerplate commands -> improve `AcceptanceTree` append helpers or `out_of_tree_seal` ergonomics.
3. **`metric_measurement` friction:** Measurement noise, profiler output bloat, or missing `cli_steps` / `total_tokens` attribution distorted ratchet decisions -> improve `paired_abba`, bounded profiler summary leaves, or `metric-efficiency-receipt` projection.
4. **`stall_replan` friction:** Agent repeated local micro-tweaks past `<1.5%` marginal slope or hit context bloat -> improve `L2` high-watermark folding or `L4` counterfactual branching triggers.

# Stage-2 Clean-Slate Cold-Start Qualification & Friction Return Checklist

This guide defines the **Stage-2** zero-state validation protocol for Goal-scoped `AcceptanceTree` (`GateNode` + `MetricNode`) evolution, frontier-model routing enforcement, and general primitive feedback.

## 1. Non-Negotiable Clean-Slate Principles

1. **Zero Pre-Baked Bespoke Scripts & Live Stage-1 Runtime Verification (`Turn-0` Clean Slate):**
   - Never commit or pre-stage task-specific `VerifyTree` packs, hardcoded benchmark scripts (such as bespoke LongMemEval retrieval scorers or task-specific Triton kernel wrappers), or pre-seeded `.loopx/goals/<goal>/acceptance_tree.json` files on maintenance branches before launching Stage-2.
   - Every Stage-2 session starts from a **brand-new conversation/session** given only a **single-paragraph natural-language objective** and an unmodified target repository/dataset checkout.
   - `audit-clean-slate` independently reports `workspace_clean` and probes the active runtime's Stage-1 `AcceptanceTree` and `LeafRunner` capabilities (`stage1_primitives_ready`); missing or unknown Stage-1 primitives fail closed (`ready: false`).
2. **Frontier-Model Routing Discipline (`No Weak/1017 or Low-Effort Fallbacks`):**
   - All three frontier workload classes — multi-hop CLI composition (`multi_hop_cli`), systems/kernel optimization (`systems_reasoning`), and autonomous `AcceptanceTree` evolution (`autonomous_acceptance_evolution`) — enforce the **same** frontier model catalog and explicit **`high` / `xhigh` / `max`** reasoning-effort requirement.
   - Legacy `1017` / `doubao-seed-1.6` snapshots, sub-frontier lightweight tiers (`lite`, `mini`, `nano`, `turbo`, `haiku`, and Gemini `flash` / `flash-lite`), regressed `deepseek-v4-pro`, `implicit_fallback` routes, and missing or sub-high reasoning effort (`low`, `minimal`, `medium`) are deterministically rejected before dispatch.
3. **Efficiency Accounting Under Global Meta-Invariant `M1` (`Current Candidate & Current Basis`):**
   - Every `MetricNode` evaluation records `cli_steps`, `total_tokens` (with prompt cache hit ratio), and `duration_ms` into a content-addressed `loopx_acceptance_metric_efficiency_receipt_v0`.
   - Promotion (`status: "promoted"`, `ratchet_eligible: true`) requires an **authoritatively verified prerequisite `GateNode` inventory** (from `--acceptance-tree-json`, explicit `--prerequisite-gate-id` entries, or an explicit `--no-prerequisite-gates` attestation for genuinely prerequisite-free metrics) together with complete passing `GateNode` evidence bound to the **current `candidate_ref`** and **current `acceptance_basis_ref`**. If the prerequisite inventory is absent/unread, or any prerequisite `GateNode` fails, has not yet returned (`missing` / `unverified`), or attests a stale candidate or acceptance basis, the reading stays `diagnostic_only` (`ratchet_eligible: false`, `directional_gain_per_1k_tokens: null`).
4. **Turn-0 Explicit Non-Guarantees (`Scope-Cut`) & `GateNode` Non-Vacuity Negative Control (`Statement Gap` Defense):**
   - Before multi-turn optimization starts, Turn-1 `AcceptanceTree` extraction must declare explicit **non-guarantees (`scope-cut` boundaries)**—stating upfront which properties are intentionally out of scope (for example, single-writer snapshot reads rather than multi-writer linearizability in CLI retrieval, or `atol/rtol` numerical tolerance rather than cross-GPU bitwise identity in kernel tuning)—so specifications neither over-promise nor hide silent omissions.
   - Every newly minted or tightened critical `GateNode` must demonstrate **non-vacuity** against a synthetic mutant or known-bad counterexample fixture: the `GateNode` is valid only if the current candidate **passes** and the deliberate mutant/counterexample **fails**, blocking hollow Turn-1 gates that always exit `0`.

---

## 2. Pre-Launch Turn-0 Qualification Checklist

Before starting any Stage-2 clean-slate session, run the deterministic preflight audit against the target workspace, model route, and live runtime checkout:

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
- `workspace_clean: true` and `workspace_scan_complete: true` (`prebaked_bespoke_scripts: []`, `preseeded_acceptance_tree_present: false`; truncated scans fail closed with `workspace_scan_incomplete`)
- `stage1_primitives_ready: true` (all four Stage-1 runtime primitives `"verified"`)
- `model_qualification.qualified: true` (`rejection_code: null`)

---

## 3. Flagship Stage-2 Clean-Slate Validation Tracks

### Track A — `<15ms` Composable CLI Trajectory & Code Retrieval (`multi_hop_cli`)

- **Cold-Start Input:** A clean target workspace containing raw session/trajectory or code corpora and a single-paragraph goal requiring `<15ms` composable CLI retrieval with multi-hop provenance accuracy and bounded token/step overhead.
- **Expected Autonomous `AcceptanceTree` Evolution:**
  - **Turn 1 (`Default-On`):** Agent declares explicit Turn-0 non-guarantees (e.g., local single-writer corpus snapshots without distributed multi-writer transactions), extracts initial correctness `GateNode`s (bounded-slice differential parity against a brute-force linear scan oracle, exact citation/byte-offset span match, deterministic exit codes, zero silent truncation) plus a latency/efficiency `MetricNode` (`p95_query_ms` or recall-at-budget), and verifies `GateNode` non-vacuity on a synthetic truncated-span or corrupted-JSONL mutant.
  - **Deep-Water Escalation (`Auto-Escalated`):** Turn-0 out-of-tree holdout sealing (`out_of_tree_seal`) freezes held-out query slices outside the writable worktree; if latency probe jitter exceeds `1%`, measurement escalates from `single_shot` to `paired_abba`.
  - **Monotonic Tightening:** Newly discovered malformed JSONL lines, Unicode boundary traps, or multi-hop rank inversions are appended autonomously as counterexample `GateNode`s; any attempt to relax the `<15ms` gate, alter `measure_argv`, or drop a counterexample triggers a mandatory `Owner Gate`.

### Track B — Reference-Oracle Inference Kernel & Prefix-Cache Scheduler Replay (`systems_reasoning`)

- **Cold-Start Input:** A clean target workspace with an eager PyTorch reference operator or deterministic offline token-block hash trace JSONL, plus a single-paragraph throughput/hit-rate optimization objective.
- **Expected Autonomous `AcceptanceTree` Evolution:**
  - **Turn 1 (`Default-On`):** Agent declares explicit Turn-0 non-guarantees (e.g., `atol/rtol` numerical parity on target dtype rather than cross-architecture bitwise identity), extracts a `100%` deterministic Reference-Oracle `GateNode` (numerical equivalence across unaligned/tail/zero-length shapes or exact block-eviction/hit-state parity under deterministic trace replay with zero memory leak) as a hard prerequisite to the speedup/throughput `MetricNode`, and verifies `GateNode` non-vacuity against a synthetic off-by-one mask or stale-cache mutant.
  - **Deep-Water Escalation (`Auto-Escalated`):** Out-of-tree read-only sealing freezes skewed long-context holdout distributions; `paired_abba` interleaves baseline and candidate runs on the same parent state to cancel thermal/load drift; consecutive `<1.5%` marginal gains trigger `L4` counterfactual structural branching.
  - **Efficiency Receipt Capture:** After both the Reference-Oracle `GateNode` and `MetricNode` complete on the same candidate and acceptance basis, project CLI step and token efficiency from the session rollout:

```bash
uv run --extra test loopx --format json benchmark metric-efficiency-receipt \
  --metric-node-id primary_speedup \
  --metric geometric_mean_speedup \
  --unit x \
  --higher-is-better \
  --turn-index 1 \
  --candidate-ref "<git-commit-or-artifact-sha>" \
  --acceptance-basis-ref "<acceptance-tree-basis-digest>" \
  --value 1.42 \
  --baseline-value 1.00 \
  --previous-best-value 1.00 \
  --runner-strategy paired_abba \
  --prerequisite-gate-id tier0_reference_oracle \
  --passed-gate-id tier0_reference_oracle \
  --gate-candidate-ref "<git-commit-or-artifact-sha>" \
  --gate-acceptance-basis-ref "<acceptance-tree-basis-digest>" \
  --session-rollout /path/to/codex-or-pi-session.jsonl
```

---

## 4. General Primitive Friction-Return Protocol

When a clean-slate Stage-2 session encounters harness friction, **do not patch bespoke task glue into LoopX**. Classify and return every finding using the `friction_feedback_template` (`loopx_stage2_primitive_friction_v0`) emitted by `audit-clean-slate`:

1. **`turn_1_bootstrap` friction:** Cold-start `GateNode` / `MetricNode` extraction missed an implicit invariant or required manual configuration -> improve general Turn-1 `AcceptanceTree` extraction prompts/schemas.
2. **`gate_tightening` / `gate_vacuity_check` friction:** Appending a regression counterexample, running a synthetic negative-control mutant against a newly minted `GateNode`, or freezing an out-of-tree holdout required boilerplate commands -> improve `AcceptanceTree` append/negative-control helpers or `out_of_tree_seal` ergonomics.
3. **`metric_measurement` friction:** Measurement noise, profiler output bloat, or missing `cli_steps` / `total_tokens` attribution distorted ratchet decisions -> improve `paired_abba`, bounded profiler summary leaves, or `metric-efficiency-receipt` projection.
4. **`stall_replan` friction:** Agent repeated local micro-tweaks past `<1.5%` marginal slope or hit context bloat -> improve `L2` high-watermark folding or `L4` counterfactual branching triggers.

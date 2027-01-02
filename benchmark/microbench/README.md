# LoopX microbenchmarks

**[Contribute a session retrieval case with your agent](m4_cases/README.md)** · [Open evaluation and private holdouts](m4_cases/OPEN_EVALUATION.md) · [中文起步指令](m4_cases/README.md#give-this-brief-to-your-agent)

This suite measures whether control-plane efficiency optimizations preserve strict behavioral constraints across two real host/model paths:

- **Codex GPT** (`benchmark/runtime/codex.py` isolated settings/environment + `loopx.control_plane.quota.codex_session_usage.read_codex_session_usage` + `benchmark/runtime/session_observation.py` + optional Harbor `BenchmarkCodex._totals` telemetry), and
- **DeepSeek V4.1 Flash** (`deepseek-v4-1-flash-260910` via Ark `DoubaoExecToolClient` + `_direct_ark_transport` in `loopx/control_plane/testing/`).

## Scope Boundary

- **Owns (M1/M2/M3 — default `--suite m1_m3`):**
  - **M1 (`m1_envelope_scoped_recovery`):** Scoped Turn envelope & progressive recovery (`#9498`/`#9504`): selects runnable work (`todo_selected_work`), preserves blocked P0 (`todo_primary_blocked`) in `blocked_priority_fallback`, resolves pointer readback (`quota context-read --select`) cleanly, and measures delivered wire bytes, verifiable `o200k_base` prompt tokens, and Tier-1 **Peak Context Window Occupancy** (`initial_turn_context_tokens`, `per_turn_context_tokens`, `peak_context_tokens`, `effective_context_window`, `min_headroom_tokens`, `peak_window_ratio`, `compaction_events`, `truncation_events`, `occupancy_measurement_kind`). Use `--context-delivery {auto,off,on}` to run `off` vs `on` contrast (`auto`) or pin both arms to one setting (`off`/`on`) for same-config version diffs or A/A baselines.
  - **M2 (`m2_epoch_prefetch_semantic_fold`):** Stage-then-Swap Epoch Prefetch & Semantic-Unit Fold (`#9503`): verifies net-positive folding (`EpochReset` / `FoldToReceipt`) retains all `failure_facts` and `open_obligations` while failing closed to `KeepRaw` on negative token savings or missing completion receipts.
  - **M3 (`m3_claim_block_settle_invariants`):** Basic claim, gate, and settle invariants: blocking `user_gate` refuses delivery/spend; single-owner `todo claim` rejects competing peer steals; C1 settlement spends at most once and stays idempotent on replay.
- **Owns (Orthogonal M4 Session Retrieval — `--suite m4` / `--suite all`):**
  - The offline runner exercises Workbench TypeScript and SQLite on synthetic handoff and noisy-retry fixtures plus public [evidence-removal pairs](m4_cases/README.md). It checks scope, preview, binding, budgets, cutoff and retry collapse. Unsupported gated prompts stay unverified. [Live paired comparisons](../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md) require separate experiments.
- **M5 Vision reentry (`--suite m5` / `--suite all`)** runs the same File-backed CLI sequence twice. A missing Vision requires a checkpoint. The scripted actor reads evidence, writes Vision and settles. Replay skips, three unchanged wakes stay quiet, then only the new Todo owner changes. Peer work must leave the agent asleep. Owned work must select the exact Todo without a hint, verify the fixture and settle one more time. This checks routing and durable effects. It cannot establish model judgment, crash recovery or backend parity.
- **Excludes (Long-Horizon Container Benchmarks):** Multi-hour FrontierCS-2 BLC (5h), multi-wake SForge FFmpeg trials, H1C / H2 cliff-guard evaluations, and online judge containers in [`../edgebench/README.md`](../edgebench/README.md).

## Reuse a handover in a decision study

A [SessionBench decision checkpoint](https://github.com/loopx-project/LoopX-SessionBench/blob/280c44ed0069c52bac655baeebd46030618ca4dc/docs/rfcs/one-decision-three-measurements.md)
can supply two pre-cutoff histories that differ by one observation. The source
owns the intervention and independent grader. Keep the correspondence between
ordered fixture tools and source events outside the solver. Record any filtering
or added labels. A synthetic handover does not preserve native session topology.

For handover-only batches, call
`run_workbench_retrieval_batch(tasks, read_handover_hits=True)`.
For each primary search hit, `read_tool_indices` gives its zero-based position
in that task's `prior_tools` only after a complete bound read matches the
original output. A null entry supplies no evidence. Never fill it from the
fixture. The harness reuses the first read. `hit_read_chars` counts each
hit's slice text in UTF-16 units, including incomplete reads. Keep this
diagnostic separate from the default Tier-0 budget and score.

An external study can pass the observed outputs to each solver, retain the
actual input digest and cost, then apply the source grader to that same
submission. Compare actions, citations and verified changes separately. If
the changed fact never reaches the solver, identical inputs measure repeatability
only. Keep solver runs, private histories and scoring keys outside this checkout.

## Reading the results

Check behavior first. A missed obligation or unexpected wake invalidates an efficiency claim.

| Measurement | Interpretation |
| --- | --- |
| Tier-0 peak | Largest retained input snapshot, in `o200k_base` tokens |
| Tier-0 cumulative | Sum of those snapshots (`replay_input_tokens`), counting a retained prefix again at each step |
| Tier-1 peak | Largest verified request input, a proxy for window pressure. Headroom requires a known window |
| Tier-1 consumption | Provider input, output and total tokens across requests. Cached input is part of input. Subtract it once for uncached input. Never add reasoning twice |

For example, replacing one 100-token input with 65 and 70 tokens cuts peak by 30 and adds 35 to cumulative input. Report both.

Offline replay retains newline-separated compact tool responses within each scripted session and resets between sessions. M1 includes navigation, first read and scoped recovery. M2 compares one rendered context before and after folding. M3 separates the blocked gate from the owner’s claim, guard, settlement and replay. M5 separates admitted turns and lists skipped guard sizes outside the active total. Harness checks, system messages, tool definitions and generated output are outside this estimate. Legacy Tier-0 `prompt_tokens` and `wire_bytes` describe individual projections. Only Tier-1 measures model usage. Its M3 gate and claim are distinct workloads, so their efficiency deltas are null.

## Running Locally

### Tier-0 (default M1–M3 target `<15s`)

```bash
uv run --extra test python -m benchmark.microbench.run --tier 0 --format markdown
uv run --extra test python -m benchmark.microbench.run --tier 0 --suite m4 --format markdown
uv run --extra test python -m benchmark.microbench.run --tier 0 --suite m5 --format markdown
```

Optional cross-revision check against an ancestor commit (reusing `cli-output-base-head-differential-smoke.py` Base checkout helpers, optionally pinning `--context-delivery on` and saving sanitized JSON via `--output-json`):

```bash
uv run --extra test python -m benchmark.microbench.run \
  --tier 0 \
  --base-ref <BASE_COMMIT> \
  --context-delivery on \
  --format markdown \
  --output-json .local/microbench-runs/tier0.json
```

Public offline smoke (covers Tier-0 + stubbed Tier-1 conformance with zero API calls):

```bash
uv run --extra test python examples/benchmark-dual-model-microbench-smoke.py
```

### Tier-1 (bounded 1–3m Base vs Head dual-model)

Live provider execution requires explicit `--live` opt-in and isolated operator credentials (`ARK_API_KEY` for Ark `deepseek-v4-1-flash-260910`, plus `OPENAI_BASE_URL`+`OPENAI_API_KEY` or `CODEX_AUTH_JSON_PATH` for Codex GPT):

```bash
uv run --extra test python -m benchmark.microbench.run \
  --tier 1 \
  --live \
  --max-total-seconds 180 \
  --format markdown
uv run --extra test python -m benchmark.microbench.run \
  --tier 1 \
  --suite m4 \
  --live \
  --m4-pair-limit 6 \
  --format markdown
```

## Comparing saved runs

Use suite JSON from the [context replay producer](https://github.com/loopx-project/loopx/pull/12118) with `context_protocol=microbench_context_behavior_v1`. Older receipts lack verified replay coverage. Regenerate them on the matching producer revision. Save one report per revision with the same workload and configuration. Compare two or more ordered observations, optionally appending `--stage C=...` and `--stage D=...`.

```bash
uv run --extra test python -m benchmark.microbench.staged_comparison --tier 0 \
  --stage A=.local/a.json --stage B=.local/b.json
```

Use `--format markdown` for the table. Tier-0 compares candidate peak and cumulative replay input per scenario. M4 remains a required retrieval guard when selected. Tier-1 compares each provider, model and arm separately. Check adjacent and first-to-last deltas. Missing required measurements, failed behavior or mismatched workloads return `incomparable` and exit 2. Optional `--fail-on-regression` also exits 2 on any measured increase, including mixed changes. This strict check has no noise allowance. Repeat matched runs to assess variance from generated paths, IDs and model responses. Stage names identify observations only. They cannot prove mechanism adoption or long-horizon benefit.

## Public-Safety & Measurement Rules

- All fixtures live inside disposable temporary directories created per run.
- Credentials, local home paths, raw prompts, and raw provider responses are never serialized into emitted receipts or tests (`assert_public_safe_payload`).
- Missing model usage counters remain `null` (`None`), never `0`; partial multi-round metric coverage is labeled explicitly in `telemetry_coverage` and excluded from whole-run efficiency deltas (`excluded_partial_metrics`).
- Every scenario records explicit `source_attribution` (`external_base_checkout` vs `candidate_head`, `comparison_kind`, `production_hot_path_covered`) and top-level `claim_scope`; same-commit mechanism ablations (such as M2, where `semantic_unit_settlement_hook_available` is diagnostic-only unless a real production settlement entrypoint executes and reads back turn settlement) remain excluded from cross-commit and production hot-path conclusions.
- Byte reductions cannot mask behavior constraint failures (`behavior_preserved` requires all constraint checks and item-by-item M2 clauses/Todo ID matching to pass).

### M6 periodic repair discovery

Run from a source checkout with test dependencies. No credentials or model required.

```sh
uv run --extra test python -m benchmark.microbench.run --tier 0 --suite m6
```

M6a puts two related repairs between routine updates with the same next action.
M6b removes a source. Both replay staged review and precise reads over synthetic
File history and committed journals. Check identity, whole evidence items,
missing reports and readback against the original sequence. The two context
samples cover the examples and a batch of exact reads. This isolates evidence
delivery. It excludes host authoring and independent model judgment.
Use staged_comparison on complete receipts with the same workload.

For an optional action study, start a fresh actor for each arm and case.

```sh
uv run --extra test python -m benchmark.microbench.m6_study --stdio --arm window_reports
```

Read one JSON packet per line, send one JSON action per line until result.
Use inspect with up to three reference IDs, replay with up to two request IDs,
or leave. Example response: `{"action":"replay","ids":["a","d"]}`.
An optional link names two visible report references for a joint fix.
Cross ends and window with or without the _reports suffix. Reverse order
on repeat. All arms can inspect the same six references. Use --independent
to replace the related work with unrelated reports while keeping the same
editor defect. Probing alone is never a false link.

Record first_pair (a reproduced defect and a preserved control), linked and
false_link separately. Count missing, invalid and timed-out runs against the
original budget. Replay input estimates exclude actor overhead. Collect actual
usage and elapsed time at the caller. Keep all transcripts local. The public
catalogue is for development. Success cannot certify an architectural repair,
unseen transfer, or reduced production cost.

### M5 Replan choice

Run the policy microbenchmark and the scripted behavior pairs from the checkout.

```bash
node benchmark/microbench/m5_replan_choice.mjs
uv run --extra test python -m pytest -q tests/control_plane/test_turn_replan_writeback.py \
  -k 'periodic_replan_and_selected_work_share_one_effect or repeated_periodic_continuation'
uv run --extra test python -m pytest -q tests/test_managed_replan_refresh.py tests/test_native_steward_turn_host.py \
  -k 'selected_managed_work_can_answer or without_a_todo_validator'
```

The first command exercises the TS Quota and Replan owners. It checks ordinary,
cadence, validator scope, fresh and bound work, missing delivery grants,
mixed or incomplete triggers and exhausted budget. It rejects
stale answers, missing evidence of review and attempts to skip mandatory work.
The timed section holds the path fixed and alternates decline and reassess in
ABBA order (50 warmup blocks, 500 measured). It reports compact UTF-8 JSON bytes
and warm qualification latency in microseconds, excluding I/O and serialization.
The shared requirements object and the two proposals are separate payloads.

The second command uses File and SQLite, explicit Quota and scripted Turn
execution, independent arithmetic checks, durable ACK readback, replay and the
next unhinted admission. The third exercises managed Chat preview, launch,
both review choices on each store, and replay of the same submission.
Without a declared check, a managed selection defers to read-only review.
A CLI Turn supplying its own check can still proceed. Scripted answers test
the available choices and their effects. Model preference and long-horizon
utility remain unmeasured.
The existing M5a/M5b workload and identifiers remain unchanged.

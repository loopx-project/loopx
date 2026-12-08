# Redacted DSH Multi-Todo Calibration Observations (2026-12)

This note records the public-safe, redacted pre-board calibration summary for the
four `dsh-loopx-plugin` multi-Todo entries in `catalog.v0.json`, together with
the companion `benchmark_experiment_board_row_v0` board summary
(`dsh-multi-todo-observations-202612.board.json`) used to audit `run_count`,
`matched_pair_count`, primary-metric win/tie/loss counts, and role assignments
via `loopx benchmark golden-cases-curate`.

## Provenance and Confidence Boundary

- **Observation window:** `2026-12-07T00:00:00Z` to `2026-12-08T05:00:00Z`
  (pre-catalog multi-Todo harness validation waves).
- **Comparison protocol:** Same-model matched pairs within each wave (`keep_raw`
  anchor baseline versus `hwm_fold`, `keep_raw_h2`, and `hwm_fold_h2` treatments
  under identical per-task turn/step budgets and deterministic host-side
  verifiers; `claim_scope = "matched_study"`).
- **Exploratory confidence classification:** Raw model trajectories, local logs,
  and sealed host-judge workspace templates remain outside the public repository
  under LoopX benchmark boundary rules
  (`docs/development/good-smokes.md#benchmark-boundaries`). Until a full public
  study bundle is archived alongside canonical Goal `experiment-board` ledgers,
  all four `dsh-loopx-plugin` entries in `catalog.v0.json` carry
  `historical_basis.status = "exploratory"` rather than `"empirical"`.
- **Reproducible curation check:**
  ```bash
  loopx benchmark golden-cases-curate \
    --board-rows-json benchmark/golden-cases/dsh-multi-todo-observations-202612.board.json \
    --catalog-json benchmark/golden-cases/catalog.v0.json
  ```

## Per-Case Matched-Pair Summary (Primary vs. Secondary Metrics)

| Case ID | Catalog Role | Countable Runs | Matched Pairs | Primary Metric (`improved / flat / regressed`) | Observed Primary Range | Secondary Latency / Context Trade-offs |
|---|---|---:|---:|---|---|---|
| `dispatch_routing_plateau_and_yardstick_5todo` | `uplift_discriminator` | `11` (`4` anchors + `7` treatments) | `7` | `heldout_score` (`pts`, higher is better): **`7 / 0 / 0`** | `71.18` to `74.50` pts | Per-arm anchored `peak_context_tokens` savings on this board: `4` `hwm_fold_h2` pairs cut peak context by **`40.85%` to `50.97%`** (`73.85..74.50` pts), while `3` `hwm_fold` pairs cut peak context by **`13.23%` to `25.35%`** (`72.40..72.95` pts). Note: an OOD batch-latency cliff observed when running unfolded `KeepRaw + 5-Stage H2` without batch-runtime proxy penalties comes from a separate unrecorded diagnostic check and is **not** represented or verifiable in `dsh-multi-todo-observations-202612.board.json` (which contains no `keep_raw_h2` dispatch row or OOD latency metric). |
| `graph_motif_and_cut_search_5todo` | `regression_sentinel` | `8` (`2` anchors + `6` treatments) | `6` | `heldout_score` (`pts`, higher is better): **`2 / 0 / 4`** | `48.55` to `79.45` pts | `2` `hwm_fold_h2` pairs improved (`76.80`, `79.45` pts), whereas `2` `hwm_fold` (`61.40`, `68.15` pts) and `2` `keep_raw_h2` (`48.55`, `55.90` pts) pairs regressed when early rollback discarded exploratory motif/cut heuristics on high-variance seeds. |
| `image_resampler_kernel_speedup_5todo` | `regression_sentinel` | `13` (`4` anchors + `9` treatments) | `9` | `heldout_score` (`speedup_x`, higher is better): **`6 / 0 / 3`** | `3.92x` to `8.39x` (`4.36x..4.41x` anchors) | `3` early fixed-threshold pairs (`fixed_h2_a/b/c`) regressed to `3.92x..4.18x` (`29.89%..32.69%` `peak_context_tokens` savings); `6` MAD-calibrated pairs improved: `3` `hwm_fold` pairs reached `5.84x..6.12x` (**`38.37%` to `41.00%`** context savings) and `3` `hwm_fold_h2` pairs reached `7.92x..8.39x` (**`43.80%` to `45.45%`** context savings) at passing PSNR floors. |
| `tier3a_4todo_python_fix_and_e2e` | `regression_sentinel` | `5` (`2` anchors + `3` treatments) | `3` | `todos_done` (`count`, higher is better): **`0 / 3 / 0`** | `4.0` to `4.0` (`4/4` Todos + E2E green) | Primary completion stayed flat at ceiling (`3/3` flat pairs), while anchored secondary `wall_clock_sec` stayed within **`+1.07%` to `+1.55%`** on `2/3` pairs (`hwm_fold`, `hwm_fold_h2`) and regressed **`+24.00%`** (`140.0s -> 173.6s`) on `1/3` pair (`hwm_fold_late_maint`) due to late fold maintenance near closeout. |

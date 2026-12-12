# Redacted DSH Multi-Todo Calibration Observations (2026-12)

This note records the public-safe, redacted pre-board calibration summary for the
four `dsh-loopx-plugin` multi-Todo entries in `catalog.v0.json`, together with
the companion `benchmark_experiment_board_row_v0` board summary
(`dsh-multi-todo-observations-202612.board.json`) used to audit `run_count`,
`matched_pair_count`, primary-metric win/tie/loss counts, and role assignments
via `loopx benchmark golden-cases-curate`.

## Provenance and Confidence Boundary

- **Observation window:** `2026-12-07T00:00:00Z` to `2026-12-08T19:50:00Z`
  (pre-catalog multi-Todo harness validation waves plus post-merge `main` 4-task `2x2` validation on `deepseek-flash`).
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
| `dispatch_routing_plateau_and_yardstick_5todo` | `uplift_discriminator` | `15` (`5` anchors + `10` treatments) | `10` | `heldout_score` (`pts`, higher is better): **`10 / 0 / 0`** | `71.18` to `74.50` pts | Per-arm anchored `peak_context_tokens` deltas across this 54-run board: `5` `hwm_fold_h2` pairs cut peak context by **`39.31%` to `50.97%`** (`72.4514..74.50` pts), `4` `hwm_fold` pairs ranged from **`-0.89%` to `25.35%`** (`72.40..73.8505` pts, with the `355`-step post-merge `73.8505` run essentially flat at `+0.89%` peak context vs its `210,431`-token anchor), and `1` post-merge `keep_raw_h2` pair reached `72.6501` pts (`+0.2449` over `72.4052`, **`2.53%`** context savings). Note: an earlier OOD batch-latency cliff noted when running unfolded 5-Stage H2 without batch-runtime proxy penalties comes from a separate unrecorded diagnostic check and is **not** represented as an OOD latency metric in `dsh-multi-todo-observations-202612.board.json`. |
| `graph_motif_and_cut_search_5todo` | `regression_sentinel` | `13` (`4` anchors + `9` treatments) | `9` | `heldout_score` (`pts`, higher is better): **`4 / 0 / 5`** | `48.55` to `79.7897` pts | Across all `9` pairs, `3` `hwm_fold_h2` pairs all improved (`76.80`, `79.45`, and post-merge `79.7897` vs `79.4709` anchor with **`26.16%`** `peak_context_tokens` savings); `hwm_fold` split `1` post-merge improvement (`79.5937` vs `78.5635`, **`40.95%`** context savings) against `2` pre-merge regressions (`61.40`, `68.15`); and `keep_raw_h2` narrowed from `2` early aggressive-rollback regressions (`48.55`, `55.90`) to near-parity post-merge (`78.4354` vs `78.5635`, `-0.1281` pts, **`6.83%`** context savings). |
| `image_resampler_kernel_speedup_5todo` | `regression_sentinel` | `17` (`5` anchors + `12` treatments) | `12` | `heldout_score` (`speedup_x`, higher is better): **`9 / 0 / 3`** | `3.92x` to `8.8094x` (`4.36x..6.3967x` anchors) | `3` early fixed-threshold pairs (`fixed_h2_a/b/c`) regressed to `3.92x..4.18x` (`30.00%..32.69%` `peak_context_tokens` savings); `9` scale-calibrated pairs improved: `4` `hwm_fold` pairs reached `5.84x..8.8094x` (**`38.37%` to `48.55%`** context savings), `4` `hwm_fold_h2` pairs reached `7.4516x..8.39x` (**`25.41%` to `45.45%`** context savings), and `1` post-merge `keep_raw_h2` pair reached `8.4358x` vs `6.3967x` (**`14.83%`** context savings) at passing PSNR floors. |
| `tier3a_4todo_python_fix_and_e2e` | `regression_sentinel` | `9` (`3` anchors + `6` treatments) | `6` | `todos_done` (`count`, higher is better): **`0 / 6 / 0`** | `4.0` to `4.0` (`4/4` Todos + E2E green) | Primary completion stayed flat at ceiling (`6/6` flat pairs). On pre-merge calibration (`w1..w2`), `wall_clock_sec` shifted **`+1.07%` to `+1.55%`** on `2` pairs and **`+24.00%`** on `hwm_fold_late_maint`; on the full post-merge `2x2` (`w11a`, `100.0` held-out score on all `4` arms), `hwm_fold` and `hwm_fold_h2` cut `peak_context_tokens` by **`24.79%`** and **`12.97%`** (`+107.25%` and `+101.96%` wall-clock over the `257.91s` `keep_raw` baseline), while `keep_raw_h2` used `+24.02%` peak context (`+41.70%` wall-clock). |

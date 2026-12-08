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
| `dispatch_routing_plateau_and_yardstick_5todo` | `uplift_discriminator` | `11` (`4` anchors + `7` treatments) | `7` | `heldout_score` (`pts`, higher is better): **`7 / 0 / 0`** | `71.18` to `74.50` pts | `hwm_fold_h2` reduced peak context tokens by `13%` to `51%`; `keep_raw_h2` without folding incurred a secondary OOD batch-latency SLA cliff when local proxy checks omitted batch runtime penalties. |
| `graph_motif_and_cut_search_5todo` | `regression_sentinel` | `8` (`2` anchors + `6` treatments) | `6` | `heldout_score` (`pts`, higher is better): **`2 / 0 / 4`** | `48.55` to `79.45` pts | Early checkpoint rollback lowered peak context growth but prematurely discarded exploratory motif/cut heuristics on high-variance seeds. |
| `image_resampler_kernel_speedup_5todo` | `regression_sentinel` | `13` (`4` anchors + `9` treatments) | `9` | `heldout_score` (`speedup_x`, higher is better): **`6 / 0 / 3`** | `3.92x` to `8.39x` (`4.38x` baseline) | `3` early pairs regressed under a fixed-unit stall threshold; `6` subsequent pairs under MAD-calibrated 5-Stage H2 + High-Watermark Fold improved up to `8.39x` (`+91.7%`) while cutting peak context by `44.6%` at passing PSNR floors. |
| `tier3a_4todo_python_fix_and_e2e` | `regression_sentinel` | `5` (`2` anchors + `3` treatments) | `3` | `todos_done` (`count`, higher is better): **`0 / 3 / 0`** | `4.0` to `4.0` (`4/4` Todos + E2E green) | Primary completion stayed flat at ceiling (`3/3` flat pairs), while `1/3` treatment pairs incurred secondary wall-clock duration overhead (`duration_ms` `+24%` from late fold maintenance near closeout; `2/3` pairs within `<=3%` duration). |

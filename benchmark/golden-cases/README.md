# Cross-Benchmark Golden Cases Portfolio

This directory holds LoopX's public-safe, cross-benchmark **Golden Cases** seed
catalog (`catalog.v0.json`), validated and queried through `benchmark-toolkit`:

- `loopx benchmark golden-cases-validate --catalog-json benchmark/golden-cases/catalog.v0.json --require-balanced`
- `loopx benchmark golden-cases-curate --goal-id <GOAL_ID> --catalog-json benchmark/golden-cases/catalog.v0.json`
- `loopx benchmark golden-cases-select --catalog-json benchmark/golden-cases/catalog.v0.json --budget-tier short --max-cases 6`

## Design rules

1. **Multi-benchmark & multi-domain diversity:** Cases span seven benchmark
   families (`edgebench`, `frontiercs2`, `lhtb`, `swe-marathon`, `deepswe`,
   `widesearch`, `microbench`) across systems optimization, discrete planning,
   quantitative modeling, formal verification, multi-crate Rust reconstruction,
   large-repo refactoring, protocol implementation, database internals,
   terminal research, and multi-source table synthesis.
2. **Anti-cherry-picking by construction:** Every non-smoke `matched_study`
   slice pairs `uplift_discriminator` and `capability_probe` tasks with explicit
   `regression_sentinel` tasks (`frontiercs2:batch_local_counting`,
   `lhtb:duckdb-optimizer-closure`, `swe-marathon:excel-clone`,
   `edgebench:vliw_kernel_optimization`) where naive harness overhead or
   unproductive continuation historically degraded outcomes or caused idle churn.
3. **Evolving from evidence without hiding losses:** When `golden-cases-curate`
   observes new countable regressions or concentration drift on an experiment
   board, update `catalog.v0.json` by adding or reclassifying sentinels rather
   than pruning low-scoring tasks.
4. **No runner or score authority:** `catalog.v0.json` contains only public-safe
   task identifiers, signal axes, budget tiers, and redacted historical
   rationales. Benchmark-family runners, verifiers, and `experiment-board` rows
   retain execution and score authority.

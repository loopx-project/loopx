# Kernel registration audit

[Verify Tree](../../verify-tree-v0.md) at `fc2e836403` on 2026-12-30.
Count tracked files with `git ls-files 'regression/*.lean' 'regression/*Parity.mjs'`.
There are 53 Lean files and 12 parity drivers. Searching for literal
`regression/` paths in `pack_loopx.ts` finds four Lean references and no
drivers. This counts references, not executed checks. A passing drift guard
does not yet establish full registration.

| Phase | Single local run with Node 24.24.0 | Passed | Wall time reported by Node |
| --- | --- | ---: | ---: |
| Pack | `node --test tests/control_plane_ts/verify_tree_packs.test.ts` | 3/3 | 197 ms |
| Drift | `node --test tests/control_plane_ts/verify_tree_drift_guard.test.ts` | 12/12 | 2,662 ms |

The initial sparse checkout omitted `benchmark/microbench/scenarios.py`
and correctly failed one drift check. The table includes that tracked input.
These runs give no speedup estimate. A separate run of
`node regression/LifetimeParity.mjs` with Lean 4.22.0 verified 15 SQLite
observations for [the lifetime contract](../../atomic-kernel-verification-v0.md) §12.
This does not qualify production migration. In particular, `LifetimeParity.mjs` creates its own schema and
executes its own SQL. Treat it as `spec_prototype` until the check exercises
the production write path.

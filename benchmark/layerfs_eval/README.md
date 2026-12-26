# LoopX × LayerFS Multi-Agent Exploration Evaluation Harness (RFC #7405 / Issue #7406)

Offline, zero-dependency (pure Python stdlib) implementation of the M0–M3 evaluation contracts defined in
[`docs/architecture/rfcs/layerfs-engineering-exploration-evaluation-v0.md`](../../docs/architecture/rfcs/layerfs-engineering-exploration-evaluation-v0.md).

## What this harness delivers

- **M0 (`fixture_m0.py`)**: `#6869`-shaped spend-ledger fixture reproducing the fail-open defect (`unreadable / malformed / truncated` JSONL events silently dropped), paired with an independent 6-invariant oracle verifying fail-closed admission without blanket permanent throttling.
- **M1 (`providers.py`, `conformance.py`)**: Pluggable `WorkspaceProvider` protocol with `InMemorySnapshotProvider` (content-addressed, append-only history, zero LWW silent overwrite) and `LocalWorktreeProvider` (isolated temporary copies keeping controller metadata outside the agent tree). Both providers refuse reusing a workspace ID that still holds uncommitted dirty edits, `UNKNOWN` lost-reply state, or interrupted state until explicitly cleared via `discard(workspace_id)`, and reset cached working entries consistently on clean workspace replacement. Deterministic **A1–A4** checks cover fidelity (modes, symlinks, ignored outputs), conflict refusal, lost-reply `UNKNOWN` (no blind replay), receiver handoff consuming scoped negative findings, and clean-checkout oracle replay.
- **M2/M3 (`matrix_eval.py`)**: Controlled 6-cell matrix (`native / passive / governed × worktree / layerfs`) with complete attempt cost accounting, paired difference-of-differences attribution with bootstrap 95% CI, explicit `inconclusive` guard when CI spans zero, break-even branch estimator, and RSI evidence-to-adoption lineage metrics.

## Boundary note

The `matrix` CLI subcommand runs a **synthetic pipeline smoke demo** (`synthetic-pipeline-smoke-not-real-uplift`) solely to verify schema, budget checks, and statistical calculations. It makes **no claim** of real model uplift or live LayerFS benchmark performance.

## Run locally

```bash
python -m benchmark.layerfs_eval.cli m0
python -m benchmark.layerfs_eval.cli conformance --provider layerfs-sim
python -m benchmark.layerfs_eval.cli conformance --provider worktree
python -m benchmark.layerfs_eval.cli matrix --format markdown
pytest benchmark/tests/test_layerfs_eval.py -v
```

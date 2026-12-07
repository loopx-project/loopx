# VerifyTree Test Suites (`tests/verify_tree/`)

`tests/verify_tree/` holds the **L0/L1 public core VerifyTree suites** for `loopx-project/loopx`. High-density cross-state-machine private suites (`L2_private_deep`) and held-out evaluations (`L3_held_out`) live in the separate private repository `loopx-project/loopx-verify-trees` and are pinned via optional external pack bindings—never via Git Submodules.

## 3-Tier Distribution

1. **L0/L1 Public Core Suites (7 suites in `tests/verify_tree/`):**
   - `test_nextgen_portable_contract_tree.py` — rewrite-portable CLI black-box contracts
   - `test_nextgen_cli_entrypoint_tree.py` — CLI entrypoint, routing, and exit contracts
   - `test_nextgen_quota_settlement_tree.py` — quota reservation, spend, and idempotent settlement
   - `test_nextgen_turn_driver_executor_tree.py` — turn driver and executor boundary invariants
   - `test_nextgen_context_delivery_tree.py` — context delivery and source-binding contracts
   - `test_nextgen_coordination_hooks_tree.py` — coordination hook contracts
   - `test_nextgen_projection_output_budget_tree.py` — projection output budget invariants
2. **L2 Private Deep Suites (`L2_private_deep`, pack `loopx-core-deep`):**
   - Hosted in `loopx-project/loopx-verify-trees` and pinned by exact git commit SHA (`pinned_revision`) and manifest digest (`manifest_sha256`) in `external_pack_bindings.json`.
   - Narrow minimal fault/integration counterexamples for public regressions remain in regular `tests/` (for example, Steward crash/lease counterexamples in `tests/test_native_steward_reports.py` and `tests/test_native_steward_monitor.py`).
3. **L3 Held-Out Evaluation (`L3_held_out`):**
   - Hosted in `loopx-project/loopx-verify-trees` and referenced in public reviews only via public-safe attestation summaries.

## Running as an Ordinary External Contributor

No private repository access is required to run the public VerifyTree suite:

```sh
pytest -q tests/verify_tree/
```

When `LOOPX_PRIVATE_VERIFY_TREES_DIR` is unset or empty, `tests/control_plane/test_external_verify_tree_pack_mount_contract.py` resolves `external_pack_bindings.json` cleanly and records the typed unmounted status `skipped_unmounted_public_contributor`—it neither fails nor fakes a `passed` result for the unmounted private pack.

## Optional Private Pack Mount Contract (`LOOPX_PRIVATE_VERIFY_TREES_DIR`)

Maintainers with access to `loopx-project/loopx-verify-trees` may mount a local checkout by setting `LOOPX_PRIVATE_VERIFY_TREES_DIR` to the checkout root directory:

```sh
LOOPX_PRIVATE_VERIFY_TREES_DIR=/path/to/loopx-verify-trees pytest -q tests/verify_tree/ tests/control_plane/test_external_verify_tree_pack_mount_contract.py
```

When `LOOPX_PRIVATE_VERIFY_TREES_DIR` is set, the mount contract fails closed unless:

1. The directory exists and is a valid Git repository checkout.
2. `git rev-parse HEAD` matches `pinned_revision` in `external_pack_bindings.json`.
3. The SHA-256 digest of `packs/loopx-core-deep/manifest.json` matches `manifest_sha256` in `external_pack_bindings.json`.

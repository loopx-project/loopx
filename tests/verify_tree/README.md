# VerifyTree Test Suites (`tests/verify_tree/`)

`tests/verify_tree/` holds the **L0/L1 public core VerifyTree suites** for `loopx-project/loopx`. Deep cross-state-machine private suites (`L2_private_deep`) and held-out evaluations (`L3_private_eval`) live in the separate private repository `loopx-project/loopx-verify-trees` and are declared via optional external pack bindings—never via Git Submodules.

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
   - Hosted out-of-tree in `loopx-project/loopx-verify-trees` and declared in `external_pack_bindings.json` by pack identity (`pack_id`, `repository`, `tier`, `mount_env_var`, `manifest_relpath`).
   - `pinned_revision` and `manifest_sha256` are **optional** and omitted from default public bindings so routine iteration in `loopx-project/loopx-verify-trees` does not require lockstep public commits; release lockfiles or attestations may still specify them for strict SHA pinning.
   - Narrow minimal fault/integration counterexamples for public regressions remain in regular `tests/` (for example, Steward crash/lease counterexamples in `tests/test_native_steward_reports.py` and `tests/test_native_steward_monitor.py`).
3. **L3 Held-Out Evaluation (`L3_private_eval`):**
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

1. The directory exists and is a valid Git repository checkout (reporting observed `HEAD` for provenance).
2. `packs/loopx-core-deep/manifest.json` exists, parses as a valid JSON object matching `pack_id` and `tier`, and validates either:
   - **`domain_verify_tree_pack_manifest_v1`**: explicit non-empty `suites` list with existing suite files (verifying any declared per-suite SHA-256 checksums and reporting raw manifest SHA-256), or
   - **`domain_verify_tree_pack_manifest_v2`** (zero-conflict directory discovery): declares `suite_discovery` (`dir`, `pattern`, optional `allow_empty`) instead of a central `suites` array, discovers `*.py` suites and `_*.py` helpers strictly inside the pack boundary (failing closed on symlink escapes, unmatched `.py` files, or empty discovery unless `allow_empty: true`), and reports the canonical SHA-256 over the manifest and discovered files.
3. If `pinned_revision` and/or `manifest_sha256` are explicitly set on the binding (e.g., in a release lockfile), `git rev-parse HEAD` and/or the manifest SHA-256 digest match those pins exactly.

# VerifyTree Test Suites (`tests/verify_tree/`)

`tests/verify_tree/` holds the **L0/L1 public core VerifyTree suites** for `loopx-project/loopx`. Deep cross-state-machine private suites (`L2_private_deep`) and held-out evaluations (`L3_private_eval`) live in the separate private repository `loopx-project/loopx-verify-trees` and are declared via optional external pack bindings—never via Git Submodules.

## 3-Tier Distribution

Use the [good smoke guide](../../docs/development/good-smokes.md) to decide
what contributors can reproduce from this repository. The labels below
describe distribution. The [VerifyTree design](../../docs/architecture/rfcs/verify-tree-v0.md)
also uses levels to trace a goal to a journey, invariant and counterexample.
A leaf counterexample can belong in a public test. Choose when to run it
separately from where it lives.

下列层级区分验证材料的分发范围。验证树从目标追踪到场景、不变量和反例，
叶子上的关键反例也可以放在公仓。运行频率另按风险和成本决定。

1. **L0/L1 Public Core Suites in `tests/verify_tree/`:**
   - `test_nextgen_portable_contract_tree.py` — rewrite-portable CLI black-box contracts
   - `test_nextgen_cli_entrypoint_tree.py` — CLI entrypoint, routing, and exit contracts
   - `test_nextgen_quota_settlement_tree.py` — quota reservation, spend, and idempotent settlement
   - `test_nextgen_turn_driver_executor_tree.py` — turn admission, managed worktree scope, wait and revision handling across Quota and Turn, command validation, completion and replay via CLI and HTTP
   - `test_nextgen_context_delivery_tree.py` — context delivery and source-binding contracts
   - `test_nextgen_coordination_hooks_tree.py` — coordination hook contracts
   - `test_nextgen_projection_output_budget_tree.py` — projection output budget invariants
2. **L2 Private Deep Suites (`L2_private_deep`, pack `loopx-core-deep`):**
   - Hosted out-of-tree in `loopx-project/loopx-verify-trees` and declared in `external_pack_bindings.json` by pack identity (`pack_id`, `repository`, `tier`, `mount_env_var`, `manifest_relpath`).
   - `pinned_revision` and `manifest_sha256` are **optional** and omitted from default public bindings so routine iteration in `loopx-project/loopx-verify-trees` does not require lockstep public commits; release lockfiles or attestations may still specify them for strict SHA pinning.
   - Narrow minimal fault/integration counterexamples for public regressions remain in regular `tests/` (for example, Steward crash/lease counterexamples in `tests/test_native_steward_reports.py` and `tests/test_native_steward_monitor.py`).
3. **L3 Held-Out Evaluation (`L3_private_eval` or `L3_held_out`):**
   - Hosted in `loopx-project/loopx-verify-trees` and referenced in public reviews only via public-safe attestation summaries.

For a public bug found in a private matrix, reproduce the failure with
synthetic data and keep the minimal assertion here or in a regular test.
Leave the original cases, inputs and evaluator output private. A skipped
mount check proves nothing about private coverage. Follow the
[release requirements](../../docs/development/testing-and-quality.md)
when qualifying a release.

私仓发现公开缺陷时，用合成数据在公开套件或普通测试中保留最小反例。
原始样本、输入和评测输出留在私仓。未挂载时如实报告跳过，发布验收另按发布规则执行。

## App messages mirrored to a private Lark conversation

[The public cases](lark_app_projection.json) start after the original Lark
reply and two HTTP turns with identical input and distinct IDs. Count actual
send requests before provider deduplication and verified messages in the
outbox, both cumulatively from this point.

- Hide the first mirrored message for two passes. Restore visibility and
  verify the same receipt. Disconnect the binding before the remaining
  messages can be sent. The worker clock advances to the next discovery
  pass on a warm cache, so this case does not measure polling latency.
- In a fresh session, replace the app identity and restart the delivery
  worker. After three passes with no sends, restore the original identity.
  Match both input/answer pairs in HTTP history to four distinct receipts
  in the original chat, in order. An idle replay must leave them unchanged.

Neither case may start more model work. Run both with
`uv run --extra test python -m pytest tests/test_lark_private_conversations.py -k app_projection`.

## Steward report delivery after a partial read

[The public fixture](steward_report_grants.json) starts with two authorized
Goals. Only one yields readable evidence. Freeze the report and the identities
of both Goals. In the replacement case, also authorize a third Goal after
generation. Check delivery eligibility before the change, then remove the
unread Goal or replace it with a different instance under the same name.
Neither change permits a send. Restore the original grant. In the replacement
case, repeat the substitution immediately after the first part succeeds.
The next poll must leave the remaining parts unsent and the cursor unset.
Restore the grant again and resume only the missing parts. For both cases,
count requests before provider deduplication. Require one request per part,
one complete publication to the original audience and a stable cursor on replay.

The native adapter uses SQLite and synthetic model and message transports.
Run it with `uv run --extra test python -m pytest tests/test_native_steward_reports.py -k partial_read_coverage`.

## Steward report recovery

[The four recovery cases](steward_report_recovery.json) use a daily schedule
and a synthetic host. Keep the original request and report window fixed across
recovery. An idle poll after recovery must produce no further calls or sends.

- For `quota`, refuse the first local report before any work takes effect.
  Keep the allowance unavailable for one poll, then restore it and accept or
  refuse the retry. Count both attempts on the same thread. After success,
  the next day starts a fresh report without a recovery request.
- For `replan`, deliver the first day's report, then defer the next report
  before model execution. Count model calls from that refusal onward.
  A supported plan commits once and allows one report to reach the original
  audience. With evidence references removed, validation must fail before
  writing state or spending quota. Keep the Todo open and the first report
  intact. Publications count whole reports across all message parts.

Run the SQLite adapter with
`uv run --extra test python -m pytest tests/test_native_steward_reports.py -k 'report_quota_failure or report_pump_replans'`.

## Running as an Ordinary External Contributor

No private repository access is required to run the public VerifyTree suite:

```sh
pytest -q tests/verify_tree/
```

When `LOOPX_PRIVATE_VERIFY_TREES_DIR` is unset or empty, `tests/control_plane/test_external_verify_tree_pack_mount_contract.py` resolves `external_pack_bindings.json` cleanly and records the typed unmounted status `skipped_unmounted_public_contributor`—it neither fails nor fakes a `passed` result for the unmounted private pack.

## Interrupted Steward reports (SYS-3, J10)

[steward_publication.json](steward_publication.json) gives the expected
effects for one due report. The reviewed route uses File and SQLite.
The direct route keeps the SQLite case where the first attempt writes
the report and commits the coverage cursor before losing the response.

| Reviewed route | State to read back before continuing |
| --- | --- |
| Review response lost | One open review and no complete message |
| Interrupted before cursor commit | The same review and one complete message in the original session |
| Cursor response lost | The same review and message, with coverage through the due time |

Restart the controller at each boundary using the same store. Verify that
the generation and original Turn remain unchanged, the model starts once,
and quota is charged once. After recovery, poll again and check that the
session reports verified publication with the original message ID.

Run the public fixture with the native report adapter and synthetic model.

```sh
uv run --extra test python -m pytest -q tests/test_native_steward_reports.py -k report_publication_recovery
```

## Delegated lease replay (VT-TURN-DRIVER-06)

Run the portable CLI contract and its real Host process check from the checkout:

```sh
uv run --extra test python -m pytest -q tests/verify_tree/test_nextgen_turn_driver_executor_tree.py -k vt_turn_driver_06
uv run --extra test python -m pytest -q tests/control_plane/test_leased_host_process.py
```

On both File and SQLite, renew a lease, release it and acquire the same Todo
again with the same owner and a new execution key. Replaying the first two
operations returns the original receipts. After each replay, `task-lease inspect`
must still report the second execution as active, with its key, epoch and
version unchanged. Checking only the owner or the active flag misses a stale
renewal receipt.

The process check exercises the launch boundary. The old Host must leave no
launch marker after release or reacquisition. Separate healthy and revoked
Hosts share a real proof interval while using independent authority stores.
Only the revoked Host should stop at the periodic check.

## Managed checkout access (VT-TURN-DRIVER-07)

```sh
uv run --extra test python -m pytest -q tests/verify_tree/test_nextgen_turn_driver_executor_tree.py -k vt_turn_driver_07
```

The test drives Chat over loopback HTTP with a synthetic Codex host. On File
and SQLite, compare the policy received at `turn/start` with the checkout,
validation result and quota ledger after replay. The [coordination
scope](../../docs/state-interaction-model.md) helps detect conflicting work.
The Loop permission and host policy determine access for the admitted task.

| Case | Expected result after replay |
| --- | --- |
| Workspace write with a repository or docs-only coordination scope | Only the independent checkout is writable. The introduction passes validation and the Todo incurs one charge. |
| Read-only member with a repository-wide scope | No writable roots, file edit, state writeback or charge. |
| Uncommitted edit | Validation passes, integration fails and no charge or peer reply is published. |
| Review after a committed edit | The same session switches to read-only review and returns the follow-up once. |

## Optional Private Pack Mount Contract (`LOOPX_PRIVATE_VERIFY_TREES_DIR`)

Maintainers with access to `loopx-project/loopx-verify-trees` may mount a local checkout by setting `LOOPX_PRIVATE_VERIFY_TREES_DIR` to the checkout root directory:

```sh
LOOPX_PRIVATE_VERIFY_TREES_DIR=/path/to/loopx-verify-trees pytest -q tests/verify_tree/ tests/control_plane/test_external_verify_tree_pack_mount_contract.py
```

When `LOOPX_PRIVATE_VERIFY_TREES_DIR` is set, the mount contract fails closed unless:

1. The directory exists and is a valid Git repository checkout (reporting observed `HEAD` for provenance).
2. `packs/loopx-core-deep/manifest.json` exists, parses as a valid JSON object matching `pack_id` and `tier`, and validates as **`domain_verify_tree_pack_manifest_v2`** (zero-conflict directory discovery): declares `suite_discovery` (`dir`, `pattern`, optional `allow_empty`) instead of a central `suites` array, discovers `*.py` suites and `_*.py` helpers strictly inside the pack boundary (failing closed on symlink escapes, unmatched `.py` files, or empty discovery unless `allow_empty: true`), and reports the canonical SHA-256 over the manifest and discovered files.
3. If `pinned_revision` and/or `manifest_sha256` are explicitly set on the binding (e.g., in a release lockfile), `git rev-parse HEAD` and/or the manifest SHA-256 digest match those pins exactly.

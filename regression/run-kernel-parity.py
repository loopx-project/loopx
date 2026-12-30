"""Run public kernel checks from a source checkout, with the CI interpreter."""

import os
from pathlib import Path
import shlex
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def run(*command: str, **flags: str) -> None:
    print("+", shlex.join(command), flush=True)
    subprocess.run(command, cwd=ROOT, env={**os.environ, **flags}, check=True)


def main() -> None:
    # Narrow opt-in convention. Other regression scripts can run real hosts.
    adapters = sorted((ROOT / "regression").glob("*Parity.mjs"))
    if not adapters:
        raise RuntimeError("Missing kernel parity adapters")
    for adapter in adapters:
        run("node", f"regression/{adapter.name}")
    for adapter in sorted((ROOT / "regression").glob("*Parity.py")):
        run(sys.executable, "-m", f"regression.{adapter.stem}")

    run("lean", "-DwarningAsError=true", "regression/CrashRecovery.lean")
    run("lean", "-DwarningAsError=true", "regression/AcceptanceGateFiles.lean")

    ts = "tests/control_plane_ts"
    run(
        "node",
        "--test",
        f"{ts}/quota_spend_commit.test.ts",
        f"{ts}/quota_void_commit.test.ts",
        LOOPX_TEST_NATIVE_LEAN="1",
    )
    run(
        "node",
        "--test",
        "--test-name-pattern=revision-bound adoption",
        f"{ts}/leased_continuation.test.ts",
        LOOPX_TEST_NATIVE_LEAN="1",
    )
    run(
        "node",
        "--test",
        "--test-name-pattern=retained gate evidence|evolution preserves",
        f"{ts}/goal_acceptance_tree.test.ts",
    )
    run(
        "node",
        "--test",
        "--test-name-pattern=sealed leaf|paired measurement|single-arm measurement|two-arm baseline",
        f"{ts}/goal_acceptance_tree_runner.test.ts",
    )
    run(
        "node",
        "--test",
        "--test-name-pattern=supersede links existing work|completion resolves linked work|terminal review and validation|successor triangle",
        f"{ts}/authority_store.test.ts",
        f"{ts}/sqlite_authority_store.test.ts",
    )
    run(
        "node",
        "--test",
        f"{ts}/acceptance_deadlines.test.ts",
        f"{ts}/native_compaction_fold_handoff.test.ts",
    )
    run("node", "--test", f"{ts}/replan_dependency_race.test.ts")

    py = "tests/control_plane"
    pytest = (sys.executable, "-m", "pytest", "-q")
    run(
        *pytest,
        f"{py}/test_goal_acceptance_tree_cli.py",
        "-k",
        "missing_sealed_sample or high_jitter_baseline or run_tree_tolerates",
    )
    run(
        *pytest,
        f"{py}/test_verify_tree_release_invariants.py",
        "-k",
        "turn_settlement_and_quota_spend_idempotent_replay",
    )
    # Keep the durable counter, Host decision and journal observations together.
    run(
        *pytest,
        f"{py}/test_project_registry_codec.py",
        f"{py}/test_first_party_host_runtime.py",
        LOOPX_TEST_NATIVE_LEAN="1",
    )
    run(*pytest, f"{py}/test_quota_ledger_integrity.py")
    run(*pytest, f"{py}/test_settlement_receipt_race.py", LOOPX_TEST_NATIVE_LEAN="1")
    run(
        *pytest,
        f"{py}/test_quota_authority_settlement_journey.py",
        "-k",
        "spend_index_conflict or duplicate_indexed_debit or prepared_turn_retry_after_index_refresh or "
        "two_turns_share_last_slot or spend_receipt_publication or "
        "heartbeat_rechecks_lease or spend_preview_after_agent_rejoin or "
        "direct_spend_uses_the_preview_authority or quota_policy_writer_waits_for_the_debit or "
        "refresh_cannot_relabel_observed_usage or default_refresh_spend_conflict or "
        "returned_command_settles_and_repairs_receipts_without_another_debit or "
        "spend_cli_exit_at_receipt or refresh_retry_cannot or recreated_goal_has_its_own",
        LOOPX_TEST_NATIVE_LEAN="1",
    )
    run(*pytest, f"{py}/test_quota_spend_source_route.py")
    run(*pytest, f"{py}/test_quota_rollout_sync.py", LOOPX_TEST_NATIVE_LEAN="1")
    run(
        *pytest,
        f"{py}/test_canonical_dependency_execution.py",
        LOOPX_VERIFY_REPLAN_LEAN="1",
    )
    run(
        *pytest,
        f"{py}/test_goal_acceptance_cli.py",
        "-k",
        "run_tree or replanning_does_not",
    )
    run(
        *pytest,
        f"{py}/test_canonical_handoff_invariants.py::test_gate_auto_acquire_replaces_released_generation",
        f"{py}/test_canonical_lease_acquire.py::test_public_acquire_renew_complete_and_retired_retry",
        f"{py}/test_todo_lifecycle_authority_config.py::test_todo_cli_emits_delegated_override_receipt",
        LOOPX_TEST_LEAN="lean",
    )
    run(*pytest, f"{py}/test_native_compaction_fold_handoff.py")
    if (ROOT / "regression/FoldParity.mjs").is_file():
        run(
            *pytest,
            f"{py}/test_semantic_unit_fold_hooks.py",
            "-k",
            "constrains_fold_to_covered or carries_pending_obligations or emits_consumes_and_replays_once",
            LOOPX_TEST_NATIVE_LEAN="1",
        )
    if (ROOT / "regression/TreeRunParity.mjs").is_file():
        run(
            "node",
            "--test",
            "--test-name-pattern=run commit pins",
            f"{ts}/goal_acceptance_authority.test.ts",
        )
    if (ROOT / py / "test_quota_sync_replay.py").is_file():
        run(*pytest, f"{py}/test_quota_sync_replay.py", LOOPX_TEST_NATIVE_LEAN="1")
    if (ROOT / "regression/CaptureCursorParity.py").is_file():
        run(
            *pytest,
            f"{py}/test_context_read_reference.py",
            "-k",
            "capture_cursor or missing_terminal_cursor",
        )
    run(
        *pytest,
        f"{py}/test_turn_interruption_recovery.py",
        "-k",
        "before_effect or spend_native or spend_run_only or retired or revoked or normal_export or "
        "spend_preview_rejects_recreation",
        LOOPX_TEST_NATIVE_LEAN="1",
        LOOPX_VERIFY_RECOVERY_LEAN="1",
    )
    run(
        *pytest,
        f"{py}/test_goal_activation.py::test_delete_stopped_goal_recovers_interrupted_registry_commit",
    )


if __name__ == "__main__":
    main()

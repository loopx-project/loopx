"""Maintenance and rejected writes cannot conceal an admitted Turn's debt."""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime
from test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, TODO_ID, TURN_ID, ALTERNATIVE_TODO_ID,
    _heartbeat_receipt_count, _initialize_fixture_authority,
    _run_cli as _orig_run_cli, _run_generated_cli as _orig_run_generated_cli,
    _spend_run_count, _write_fixture, read_cli_policy_payload,
)


@pytest.fixture(scope="module", autouse=True)
def _isolate_effect_runtime_for_module():
    from loopx.control_plane.effect_runtime import restart_effect_runtime

    restart_effect_runtime(wait_for_exit=True)
    try:
        yield
    finally:
        restart_effect_runtime(wait_for_exit=True)


def _invoke_loopx_entrypoint(argv: list[str], *, cwd: Path | None = None) -> tuple[int, str, str]:
    import contextlib
    import io
    from loopx.entrypoint import main as entrypoint_main

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    previous_cwd = Path.cwd() if cwd is not None else None
    try:
        if cwd is not None:
            os.chdir(cwd)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                exit_code = entrypoint_main(argv)
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    exit_code = 0
                elif isinstance(code, int):
                    exit_code = code
                else:
                    stderr_buf.write(str(code))
                    exit_code = 1
    finally:
        if previous_cwd is not None:
            os.chdir(previous_cwd)
    return (int(exit_code) if isinstance(exit_code, int) else 0), stdout_buf.getvalue(), stderr_buf.getvalue()


def _run_cli(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path | None = None,
    raw_guard: bool = True,
    via_subprocess: bool = False,
):
    if via_subprocess:
        kwargs = {"raw_guard": raw_guard}
        if cwd is not None:
            kwargs["cwd"] = cwd
        return _orig_run_cli(registry_path, runtime, *args, **kwargs)
    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    rc, stdout, stderr = _invoke_loopx_entrypoint(
        ["--registry", str(registry_path), "--runtime-root", str(runtime), "--format", "json", *args],
        cwd=cwd,
    )
    assert stdout.strip(), stderr
    return rc, json.loads(stdout)


def _run_generated_cli(
    command: str,
    *,
    registry_path: Path,
    cwd: Path | None = None,
    via_subprocess: bool = False,
):
    if via_subprocess:
        kwargs = {"registry_path": registry_path}
        if cwd is not None:
            kwargs["cwd"] = cwd
        return _orig_run_generated_cli(command, **kwargs)
    argv = shlex.split(command)
    assert argv[0] in {"loopx", str(Path(sys.executable).parent / "loopx")}
    if "--registry" not in argv:
        argv[1:1] = ["--registry", str(registry_path)]
    rc, stdout, _stderr = _invoke_loopx_entrypoint(argv[1:], cwd=cwd)
    return rc, read_cli_policy_payload(stdout, returncode=rc)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile", ["codex_app_heartbeat", "codex_app_ssh_goal"])
def test_unadmitted_explicit_turn_does_not_report_settlement_debt(tmp_path, monkeypatch, provider, profile):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease", leases=[])
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--runtime-profile", profile,
        *binding, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID, cwd=project)
    assert rc == 0 and guard["execution_preparation"]["state"] == "claim_required", guard
    assert not guard["normal_delivery_allowed"], guard
    receipts = _heartbeat_receipt_count(runtime, TURN_ID)
    refresh = ["refresh-state", *binding, "--classification", "local_upgrade_status_updated",
        "--delivery-outcome", "surface_only", "--no-global-sync", "--suppress-external-sinks"]
    # A bound candidate is not admitted work, even when the caller names it.
    rc, refused = _run_cli(registry, runtime, *refresh, "--todo-id", TODO_ID,
        "--turn-instance-id", TURN_ID, cwd=project)
    assert rc == 1 and not refused["appended"], refused
    assert "settlement_recovery" not in refused, refused
    assert "settlement_recovery_error" not in refused, refused
    for turn_args, expected_rc in [([], 0), (["--turn-instance-id", TURN_ID], 1)]:
        rc, maintained = _run_cli(registry, runtime, *refresh, *turn_args, cwd=project)
        # A Turn without its work binding remains a refused refresh.
        assert rc == expected_rc and maintained["appended"] == (expected_rc == 0), maintained
        assert "settlement_recovery" not in maintained, maintained
    assert _heartbeat_receipt_count(runtime, TURN_ID) == receipts
    assert _spend_run_count(runtime) == 0
    # Claiming and rechecking the same Turn can positively admit its work.
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    rc, claimed = _run_cli(registry, runtime, "todo", "claim", *binding,
        "--claimed-by", AGENT_ID, "--todo-id", TODO_ID, cwd=project)
    assert rc == 0 and claimed["execution_managed"], claimed
    rc, ready = _run_cli(registry, runtime, "quota", "should-run", "--runtime-profile", profile,
        *binding, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID, cwd=project)
    assert rc == 0 and ready["normal_delivery_allowed"], ready
    assert ready["heartbeat_receipt"]["settlement_identity"] == identity
    rc, maintained = _run_cli(registry, runtime, *refresh, cwd=project)
    assert rc == 0 and maintained["settlement_recovery"]["settlement_identity"] == identity, maintained
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("handoff_mode", ["soft_claim", "hard_lease"])
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile,spend_source", [("codex_app_heartbeat", "heartbeat"), ("codex_app_ssh_goal", "visible-goal")])
def test_rejected_write_and_upgrade_state_recover_original_turn_once(
    tmp_path, monkeypatch, provider, profile, spend_source, handoff_mode,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode=handoff_mode, leases=[])
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID]
    refresh = ["refresh-state", *binding, "--no-global-sync", "--suppress-external-sinks"]
    maintenance = [*refresh, "--classification", "local_upgrade_status_updated", "--delivery-outcome", "surface_only"]
    rc, setup = _run_cli(registry, runtime, *maintenance, cwd=project)
    assert rc == 0 and setup["ok"] and "settlement_recovery" not in setup, setup
    guard_args = ["quota", "should-run", "--runtime-profile", profile, *binding,
        "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, *guard_args, cwd=project)
    if handoff_mode == "hard_lease":
        assert rc == 0 and guard["execution_preparation"]["state"] == "claim_required", guard
        prepared_identity = guard["heartbeat_receipt"]["settlement_identity"]
        rc, claim = _run_cli(registry, runtime, "todo", "claim", *binding,
            "--claimed-by", AGENT_ID, "--todo-id", TODO_ID, cwd=project)
        assert rc == 0 and claim["execution_managed"], claim
        rc, guard = _run_cli(registry, runtime, *guard_args, cwd=project)
        assert guard["heartbeat_receipt"]["settlement_identity"] == prepared_identity
    assert rc == 0 and guard["normal_delivery_allowed"], guard
    assert guard["interaction_contract"]["cli_channel"]["quota_spend_source"] == spend_source
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    receipts = _heartbeat_receipt_count(runtime, TURN_ID)

    # The original incident omitted --turn-instance-id, then wrote surface_only.
    rc, refused = _run_cli(registry, runtime, *refresh, "--todo-id", TODO_ID,
        "--classification", "verified_delivery", "--delivery-outcome", "outcome_progress", cwd=project)
    assert rc == 1 and not refused["appended"], refused
    assert "turn_instance_id" in refused["error"]
    recovery = refused["settlement_recovery"]
    assert recovery["required"] and recovery["settlement_identity"] == identity
    assert recovery["settlement_progress"]["next_step"] == "durable_writeback"
    assert "settlement_owed" not in recovery
    rc, surface = _run_cli(registry, runtime, *maintenance, cwd=project)
    assert rc == 0 and surface["appended"], surface
    assert surface["settlement_recovery"] == recovery
    assert "settlement_identity" not in surface  # This update is not a Turn writeback.
    assert _spend_run_count(runtime) == 0 and _heartbeat_receipt_count(runtime, TURN_ID) == receipts
    from loopx.state_refresh import render_state_refresh_markdown
    assert TURN_ID in render_state_refresh_markdown(surface)
    assert recovery["next_cli_actions"][0] in render_state_refresh_markdown(surface)

    # A conflicting selection is never silently repaired to a different work item.
    rc, foreign = _run_cli(registry, runtime, *refresh, "--todo-id", ALTERNATIVE_TODO_ID,
        "--turn-instance-id", TURN_ID, "--delivery-outcome", "outcome_progress", cwd=project)
    assert rc == 1 and "settlement_recovery" not in foreign, foreign
    assert "binding" in foreign["settlement_recovery_error"]
    rc, other_agent = _run_cli(registry, runtime, "refresh-state", "--goal-id", GOAL_ID,
        "--agent-id", "another-agent", "--classification", "other_lane_status", "--delivery-outcome", "surface_only",
        "--no-global-sync", "--suppress-external-sinks", cwd=project)
    assert "settlement_recovery" not in other_agent

    # Execute the emitted recovery, not a hand-constructed replacement identity.
    assert "--complete-turn" not in shlex.split(recovery["next_cli_actions"][0])
    rc, recovered = _run_generated_cli(
        recovery["next_cli_actions"][0], registry_path=registry, cwd=project,
        via_subprocess=(provider == "sqlite" and handoff_mode == "hard_lease"),
    )
    assert rc == 0 and recovered["normal_delivery_allowed"], recovered
    assert recovered["heartbeat_receipt"]["settlement_identity"] == identity
    assert _heartbeat_receipt_count(runtime, TURN_ID) == receipts
    command = next(action for action in recovered["interaction_contract"]["cli_channel"]["next_cli_actions"]
        if "refresh-state" in shlex.split(action))
    command = command.replace("<validated_progress>", "verified_delivery").replace("<scale>", "implementation").replace("<outcome>", "outcome_progress")
    command += " --format json --no-global-sync --suppress-external-sinks"
    assert "--turn-instance-id" in shlex.split(command), command
    assert "<" not in shlex.join(shlex.split(command)), command
    # Interrupt the generated combined operation between writeback and debit.
    # Maintenance must recover this partial commit without rewriting progress.
    from loopx.cli import main
    from loopx.cli_commands import refresh_settlement
    def unavailable_child(argv, **kwargs):
        assert "spend-slot" in argv and TURN_ID in argv
        raise OSError("fixture interrupt before quota debit")
    stdout = StringIO()
    with monkeypatch.context() as fault, chdir(project), redirect_stdout(stdout):
        fault.setattr(refresh_settlement, "subprocess", SimpleNamespace(
            run=unavailable_child, TimeoutExpired=subprocess.TimeoutExpired))
        rc = main(shlex.split(command)[1:])
    written = json.loads(stdout.getvalue())
    assert rc == 1 and written["settlement_identity"] == identity, written
    assert written["settlement_progress"]["next_step"] == "quota_spend"

    # Maintenance after a committed write offers only the owed debit, no replan.
    rc, after_write = _run_cli(registry, runtime, *maintenance, cwd=project)
    assert rc == 0, after_write
    owed = after_write["settlement_recovery"]["settlement_owed"]
    assert owed["effect_id"] == identity["effect_id"]
    assert after_write["settlement_recovery"]["settlement_progress"]["quota_spend_source"] == spend_source
    spend = after_write["settlement_recovery"]["next_cli_actions"][0]
    assert spend == owed["command"] and "spend-slot" in spend
    for _ in range(2):
        rc, settled = _run_generated_cli(spend, registry_path=registry, cwd=project)
        assert rc == 0 and settled["settlement_result"]["ok"], settled
        assert {receipt["step_kind"] for receipt in settled["settlement_result"]["receipts"]} >= {"durable_writeback", "quota_spend"}
        assert _spend_run_count(runtime) == 1
    rc, after_settlement = _run_cli(registry, runtime, *maintenance, cwd=project)
    assert rc == 0 and "settlement_recovery" not in after_settlement, after_settlement


def test_busy_run_index_returns_recorded_incident_and_original_turn_recovery(tmp_path, monkeypatch):
    from loopx.file_lock import exclusive_run_index_lock, lock_incident_path
    from loopx.state_refresh import render_state_refresh_markdown

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
               "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0 and guard["normal_delivery_allowed"]
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    with exclusive_run_index_lock(index, operation="test_busy_index"):
        rc, refused = _run_cli(registry, runtime, "refresh-state", *binding,
            "--classification", "verified_delivery", "--delivery-outcome", "outcome_progress",
            "--settle-turn", "--settlement-receipt", "--no-global-sync", "--suppress-external-sinks",
            cwd=project, via_subprocess=True)

    assert rc != 0 and refused["error_code"] == "lock_acquire_timeout" and not refused["appended"]
    recovery = refused["settlement_recovery"]
    assert recovery["settlement_identity"] == guard["heartbeat_receipt"]["settlement_identity"]
    assert recovery["settlement_progress"]["state"] == "writeback_required"
    assert _spend_run_count(runtime) == 0
    journal = lock_incident_path(index)
    incident = json.loads(journal.read_text().splitlines()[-1])
    assert refused["lock_timeout"] == incident and refused["incident_recorded"]
    assert refused["incident_channel"] == journal.name
    assert refused["operator_action"] == incident["operator_action"]
    markdown = render_state_refresh_markdown(refused)
    assert journal.name in markdown and incident["operator_action"]["retry_mode"] in markdown


def test_unavailable_recovery_read_preserves_committed_state_result(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime)
    from loopx.cli import main
    from loopx.cli_commands import refresh_recovery
    def unavailable_read(*args, **kwargs):
        raise RuntimeError("fixture closeout reader unavailable")
    monkeypatch.setattr(refresh_recovery, "read_heartbeat_settlement", unavailable_read)
    stdout = StringIO()
    with chdir(project), redirect_stdout(stdout):
        rc = main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "refresh-state", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--classification", "local_upgrade_status_updated", "--delivery-outcome", "surface_only",
            "--no-global-sync", "--suppress-external-sinks"])
    result = json.loads(stdout.getvalue())
    assert rc == 0 and result["appended"], result
    assert result["settlement_recovery_error"] == "fixture closeout reader unavailable"
    assert "settlement_recovery" not in result and _spend_run_count(runtime) == 0
    assert json.loads(Path(result["json_path"]).read_text())["classification"] == "local_upgrade_status_updated"


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is not installed")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_returned_recovery_command_runs_verbatim_in_powershell(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path / "owner's workspace")
    _initialize_fixture_authority(project, runtime, provider=provider)
    checkout = Path(__file__).resolve().parents[2]
    launcher = tmp_path / "pinned release" / "loopx.ps1"
    launcher.parent.mkdir()
    shutil.copyfile(checkout / "scripts/loopx.ps1", launcher)
    launcher.with_name("loopx-current-release.json").write_text(json.dumps({
        "release_root": str(checkout), "python": sys.executable,
    }), encoding="utf-8")
    environment = {**os.environ, "LOOPX_USAGE_PING": "0"}
    environment.pop("LOOPX_CURRENT_RELEASE_FILE", None)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID]
    rc, admitted = _run_cli(registry, runtime, "quota", "should-run", "--runtime-profile",
        "codex_app_heartbeat", *binding, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID,
        cwd=project)
    assert rc == 0 and admitted["normal_delivery_allowed"], admitted
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    guard_count = _heartbeat_receipt_count(runtime, TURN_ID)
    refresh = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--cli-bin", str(launcher),
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "refresh-state",
        *binding, "--classification", "local_upgrade_status_updated", "--delivery-outcome", "surface_only",
        "--no-global-sync", "--suppress-external-sinks"], cwd=project, env=environment, text=True,
        capture_output=True, timeout=60)
    assert refresh.returncode == 0, refresh.stderr
    recovery = json.loads(refresh.stdout)["settlement_recovery"]
    assert recovery["settlement_identity"] == identity
    command, = recovery["next_cli_actions"]
    def run_returned(command):
        answer = subprocess.run([shutil.which("pwsh"), "-NoProfile", "-NonInteractive",
            "-Command", command], cwd=project, env=environment, text=True,
            capture_output=True, timeout=60)
        assert answer.returncode == 0, answer.stderr
        return json.loads(answer.stdout)

    recovered = run_returned(command)
    if recovered.get("schema_version") == "context_capture_navigation_v1":
        page = run_returned(recovered["recovery"]["command"])
        digest = page["sha256"]
        raw = bytearray()
        while True:
            assert page["ok"] and page["sha256"] == digest and page["offset"] == len(raw)
            raw.extend(page["content"].encode())
            if page["eof"]:
                assert len(raw) == page["total_bytes"]
                break
            page = run_returned(page["next_command"])
        recovered = json.loads(raw)
    assert recovered["heartbeat_receipt"]["settlement_identity"] == identity
    assert _heartbeat_receipt_count(runtime, TURN_ID) == guard_count
    assert _spend_run_count(runtime) == 0


def test_handle_manager_inbox_shares_effect_runtime_request_scope(tmp_path, monkeypatch):
    from loopx.cli_commands import manager_inbox as manager_inbox_cmd
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.collaboration import peers
    from loopx.control_plane.goals import goal_ref_validation

    conv_file = tmp_path / "conv.json"
    conv_file.write_text('{"topic": "check"}', encoding="utf-8")
    seen: list[object | None] = []
    orig_exact_goal_ref = goal_ref_validation.exact_goal_ref

    def spy_exact_goal_ref(goal_id, instance_id):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_exact_goal_ref(goal_id, instance_id)

    def spy_original_conv(*_args, **_kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"ok": True}

    monkeypatch.setattr(goal_ref_validation, "exact_goal_ref", spy_exact_goal_ref)
    monkeypatch.setattr(peers, "original_conversation_request", spy_original_conv)

    args = SimpleNamespace(
        manager_inbox_action="original-conversation",
        conversation_operation="op-1",
        conversation_file=str(conv_file),
        goal_instance_id="ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        chat_url=None,
        subcommand_format="json",
        format="json",
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    rc = manager_inbox_cmd.handle_manager_inbox(args, tmp_path / "registry.json", tmp_path / "runtime")
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert rc == 0
    assert len(seen) == 2 and all(t is not None for t in seen) and len({id(t) for t in seen}) == 1


def test_handle_coordination_shadow_command_shares_effect_runtime_request_scope(tmp_path, monkeypatch):
    from loopx.cli import build_parser
    from loopx.cli_commands import coordination_shadow as shadow_cmd
    from loopx.control_plane import effect_runtime

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime)
    seen: list[object | None] = []
    orig_load = shadow_cmd.load_project_registry
    orig_resolve = shadow_cmd.resolve_runtime_root

    def spy_load(path):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_load(path)

    def spy_resolve(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_resolve(*args, **kwargs)

    monkeypatch.setattr(shadow_cmd, "load_project_registry", spy_load)
    monkeypatch.setattr(shadow_cmd, "resolve_runtime_root", spy_resolve)

    parsed = build_parser().parse_args([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "coordination-shadow", "promote", "--goal-id", GOAL_ID,
    ])
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    shadow_cmd.handle_coordination_shadow_command(
        parsed, registry_path=registry, runtime_root_arg=str(runtime),
        output_format=lambda _a: "json", print_payload=lambda *_a, **_kw: None,
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert len(seen) == 2 and all(t is not None for t in seen) and len({id(t) for t in seen}) == 1


def test_handle_authority_archive_command_shares_effect_runtime_request_scope(tmp_path, monkeypatch):
    from loopx.cli_commands import authority_archive as archive_cmd
    from loopx.control_plane import effect_runtime

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime)
    seen: list[object | None] = []
    orig_upgrade = archive_cmd.upgrade_goal_activation_registries

    def spy_upgrade(registries, *, execute=False):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_upgrade(registries, execute=execute)

    def spy_rpc(*_args, **_kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"status": "ok", "results": []}

    monkeypatch.setattr(archive_cmd, "upgrade_goal_activation_registries", spy_upgrade)
    monkeypatch.setattr(archive_cmd, "effect_runtime_result", spy_rpc)

    args = SimpleNamespace(
        command="authority-archive",
        authority_archive_action="upgrade",
        all_known=False,
        execute=False,
        require_current=False,
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    rc = archive_cmd.handle_authority_archive_command(
        args, registry_path=registry, runtime_root_arg=str(runtime),
        output_format=lambda _a: "json", print_payload=lambda *_a, **_kw: None,
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert rc == 0
    assert len(seen) == 2 and all(t is not None for t in seen) and len({id(t) for t in seen}) == 1

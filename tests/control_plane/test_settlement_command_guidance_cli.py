"""Ordinary callers can fill the returned writeback without global CLI help."""
from __future__ import annotations

import shlex
import re
from pathlib import Path

import pytest

from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, TODO_ID, _initialize_fixture_authority,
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
    import os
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
) -> tuple[int, dict]:
    import json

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
) -> tuple[int, dict]:
    import sys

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
@pytest.mark.parametrize("profile", ["codex_app", "generic_cli"])
@pytest.mark.parametrize("handoff_mode", ["soft_claim", "hard_lease"])
def test_returned_completion_prepares_and_preserves_original_execution(
    tmp_path: Path, provider: str, profile: str, handoff_mode: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode=handoff_mode)
    host = ["--codex-app"] if profile == "codex_app" else ["--runtime-profile", profile]
    guard_args = ("quota", "should-run", *host, "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
                  "--todo-id", TODO_ID, "--turn-instance-id", "claim-guidance")
    rc, guard = _run_cli(
        registry, runtime, *guard_args, cwd=project,
        via_subprocess=(provider == "sqlite" and profile == "codex_app"),
    )
    assert rc == 0, guard
    assert guard["goal_boundary"]["handoff_mode"] == handoff_mode
    if handoff_mode == "hard_lease":
        channel = guard["interaction_contract"]["cli_channel"]
        assert "settlement_plan" not in channel
        preparation = channel["execution_preparation"]
        assert preparation["state"] == "claim_required" and preparation["delivery_allowed"] is False
        # Follow the original guard's native preparation before requesting its plan.
        rc, claim = _run_cli(registry, runtime, *preparation["claim"]["cli_args"], cwd=project)
        assert rc == 0 and claim["execution_managed"] is True, claim
        rc, guard = _run_cli(registry, runtime, *guard_args, cwd=project)
        assert rc == 0, guard
        assert guard["interaction_contract"]["cli_channel"]["execution_preparation"]["state"] == "ready"
    plan = guard["interaction_contract"]["cli_channel"]["settlement_plan"]
    assert build_turn_envelope(guard)["writeback"]["settlement_plan"] == plan
    step = next(s for s in plan["ordered_steps"] if s["kind"] == "validation")
    preparation = re.search(r"ordinary Todo claim: `([^`]+)`", step["precondition"])
    command = step["command_template"].replace("<validated evidence>", "evidence:accepted-deliverable")
    if handoff_mode == "hard_lease":
        assert preparation is not None
        assert "<original claim_operation_id>" in command
        command = command.replace("<original claim_operation_id>", claim["claim_operation_id"])
        # A guessed reference must not adopt the active execution or complete work.
        rc, refused = _run_generated_cli(
            command.replace(claim["claim_operation_id"], "claim-not-issued"), registry_path=registry,
        )
        assert rc != 0 and refused["ok"] is False, refused
        rc, todo = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
                            "--todo-id", TODO_ID)
        assert rc == 0 and todo["todo"]["status"] == "open", todo
    else:
        assert preparation is None
        assert "--claim-operation-id" not in command
    rc, completed = _run_generated_cli(
        command, registry_path=registry,
        via_subprocess=(provider == "sqlite" and profile == "codex_app"),
    )
    assert rc == 0, completed
    rc, todo = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
                        "--todo-id", TODO_ID)
    assert rc == 0 and todo["todo"]["status"] == "done", todo
    rc, replay = _run_generated_cli(command, registry_path=registry)
    assert rc == 0 and replay["changed"] is False, replay


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile", ["codex_app", "generic_cli"])
def test_returned_writeback_can_record_progress_and_settle_once(
    tmp_path: Path, provider: str, profile: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    host = ["--codex-app"] if profile == "codex_app" else ["--runtime-profile", profile]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", *host,
                        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
                        "--todo-id", TODO_ID, "--turn-instance-id", "command-guidance")
    assert rc == 0, guard
    plan = guard["interaction_contract"]["cli_channel"]["settlement_plan"]
    assert build_turn_envelope(guard)["writeback"]["settlement_plan"] == plan
    step = next(s for s in plan["ordered_steps"] if s["kind"] == "durable_writeback")
    guidance = step["precondition"]
    # These are the inputs the caller needs for this actual bounded result.
    for value in ("test_only", "outcome_progress", "in_flight_continuation",
                  "--progress-result-class", "advanced", "--progress-evidence-id"):
        assert value in guidance
    assert "classification" in guidance
    command = step["command_template"]
    for placeholder, value in {
        "<validated_progress>": "focused_validation",
        "<scale>": "test_only",
        "<outcome>": "outcome_progress",
        "<boundary>": "in_flight_continuation",
    }.items():
        command = command.replace(placeholder, value)
    if "--delivery-boundary" not in shlex.split(command):
        command += " --delivery-boundary in_flight_continuation"
    command += " " + shlex.join([
        "--delivery-workspace-path", str(project),
        "--progress-result-class", "advanced",
        "--progress-evidence-id", "evidence:focused-validation",
        "--no-global-sync", "--suppress-external-sinks",
    ])
    # Discoverability must not weaken evidence or exactly-once settlement gates.
    rc, refused = _run_generated_cli(
        command.replace("evidence:focused-validation", ".local/not-an-evidence-id"),
        registry_path=registry,
    )
    assert rc != 0, refused
    spend = next(s for s in plan["ordered_steps"] if s["kind"] == "quota_spend")
    assert plan["schema_version"] == "quota_settlement_plan_v2"
    assert spend["owner"] == "runtime" and "command_template" not in spend
    assert "--settle-turn" in shlex.split(command)
    # Deliberately unprojected: accounting still rejects an early model debit.
    rc, premature = _run_cli(registry, runtime, "quota", "spend-slot", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "command-guidance",
        "--source", "heartbeat", "--execute")
    assert rc != 0, premature
    assert _spend_run_count(runtime) == 0
    rc, writeback = _run_generated_cli(command, registry_path=registry)
    assert rc == 0, writeback
    assert writeback["progress_observation"]["result_class"] == "advanced"
    assert writeback["settlement_identity"] == guard["heartbeat_receipt"]["settlement_identity"]
    assert writeback["settlement_progress"]["state"] == "settled"
    assert [row["step_kind"] for row in writeback["settlement_result"]["receipts"]] == [
        "validation", "durable_writeback", "quota_spend",
    ]
    assert _spend_run_count(runtime) == 1
    rc, replay = _run_generated_cli(command, registry_path=registry)
    assert rc == 0 and replay["idempotent_replay"] is True, replay
    assert _spend_run_count(runtime) == 1
    rc, todo = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
                        "--todo-id", TODO_ID)
    assert rc == 0 and todo["todo"]["status"] == "open", todo


def test_handle_turn_command_shares_effect_runtime_request_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.cli import build_parser
    from loopx.cli_commands import turn as turn_cmd
    from loopx.control_plane import effect_runtime

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider="sqlite")

    seen: list[object | None] = []
    orig_resolve_root = turn_cmd.resolve_status_projection_cache_runtime_root
    orig_compose = turn_cmd.compose_turn_decision

    def spy_resolve_root(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_resolve_root(*args, **kwargs)

    def spy_compose(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_compose(*args, **kwargs)

    monkeypatch.setattr(turn_cmd, "resolve_status_projection_cache_runtime_root", spy_resolve_root)
    monkeypatch.setattr(turn_cmd, "compose_turn_decision", spy_compose)

    parsed = build_parser().parse_args([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
    ])
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    rc = turn_cmd.handle_turn_command(
        parsed,
        registry_path=registry,
        runtime_root_arg=str(runtime),
        output_format=lambda _args: "json",
        print_payload=lambda *_args, **_kwargs: None,
    )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert rc == 0
    assert len(seen) == 2
    assert all(token is not None for token in seen)
    assert len({id(token) for token in seen}) == 1

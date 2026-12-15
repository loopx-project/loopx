"""A same-Turn pending wait must expose closeout, not successor authority."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from control_plane.canonical_authority_fixture import (
    initialize_canonical_authority, read_fixture_todos,
    isolate_sqlite_runtime,
)
from control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from loopx.entrypoint import main as cli_main
from control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    ALTERNATIVE_TODO_ID,
    GOAL_ID,
    TODO_ID,
    _classification_count,
    _configure_completion_validation_todo,
    _configure_selectable_alternative,
    _initialize_git_checkout,
    _spend_run_count,
    _write_fixture,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.quota.heartbeat_receipt import find_heartbeat_receipt
from loopx.control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA
from loopx.paths import global_registry_path

MONITOR_ID = "todo_causal_monitor"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("kind", "linked"), [
    ("monitor_changed", False),
    ("todo_done", False),
    ("monitor_changed", True),
])
def test_bound_wait_recovers_original_turn_before_selecting_successor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    kind: str,
    linked: bool,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    source_options = ("--registry", str(registry), "--runtime-root", str(runtime))
    shared_runtime = tmp_path / "shared-runtime"
    global_registry = global_registry_path(shared_runtime)
    linked_options = ("--registry", str(global_registry))
    if linked:
        source = json.loads(registry.read_text())
        shared_runtime.mkdir()
        global_registry.write_text(json.dumps({
            **source,
            "registry_role": "global-local",
            "common_runtime_root": str(shared_runtime),
            "goals": [{**row, "source_registry": str(registry)} for row in source["goals"]],
        }))
        monkeypatch.setenv("LOOPX_RUNTIME_ROOT", str(shared_runtime))

    def cli(
        *args: str, cwd: Path = project, registry_options: tuple[str, ...] | None = None,
    ) -> tuple[int, dict]:
        # Exercise the production CLI parser/dispatch with real TS processes
        # and provider files, without paying Python cold-start on every read.
        with monkeypatch.context() as context:
            context.chdir(cwd)
            if registry_options is None:
                registry_options = (
                    linked_options if linked and args[0] in {"quota", "turn", "refresh-state"}
                    else source_options
                )
            rc = cli_main([*registry_options, "--format", "json", *args])
            return rc, read_cli_policy_payload(capsys.readouterr().out, returncode=rc)

    state = _configure_completion_validation_todo(project)
    _configure_selectable_alternative(project)
    dependency_owner = (
        AGENT_ID if kind == "monitor_changed" else "codex-dependency-peer"
    )
    if kind == "todo_done":
        configuration = json.loads(registry.read_text())
        configuration["goals"][0]["coordination"]["registered_agents"].append(
            dependency_owner
        )
        registry.write_text(json.dumps(configuration))
        _initialize_git_checkout(project)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=LoopX Test",
                "-c",
                "user.email=loopx-test@example.invalid",
                "commit",
                "--quiet",
                "--allow-empty",
                "-s",
                "-m",
                "causal fixture",
            ],
            cwd=project,
            check=True,
        )
        workspace = tmp_path / "linked-worktree"
        subprocess.run(
            ["git", "worktree", "add", "--quiet", "--detach", str(workspace)],
            cwd=project,
            check=True,
        )
    else:
        workspace = project
    dependency_metadata = (
        "task_class=continuous_monitor target_key=causal-test cadence=6h "
        "next_due_at=2099-01-01T00:00:00Z expires_at=2099-01-08T00:00:00Z "
        "material_change_generation=0"
        if kind == "monitor_changed"
        else "task_class=advancement_task priority=2"
    )
    state.write_text(
        state.read_text()
        + (
            "\n- [ ] [P2] Observe a dependency change.\n"
            f"  <!-- loopx:todo todo_id={MONITOR_ID} status=open "
            f"claimed_by={dependency_owner} {dependency_metadata} -->\n"
        )
    )
    initialize_canonical_authority(
        runtime,
        GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=GOAL_ID,
            todos=read_fixture_todos(state),
            handoff_mode="soft_claim",
            leases=[],
        ),
        state_path=state,
        provider=provider,
    )
    turn_id = f"causal-blocked-{kind}-{provider}"
    actor_args = (
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_id,
    )
    turn_args = ("--goal-id", GOAL_ID, *actor_args)
    binding = (*actor_args, "--todo-id", TODO_ID)
    rc, guard = cli(
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        *binding,
        cwd=project,
    )
    assert rc == 0 and guard["should_run"] is True, guard
    rc, original = cli("todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)
    assert rc == 0, original
    digest = original["todo"]["completion_validation_sha256"]
    rc, wait = cli(
        "todo",
        "update",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        TODO_ID,
        "--agent-id",
        AGENT_ID,
        "--resume-when",
        f"{kind}:{MONITOR_ID}",
        "--successor-todo-id",
        ALTERNATIVE_TODO_ID,
    )
    assert rc == 0, wait
    rc, replay = cli(
        "quota",
        "should-run",
        "--codex-app",
        *turn_args,
    )
    assert replay["effective_action"] == "unsettled_host_turn_recovery", replay
    assert replay["unsettled_host_turn_recovery"]["binding_id"] == TODO_ID
    assert replay["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
    assert ALTERNATIVE_TODO_ID not in json.dumps(replay["interaction_contract"])
    assert (
        replay["heartbeat_receipt"]["event_id"]
        == guard["heartbeat_receipt"]["event_id"]
    )
    recovery = replay["unsettled_host_turn_recovery"]
    assert (
        recovery["scope"] == "current_turn"
        and recovery["repair"] == "blocked_writeback"
    )
    padded_turn_args = (*turn_args[:-1], f" {turn_id} ", "--todo-id", TODO_ID)
    for original_turn_args in (turn_args, padded_turn_args):
        rc, plan = cli(
            "turn", "plan", "--host", "generic-cli", "--execution-mode",
            "isolated-headless", *original_turn_args,
        )
        assert rc == 0, plan
        route = plan["route"]
        assert route["effective_action"] == replay["effective_action"]
        assert route["would_invoke_host"] is False and route["selected_todo"] is None
        assert not any(plan["effects"].values())
    rc, conflict = cli(
        "turn", "plan", "--host", "generic-cli", *turn_args,
        "--todo-id", ALTERNATIVE_TODO_ID,
    )
    assert rc == 1 and conflict["error_code"] == "heartbeat_receipt_identity_conflict", conflict
    assert conflict["error"] == "Turn heartbeat receipt belongs to another settlement identity"
    assert not any(conflict["effects"].values())
    marker = project / "unexpected-host-start"
    rc, execution = cli(
        "turn", "run-once", "--host", "generic-cli", "--project", str(project),
        "--host-adapter-request-schema", COMPLETE_TURN_HOST_REQUEST_SCHEMA,
        "--host-command-json", json.dumps([
            sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()",
        ]),
        "--no-global-sync", "--execute", *turn_args,
    )
    assert rc == 1, execution
    execution_recovery = execution["unsettled_host_turn_recovery"]
    for field in ("scope", "turn_instance_id", "binding_kind", "binding_id", "repair"):
        assert execution_recovery[field] == recovery[field]
    assert execution_recovery["wait"]["resume_when"] == f"{kind}:{MONITOR_ID}"
    assert not any(execution["effects"].values()) and not marker.exists()
    assert _spend_run_count(runtime) == 0

    command = next(
        command
        for command in replay["interaction_contract"]["cli_channel"]["next_cli_actions"]
        if command.startswith("loopx ") and " refresh-state " in command
    )
    assert command in execution["next_cli_actions"]
    command_args = shlex.split(command)
    assert command_args[command_args.index("--registry") + 1] == str(registry)
    assert command_args[command_args.index("--runtime-root") + 1] == str(runtime)
    assert command_args[command_args.index("--todo-id") + 1] == TODO_ID
    def work_identity():
        fields = ("status", "claimed_by", "resume_when", "resume_monitor_generation", "successor_todo_ids")
        return {todo["todo_id"]: {field: todo.get(field) for field in fields}
                for todo in read_fixture_todos(state)}

    original_todos = work_identity()
    rc, rejected = cli(
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        f"causal-blocked-{kind}-{provider}",
        "--todo-id",
        ALTERNATIVE_TODO_ID,
    )
    assert rc != 0
    assert rejected["error_code"] == "heartbeat_receipt_identity_conflict"
    assert rejected["heartbeat_receipt"]["status"] == "replayed"
    assert rejected["heartbeat_receipt"]["settlement_identity"]["todo_id"] == TODO_ID
    assert rejected["should_run"] is False
    assert rejected["heartbeat_receipt"]["event_id"] == replay["heartbeat_receipt"]["event_id"]
    assert work_identity() == original_todos
    # Execute the advertised recovery action, supplying independently verified
    # evidence and the actual delivery workspace, not a parallel test-only command.
    refresh_args = tuple(
        {
            "<verified-blocker-id>": MONITOR_ID,
            "<verified-evidence-ref>": "evidence:registered-wait",
        }.get(arg, arg)
        for arg in command_args[command_args.index("refresh-state") :]
    ) + (
        "--delivery-workspace-path",
        str(workspace),
        "--suppress-external-sinks",
    )
    if linked:
        parked_registry = registry.with_suffix(".parked")
        registry.rename(parked_registry)
        try:
            rc, refused = cli(*refresh_args)
            assert rc == 1 and refused["appended"] is False, refused
            assert "source_registry" in refused["error"]
            assert refused["external_sink_delivery_authorized"] is False
        finally:
            parked_registry.rename(registry)
        rc, overridden = cli(
            *refresh_args,
            registry_options=(*linked_options, "--runtime-root", str(shared_runtime)),
        )
        assert rc == 1 and overridden["appended"] is False, overridden
        assert overridden["runtime_root"] == str(shared_runtime)
        assert work_identity() == original_todos
        assert _classification_count(runtime, "blocked_attempt") == 0
    else:
        refresh_args += ("--no-global-sync",)
    rc, refresh = cli(*refresh_args, cwd=project)
    assert rc == 0, json.dumps(refresh, indent=2)
    if linked:
        assert refresh["global_sync"]["ok"]
        projection = refresh["shared_runtime_projection"]
        assert projection["ok"] and projection["shared_runtime_root"] == str(shared_runtime)
        projected_record_path = Path(projection["json_path"])
        assert projected_record_path.is_relative_to(shared_runtime)
        projected_record = json.loads(projected_record_path.read_text())
        assert projected_record["goal_id"] == GOAL_ID
        assert projected_record["classification"] == "blocked_attempt"
        assert find_heartbeat_receipt(
            shared_runtime, goal_id=GOAL_ID, agent_id=AGENT_ID, turn_instance_id=turn_id,
        ) is None
        assert _spend_run_count(shared_runtime) == 0
    assert refresh["blocked_retry"]["schema_version"] == "quota_blocked_causal_wait_v0"
    assert refresh["settlement_progress"]["state"] == "settled"
    assert (
        refresh["settlement_progress"]["closeout_kind"]
        == "typed_blocked_writeback_no_spend"
    )
    assert [r["step_kind"] for r in refresh["settlement_result"]["receipts"]] == [
        "validation",
        "durable_writeback",
    ]
    # The emitted command still carries explicit source options for an older
    # caller. It must replay the same closeout after the linked invocation.
    advertised_options = tuple(command_args[1:command_args.index("refresh-state")])
    rc, replay = cli(*refresh_args, cwd=project, registry_options=advertised_options)
    assert rc == 0 and replay["idempotent_replay"] is True, replay
    assert replay["blocked_retry"] == refresh["blocked_retry"]
    assert refresh["classification"] == "blocked_attempt"
    assert _classification_count(runtime, refresh["classification"]) == 1
    rc, spend = cli(
        "quota",
        "spend-slot",
        "--goal-id",
        GOAL_ID,
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
        *binding,
        cwd=project,
    )
    assert rc == 0 and spend["appended"] is False, spend
    assert _spend_run_count(runtime) == 0
    rc, after = cli("todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)
    assert rc == 0, after
    todo = after["todo"]
    assert todo["status"] == "open" and todo["resume_ready"] is False
    assert todo["resume_when"] == f"{kind}:{MONITOR_ID}"
    assert todo["completion_validation_sha256"] == digest
    rc, original_plan = cli(
        "turn", "plan", "--host", "generic-cli", "--execution-mode",
        "isolated-headless", *turn_args,
    )
    assert rc == 0 and original_plan["route"]["would_invoke_host"] is False, original_plan
    rc, next_turn = cli(
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        f"after-causal-{provider}",
        cwd=project,
    )
    assert rc == 0, next_turn
    assert next_turn["effective_action"] != "unsettled_host_turn_recovery"
    assert next_turn["selected_todo"]["todo_id"] == ALTERNATIVE_TODO_ID
    rc, successor_plan = cli(
        "turn", "plan", "--host", "generic-cli", "--execution-mode", "isolated-headless",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", f"after-causal-plan-{provider}",
        "--todo-id", next_turn["selected_todo"]["todo_id"],
        cwd=workspace,
    )
    assert rc == 0 and successor_plan["route"]["would_invoke_host"] is True, (
        successor_plan.get("route"), successor_plan.get("error"),
        successor_plan.get("work_contract", {}).get("execution_preparation"),
    )
    assert successor_plan["route"]["selected_todo"]["todo_id"] == ALTERNATIVE_TODO_ID
    # No continuous monitor poll was needed or forced by the advancement closeout.
    assert _classification_count(runtime, "quota_monitor_poll") == 0

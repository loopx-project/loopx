from __future__ import annotations

import json
import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest
from managed_effect_runtime_fixture import stop_disposable_effect_runtimes
from canonical_authority_fixture import advance_canonical_fixture_authority, read_fixture_todos
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    DUE_MONITOR_TODO_ID,
    GOAL_ID,
    TODO_ID,
    _append_newly_due_monitor,
    _classification_count,
    _initialize_fixture_authority,
    _initialize_git_checkout,
    _projected_cli_args,
    _run_cli,
    _spend_run_count,
    _write_fixture,
)
from tests.control_plane.test_cli_output_budget import _stable_budget_fixture_root


def _advance_monitor_fixture(project, runtime, *, handoff_mode="soft_claim", leases=None):
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    advance_canonical_fixture_authority(
        runtime, GOAL_ID, build_todo_runtime_shadow_projection(
            goal_id=GOAL_ID, todos=read_fixture_todos(state),
            handoff_mode=handoff_mode, leases=leases or [],
        ), operation_id="fixture-auxiliary-monitor-arrived",
    )


@pytest.fixture
def settlement_budget_root(tmp_path: Path) -> Iterator[Path]:
    # Measure the actual output with stable paths, as other CLI budgets do.
    with _stable_budget_fixture_root(tmp_path) as root:
        try:
            yield root
        finally:
            stop_disposable_effect_runtimes(root)


def test_settled_advancement_hold_preserves_independent_monitor(
    tmp_path: Path,
) -> None:
    """A post-settlement hold does not strand a due independent observation."""
    status = "blocked"
    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    turn = "turn-settled-advancement-hold"
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--turn-instance-id", turn)
    capabilities = ("--available-capability", "network",
                    "--available-capability", "external_evidence_poll")
    guard = ("quota", "should-run", "--codex-app", *binding,
             *capabilities, )
    rc, first = _run_cli(registry, runtime, *guard)
    assert rc == 0, first
    _append_newly_due_monitor(project, watch_only=True)
    _advance_monitor_fixture(project, runtime)
    rc, admitted = _run_cli(registry, runtime, *guard)
    assert rc == 0, admitted
    poll_command = admitted["interaction_contract"]["cli_channel"][
        "auxiliary_monitor_poll"]["command"]
    rc, refresh = _run_cli(
        registry, runtime, "refresh-state", *binding, "--todo-id", TODO_ID,
        "--classification", "fixture_inflight_validated",
        "--delivery-batch-scale", "single_surface",
        "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation",
        "--delivery-workspace-path", str(project),
        "--no-global-sync", "--suppress-external-sinks",
    )
    assert rc == 0, refresh
    rc, spent = _run_cli(registry, runtime, *_projected_cli_args(
        refresh["settlement_owed"]["command"], turn_instance_id=turn))
    assert rc == 0, spent
    rc, held = _run_cli(
        registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--status", status,
        "--reason", "Await independent evidence after validated progress",
    )
    assert rc == 0, held
    rc, successor = _run_cli(
        registry, runtime, "todo", "add", "--goal-id", GOAL_ID,
        "--role", "agent", "--task-class", "advancement_task",
        "--claimed-by", AGENT_ID, "--text", "Validate an independent artifact",
    )
    assert rc == 0, successor
    poll_args = list(_projected_cli_args(poll_command, turn_instance_id=turn))
    poll_args[poll_args.index("--result-hash") + 1] = "observed-after-hold"
    for expected_replay in (False, True):
        rc, poll = _run_cli(registry, runtime, *poll_args)
        assert rc == 0, (poll.get("error_code"), poll.get("reason"), poll.get("error"))
        assert poll["replayed"] is expected_replay
        assert poll["settlement_todo_id"] == TODO_ID
        assert poll["turn_continuation"]["current_turn_settled"] is True
        assert poll["turn_continuation"]["same_turn_independent_settlement_allowed"] is False
        assert poll["settlement_resume"]["next_step"] is None
    rc, listed = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID)
    assert rc == 0, listed
    assert next(t for t in listed["todos"] if t["todo_id"] == TODO_ID)["status"] == status
    assert _classification_count(runtime, "quota_monitor_poll") == 1
    assert _spend_run_count(runtime) == 1


def test_receipt_bound_advancement_allows_one_auxiliary_due_monitor_receipt(
    tmp_path: Path,
) -> None:
    project, runtime, registry_path = _write_fixture(tmp_path, provider="sqlite")
    turn_instance_id = "turn-advancement-with-auxiliary-monitor"
    guard_args = (
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn_instance_id,
    )
    first_rc, first = _run_cli(registry_path, runtime, *guard_args)
    assert first_rc == 0, first
    assert first["heartbeat_receipt"]["settlement_identity"]["todo_id"] == TODO_ID

    _append_newly_due_monitor(project, watch_only=True)
    _advance_monitor_fixture(project, runtime)
    capability_args = (
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )
    replay_rc, replay = _run_cli(
        registry_path,
        runtime,
        *guard_args,
        *capability_args,
    )
    assert replay_rc == 0, replay
    assert replay["selected_todo"]["todo_id"] == TODO_ID
    assert "due_monitor_context" in replay["work_lane_contract"]["reason_codes"]

    auxiliary_cli = replay["interaction_contract"]["cli_channel"][
        "auxiliary_monitor_poll"
    ]
    assert auxiliary_cli["turn_instance_id"] == turn_instance_id
    poll_args = _projected_cli_args(
        auxiliary_cli["command"],
        turn_instance_id=turn_instance_id,
    )
    poll_args = list(poll_args)
    poll_args[poll_args.index("--result-hash") + 1] = "unchanged-auxiliary-monitor"
    poll_rc, poll = _run_cli(registry_path, runtime, *poll_args)
    poll_replay_rc, poll_replay = _run_cli(
        registry_path,
        runtime,
        *poll_args,
    )

    assert poll_rc == 0, poll
    assert poll["settlement_todo_id"] == TODO_ID
    assert poll["todo_id"] == DUE_MONITOR_TODO_ID
    assert poll["before"]["selected_todo"]["todo_id"] == TODO_ID
    assert poll["after"]["selected_todo"]["todo_id"] == TODO_ID
    assert poll["material_change"] is False
    assert poll["turn_continuation"] == {
        "schema_version": "quota_turn_continuation_v0",
        "settlement_binding_matches_observation": False,
        "current_turn_settled": False,
        "same_turn_independent_settlement_allowed": False,
        "next_turn_required": False,
        "next_action": "continue the original advancement settlement in this Turn",
        "reason": (
            "the committed monitor-poll is an auxiliary observation and does not "
            "settle the advancement Turn"
        ),
    }
    assert (
        poll["after"]["interaction_contract"]["cli_channel"]["spend_after_validation"]
        is True
    )
    # Pair the shipped instructions with the real auxiliary continuation above.
    for mode in ("full", "compact", "brief", "thin"):
        rc, prompt = _run_cli(
            registry_path, runtime, "heartbeat-prompt", f"--{mode}",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--codex-app",
        )
        assert rc == 0, prompt
        assert "auxiliary poll: continue work" in prompt["task_body"]
        assert "Exact monitor settlement=no refresh/spend" in prompt["task_body"]
    assert poll_replay_rc == 0, poll_replay
    assert poll_replay["replayed"] is True
    assert _classification_count(runtime, "quota_monitor_poll") == 1
    assert _spend_run_count(runtime) == 0

    final_guard_rc, final_guard = _run_cli(
        registry_path,
        runtime,
        *guard_args,
        *capability_args,
    )
    assert final_guard_rc == 0, final_guard
    assert final_guard["selected_todo"]["todo_id"] == TODO_ID
    assert final_guard["heartbeat_receipt"]["settlement_identity"]["todo_id"] == (
        TODO_ID
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_open_advancement_after_auxiliary_monitor_retains_original_lease(
    tmp_path: Path, provider: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_git_checkout(project)
    turn = "primary-execution"
    leases = [
        {
            "schema_version": "task_lease_v0",
            "goal_id": GOAL_ID,
            "todo_id": task,
            "owner": AGENT_ID,
            "write_scopes": [],
            "status": "active",
            "idempotency_key": key,
            "version": 3,
            "lease_epoch": 2,
            "acquired_at": "2026-01-01T00:00:00Z",
            "expires_at": "2099-01-01T00:00:00Z",
        }
        for task, key in ((TODO_ID, turn), (DUE_MONITOR_TODO_ID, "monitor-execution"))
    ]
    _initialize_fixture_authority(
        project, runtime, provider=provider, handoff_mode="hard_lease", leases=leases[:1],
    )
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", turn)
    guard = ("quota", "should-run", "--codex-app", *binding,
             "--available-capability", "network", "--available-capability", "external_evidence_poll")
    rc, first = _run_cli(registry, runtime, *guard)
    assert rc == 0 and first["normal_delivery_allowed"], first
    identity = first["heartbeat_receipt"]["settlement_identity"]
    assert identity["todo_id"] == TODO_ID
    assert first["execution_preparation"]["lease_proof"] == {
        "idempotency_key": turn, "expected_version": 3,
    }
    _append_newly_due_monitor(project, watch_only=True)
    _advance_monitor_fixture(project, runtime, handoff_mode="hard_lease", leases=leases)
    rc, admitted = _run_cli(registry, runtime, *guard)
    assert rc == 0, admitted
    command = admitted["interaction_contract"]["cli_channel"]["auxiliary_monitor_poll"]["command"]
    poll_args = list(_projected_cli_args(command, turn_instance_id=turn))
    poll_args[poll_args.index("--result-hash") + 1] = "independent-observation"
    rc, poll = _run_cli(registry, runtime, *poll_args)
    assert rc == 0 and poll["todo_id"] == DUE_MONITOR_TODO_ID, poll
    resume = poll["settlement_resume"]
    assert resume["identity"] == identity
    assert resume["grants_new_delivery"] is False
    assert _spend_run_count(runtime) == 0

    step = resume["next_step"]
    assert step["kind"] == "durable_writeback"
    for name in ("command_template", "semantic_closeout_command_template"):
        assert f"--task-lease-idempotency-key={turn}" in step[name]
        assert "--task-lease-expected-version 3" in step[name]

    substitutions = {"<validated_progress>": "fixture_delivery_validated",
                     "<scale>": "single_surface", "<outcome>": "outcome_progress"}
    args = tuple(substitutions.get(arg, arg) for arg in _projected_cli_args(
        step["command_template"], turn_instance_id=turn))
    flags = ("--delivery-workspace-path", str(project), "--no-global-sync", "--suppress-external-sinks")
    # Change only the proof. The original Turn must still identify the parent receipt.
    foreign = tuple(
        "--task-lease-idempotency-key=monitor-execution"
        if arg == f"--task-lease-idempotency-key={turn}" else arg for arg in args
    )
    assert foreign != args
    rc, denied = _run_cli(registry, runtime, *foreign, *flags, cwd=project)
    assert rc == 1 and denied["error_code"] == "refresh_task_lease_unavailable", denied
    assert not denied["appended"] and _spend_run_count(runtime) == 0
    rc, settled = _run_cli(registry, runtime, *args, *flags, cwd=project)
    assert rc == 0 and settled["settlement_progress"]["state"] == "settled", settled
    rc, replay = _run_cli(registry, runtime, *args, *flags, cwd=project)
    assert rc == 0 and replay["idempotent_replay"], replay
    assert _classification_count(runtime, "quota_monitor_poll") == 1
    assert _spend_run_count(runtime) == 1


@pytest.mark.parametrize(
    ("provider", "writeback", "spend_first"),
    [
        ("file", False, False),
        ("sqlite", False, False),
        ("file", True, False),
        ("sqlite", True, False),
        ("file", True, True),
        ("sqlite", True, True),
    ],
)
def test_completed_advancement_retains_auxiliary_monitor_admission(
    settlement_budget_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    writeback: bool,
    spend_first: bool,
) -> None:
    from canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.control_plane.coordination.local_authority import (
        read_canonical_todos_if_promoted,
    )

    if provider == "sqlite":
        # The Effect process uses the temporary directory as its cwd. Keep
        # it outside the measured fixture, which is removed before it exits.
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry_path = _write_fixture(settlement_budget_root, provider=provider)
    turn = "turn-completed-advancement-with-auxiliary-monitor"
    binding = (
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--turn-instance-id",
        turn,
    )
    capabilities = (
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )
    # Use an explicit launcher and the installation default across the two providers.
    route = ("--cli-bin", "loopx shim") if provider == "file" and not writeback else ()
    guard = (
        *route,
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery", "off",
        *binding,
        *capabilities,
    )
    rc, first = _run_cli(registry_path, runtime, *guard)
    assert rc == 0, first
    _append_newly_due_monitor(project, watch_only=True)
    leases = [
        {
            "schema_version": "task_lease_v0",
            "goal_id": GOAL_ID,
            "todo_id": todo_id,
            "owner": AGENT_ID,
            "write_scopes": [],
            "status": "active",
            "idempotency_key": idempotency_key,
            "version": 3,
            "lease_epoch": 2,
            "acquired_at": "2026-01-01T00:00:00Z",
            "expires_at": "2099-01-01T00:00:00Z",
        }
        for todo_id, idempotency_key in (
            (TODO_ID, "primary-execution"),
            (DUE_MONITOR_TODO_ID, "own-monitor-execution"),
        )
    ]
    _advance_monitor_fixture(
        project,
        runtime,
        handoff_mode="hard_lease",
        leases=leases,
    )
    rc, open_guard = _run_cli(registry_path, runtime, *guard)
    assert rc == 0, open_guard
    auxiliary = open_guard["interaction_contract"]["cli_channel"][
        "auxiliary_monitor_poll"
    ]
    poll_args = list(_projected_cli_args(auxiliary["command"], turn_instance_id=turn))
    poll_args[poll_args.index("--result-hash") + 1] = "completed-primary-observation"
    rc, complete = _run_cli(
        registry_path,
        runtime,
        "todo",
        "complete",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        TODO_ID,
        "--agent-id",
        AGENT_ID,
        "--claimed-by",
        AGENT_ID,
        "--turn-instance-id",
        turn,
        "--evidence",
        "read-only fixture delivery validated",
        "--task-lease-idempotency-key",
        "primary-execution",
        "--task-lease-expected-version",
        "3",
    )
    assert rc == 0, complete
    rc, listed = _run_cli(
        registry_path, runtime, "todo", "list", "--goal-id", GOAL_ID
    )
    assert rc == 0, listed
    primary = next(todo for todo in listed["todos"] if todo["todo_id"] == TODO_ID)
    assert primary["status"] == "done"
    if writeback:
        rc, refresh = _run_cli(
            registry_path,
            runtime,
            "refresh-state",
            *binding,
            "--todo-id",
            TODO_ID,
            "--task-lease-idempotency-key",
            "primary-execution",
            "--task-lease-expected-version",
            "3",
            "--classification",
            "fixture_delivery_validated",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_progress",
            "--delivery-workspace-path",
            str(project),
            "--no-global-sync",
            "--suppress-external-sinks",
        )
        assert rc == 0, refresh
    if spend_first:
        spend_command = refresh["settlement_owed"]["command"]
        rc, spent = _run_cli(
            registry_path,
            runtime,
            *_projected_cli_args(spend_command, turn_instance_id=turn),
        )
        assert rc == 0, spent
        assert _spend_run_count(runtime) == 1
    rc, poll = _run_cli(registry_path, runtime, *route, *poll_args)
    assert rc == 0, (poll.get("error_code"), poll.get("reason"), poll.get("error"))
    assert poll["todo_id"] == DUE_MONITOR_TODO_ID
    assert poll["settlement_todo_id"] == TODO_ID
    assert poll["turn_continuation"]["current_turn_settled"] is spend_first
    assert poll["turn_continuation"]["next_turn_required"] is spend_first
    canonical = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id=GOAL_ID, include_leases=True
    )
    assert canonical["source_authority"] == f"{provider}_v0"
    observed = next(
        todo
        for todo in canonical["todos"]
        if todo["todo_id"] == DUE_MONITOR_TODO_ID
    )
    assert observed["result_hash"] == "completed-primary-observation"
    assert poll["todo_writeback"]["lease_proof"] == {
        "idempotency_key": "own-monitor-execution",
        "expected_version": 3,
    }
    resume = poll["settlement_resume"]
    assert resume["identity"]["todo_id"] == TODO_ID
    assert resume["identity"]["turn_instance_id"] == turn
    assert resume["grants_new_delivery"] is False
    assert resume["progress_ref"] == "$.settlement_progress"
    # The 9,336 ceiling was set on the original 8,642-character writeback.
    # Spend and settled readbacks have a separate 2,000-character ceiling.
    resume_budget = (
        9_336 if (resume["next_step"] or {}).get("kind") == "durable_writeback"
        else 2_000
    )
    assert len(json.dumps(resume, ensure_ascii=False, indent=2)) < resume_budget
    if (resume["next_step"] or {}).get("kind") == "durable_writeback":
        # Recovery specializes the completed Task to semantic closeout. Keep
        # complete authoring bounds and every argument from the admitted path.
        from loopx.cli_runtime import _build_selected_parser

        original_writeback = first["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]
        # The original advancement was admitted before the auxiliary monitor was due.
        assert "record quota monitor-poll" not in original_writeback["precondition"]
        assert "The auxiliary Monitor poll is committed" not in original_writeback["precondition"]
        guidance = resume["next_step"]["precondition"]
        assert "The auxiliary Monitor poll is committed. Settle the original advancement" in guidance
        assert "record quota monitor-poll" not in guidance
        assert resume["next_step"]["vision_authoring"] == original_writeback["vision_authoring"]
        assert "An already committed Monitor poll" not in resume["next_step"]["precondition"]

        def parsed_closeout(step):
            command = step["semantic_closeout_command_template"].replace(
                "<scale>", "single_surface").replace("<outcome>", "outcome_progress")
            # Core can project a module launcher instead of a console script.
            tokens = shlex.split(command)
            prefix = tokens[:tokens.index("refresh-state")]
            if route:
                assert prefix[:3] == ["loopx shim", *route]
            args = _projected_cli_args(command, turn_instance_id=turn)
            return prefix, vars(_build_selected_parser("refresh-state").parse_args(args))

        assert parsed_closeout(resume["next_step"]) == parsed_closeout(original_writeback)
    after_cli = poll["after"]["interaction_contract"]["cli_channel"]
    assert after_cli["settlement_resume_ref"] == "$.settlement_resume"
    assert after_cli["spend_after_validation"] is False
    assert poll["settlement_progress"]["state"] == (
        "settled"
        if spend_first
        else "spend_required"
        if writeback
        else "writeback_required"
    )
    rc, replay = _run_cli(registry_path, runtime, *poll_args)
    assert rc == 0, replay
    assert replay["replayed"] is True
    assert _classification_count(runtime, "quota_monitor_poll") == 1
    assert _spend_run_count(runtime) == int(spend_first)
    rc, released = _run_cli(
        registry_path,
        runtime,
        "task-lease",
        "release",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        DUE_MONITOR_TODO_ID,
        "--owner",
        AGENT_ID,
        "--idempotency-key",
        "own-monitor-execution",
        "--expected-version",
        "3",
    )
    assert rc == 0, released
    if spend_first:
        assert resume["next_step"] is None
        assert "settlement_owed" not in poll
    elif not writeback:
        assert resume["next_step"]["kind"] == "durable_writeback"
        writeback_command = resume["next_step"]["command_template"]
        args = tuple(
            {
                "<validated_progress>": "fixture_delivery_validated",
                "<scale>": "single_surface",
                "<outcome>": "outcome_progress",
            }.get(token, token)
            for token in _projected_cli_args(writeback_command, turn_instance_id=turn)
        )
        for replay_refresh in (False, True):
            rc, refresh = _run_cli(
                registry_path,
                runtime,
                *args,
                "--delivery-workspace-path",
                str(project),
                "--no-global-sync",
                "--suppress-external-sinks",
            )
            assert rc == 0, refresh
            assert "settlement_owed" not in refresh
            assert refresh["settlement_progress"]["state"] == "settled"
            assert [row["step_kind"] for row in refresh["settlement_result"]["receipts"]] == [
                "validation",
                "durable_writeback",
                "quota_spend",
            ]
            assert refresh.get("idempotent_replay", False) is replay_refresh
        assert _spend_run_count(runtime) == 1
    else:
        assert resume["next_step"]["kind"] == "quota_spend"
        spend_command = poll["settlement_owed"]["command"]
        spend_args = _projected_cli_args(spend_command, turn_instance_id=turn)
        for _ in range(2):
            rc, spend = _run_cli(registry_path, runtime, *spend_args)
            assert rc == 0, spend
            assert spend["settlement_identity"]["todo_id"] == TODO_ID
        assert _spend_run_count(runtime) == 1
    rc, replay = _run_cli(registry_path, runtime, *poll_args)
    assert rc == 0, replay
    assert replay["replayed"] is True
    assert replay["settlement_progress"]["state"] == "settled"
    assert replay["turn_continuation"]["current_turn_settled"] is True
    assert replay["settlement_resume"]["next_step"] is None
    assert _classification_count(runtime, "quota_monitor_poll") == 1

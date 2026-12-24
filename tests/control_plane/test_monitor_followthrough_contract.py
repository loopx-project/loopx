from __future__ import annotations

import json
from pathlib import Path

import pytest

from canonical_authority_fixture import initialize_canonical_authority
from loopx.control_plane.coordination.local_authority import (
    CanonicalAuthorityRequired,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.scheduler.monitor_poll_writeback import (
    resolve_monitor_todo_item,
    write_monitor_poll_todo_state,
)
from loopx.control_plane.scheduler.monitor_todo import (
    monitor_todo_is_actionable_open,
)
from loopx.control_plane.testing.canary_harness import (
    run_json_cli,
    write_fixture_registry,
)
from loopx.control_plane.todos.contract import resolve_next_user_task_class
from loopx.control_plane.work_items.work_lane import (
    preserve_heartbeat_receipt_bound_work_lane,
)
from loopx.quota import build_quota_should_run, record_quota_monitor_poll
from loopx.status import collect_status
from loopx.todos import (
    add_goal_todo,
    update_goal_todo,
)


GOAL_ID = "monitor-followthrough-fixture"
AGENT_ID = "codex-quality-qualification"


def _write_fixture(
    tmp_path: Path,
    *,
    provider: str = "file",
    canonical: bool = True,
    handoff_mode: str = "soft_claim",
) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    registry = project / ".loopx" / "registry.json"
    state.parent.mkdir(parents=True)
    state.write_text(
        "---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id=GOAL_ID,
        domain="loopx-platform",
        adapter_kind="harness_self_improvement",
        registered_agents=[AGENT_ID, "codex-main-control"],
        quota_allowed_slots=None,
    )
    if canonical:
        initialize_canonical_authority(
            runtime,
            GOAL_ID,
            build_todo_runtime_shadow_projection(
                goal_id=GOAL_ID,
                todos=[],
                handoff_mode=handoff_mode,
            ),
            state_path=state,
            provider=provider,
        )
    return registry, runtime, state


def _add_monitor(
    registry: Path,
    *,
    text: str,
    target_key: str,
    next_due_at: str = "2099-01-01T00:00:00+00:00",
) -> dict:
    return add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text=text,
        task_class="continuous_monitor",
        claimed_by=AGENT_ID,
        monitor_metadata={
            "target_key": target_key,
            "cadence": "1h",
            "next_due_at": next_due_at,
            "watch_only": "true",
        },
    )


def test_exact_todo_id_precedes_ambiguous_target_key(tmp_path: Path) -> None:
    registry, _runtime, _state = _write_fixture(tmp_path)
    first = _add_monitor(registry, text="Poll the first target.", target_key="shared")
    second = _add_monitor(registry, text="Poll the second target.", target_key="shared")

    resolved = resolve_monitor_todo_item(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=second["todo_id"],
        target_key="shared",
    )

    assert resolved["todo_id"] == second["todo_id"]
    with pytest.raises(ValueError, match="matched multiple todos"):
        resolve_monitor_todo_item(
            registry_path=registry,
            goal_id=GOAL_ID,
            target_key="shared",
        )
    assert first["todo_id"] != second["todo_id"]


def test_todo_update_preserves_omitted_monitor_schedule_fields(tmp_path: Path) -> None:
    registry, runtime, _state = _write_fixture(tmp_path)
    monitor = _add_monitor(
        registry,
        text="Poll a public release target.",
        target_key="public-release:42",
    )

    updated = run_json_cli(
        "todo",
        "update",
        "--goal-id",
        GOAL_ID,
        "--todo-id",
        monitor["todo_id"],
        "--role",
        "agent",
        "--agent-id",
        AGENT_ID,
        "--note",
        "No material change.",
        "--watch-only",
        registry_path=registry,
        runtime_root=runtime,
    )

    persisted = resolve_monitor_todo_item(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=updated["todo_id"],
    )
    assert persisted["target_key"] == "public-release:42"
    assert persisted["cadence"] == "1h"
    assert persisted["next_due_at"] == "2099-01-01T00:00:00+00:00"
    assert persisted["watch_only"] == "true"


def test_monitor_resume_when_is_a_supported_bounded_policy(
    tmp_path: Path,
) -> None:
    registry, _runtime, _state = _write_fixture(tmp_path)

    bounded = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Poll a merge target.",
        task_class="continuous_monitor",
        claimed_by=AGENT_ID,
        resume_when="pr_merged:owner/repo#42",
        monitor_metadata={"target_key": "public-pr:42", "cadence": "1h"},
    )
    persisted = resolve_monitor_todo_item(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=bounded["todo_id"],
    )
    assert persisted["resume_when"] == "pr_merged:owner/repo#42"
    assert persisted["next_due_at"]

    monitor = _add_monitor(
        registry,
        text="Poll a legacy merge target.",
        target_key="legacy-pr:42",
    )
    updated = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=monitor["todo_id"],
        agent_id=AGENT_ID,
        resume_when="pr_merged:owner/repo#42",
    )
    persisted = resolve_monitor_todo_item(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=updated["todo_id"],
    )
    assert persisted["resume_when"] == "pr_merged:owner/repo#42"

    assert monitor_todo_is_actionable_open(
        {
            "status": "open",
            "task_class": "continuous_monitor",
            "resume_when": "pr_merged:owner/repo#42",
            "resume_ready": False,
        }
    ) is False


def test_todo_add_cli_materializes_cadence_only_monitor_due_time(
    tmp_path: Path,
) -> None:
    registry, runtime, _state = _write_fixture(tmp_path)

    added = run_json_cli(
        "todo",
        "add",
        "--goal-id",
        GOAL_ID,
        "--role",
        "agent",
        "--text",
        "Poll a public dependency on cadence.",
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        "monitor",
        "--claimed-by",
        AGENT_ID,
        "--target-key",
        "public-dependency:cadence-only",
        "--cadence",
        "30m",
        "--watch-only",
        registry_path=registry,
        runtime_root=runtime,
    )

    persisted = resolve_monitor_todo_item(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=added["todo_id"],
    )
    assert persisted["cadence"] == "30m"
    assert persisted["next_due_at"]
    assert persisted["target_key"] == "public-dependency:cadence-only"


def test_runtime_writeback_rejects_unpromoted_legacy_monitor(
    tmp_path: Path,
) -> None:
    registry, runtime, state = _write_fixture(tmp_path, canonical=False)
    state.write_text(
        state.read_text(encoding="utf-8")
        + "\n- [ ] [P2] Legacy public monitor.\n"
        + "  <!-- loopx:todo todo_id=todo_legacy_monitor status=open "
        + "task_class=continuous_monitor claimed_by=codex-quality-qualification "
        + "target_key=legacy-public cadence=1h -->\n",
        encoding="utf-8",
    )
    before = state.read_bytes()

    with pytest.raises(CanonicalAuthorityRequired):
        write_monitor_poll_todo_state(
            registry_path=registry,
            runtime_root=runtime,
            goal_id=GOAL_ID,
            generated_at="2026-08-11T00:00:00Z",
            execute=False,
            todo_id="todo_legacy_monitor",
            result_hash="unchanged",
            agent_id=AGENT_ID,
        )

    assert state.read_bytes() == before


def _add_public_release_monitor(registry):
    return _add_monitor(
        registry,
        text="Poll a public release target.",
        target_key="public-release:42",
        next_due_at="2000-01-01T00:00:00+00:00",
    )


def test_material_poll_reloads_status_and_projects_declared_successor(
    tmp_path: Path,
) -> None:
    registry, runtime, state = _write_fixture(tmp_path)
    monitor = _add_public_release_monitor(registry)

    result = run_json_cli(
        "quota",
        "monitor-poll",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--available-capability",
        "network",
        "--todo-id",
        monitor["todo_id"],
        "--target-key",
        "public-release:42",
        "--result-hash",
        "merged-42",
        "--material-change",
        "--next-agent-todo",
        "Validate the exact merged release head.",
        "--next-action-kind",
        "validate_release_head",
        "--next-task-repository",
        "git:github.com/huangruiteng/loopx",
        "--next-required-capability",
        "network",
        "--next-continuation-policy",
        "same_agent_non_delivery",
        "--next-target-key",
        "release-head:huangruiteng/loopx#42@merged-42",
        "--next-claimed-by",
        AGENT_ID,
        "--execute",
        registry_path=registry,
        runtime_root=runtime,
    )

    successor = result["todo_writeback"]["next_todos"][0]
    assert successor["status"] == "open"
    assert successor["action_kind"] == "validate_release_head"
    assert successor["task_repository"] == "git:github.com/huangruiteng/loopx"
    assert successor["continuation_policy"] == "same_agent_non_delivery"
    assert successor["required_capabilities"] == ["network"]
    assert successor["target_key"] == "release-head:huangruiteng/loopx#42@merged-42"
    assert result["successor_todo_ids"] == [successor["todo_id"]]
    assert result["after"]["selected_todo"]["todo_id"] == successor["todo_id"]
    authoring = result["authoring_contract"]
    assert authoring["schema_version"] == "monitor_advancement_authoring_v0"
    assert authoring["monitor"] == {
        "task_class": "continuous_monitor",
        "execution": "observe_only",
    }
    assert authoring["waiting_todo"]["successor_todo_ids"] == [
        successor["todo_id"]
    ]
    assert authoring["waiting_todo"]["status"] == "open"
    # This contract owns material writeback and successor selection. Whether
    # the current CLI turn can spend quota is evaluated by should-run tests.
    assert "Validate the exact merged release head." in state.read_text(encoding="utf-8")


def test_unchanged_due_poll_reloads_status_before_followthrough_decision(
    tmp_path: Path,
) -> None:
    registry, runtime, _state = _write_fixture(tmp_path)
    monitor = _add_public_release_monitor(registry)
    status_payload = collect_status(
        registry_path=registry,
        runtime_root_override=str(runtime),
        limit=20,
    )
    reloaded_status: dict | None = None

    def reload_status() -> dict:
        nonlocal reloaded_status
        reloaded_status = collect_status(
            registry_path=registry,
            runtime_root_override=str(runtime),
            limit=20,
        )
        return reloaded_status

    result = record_quota_monitor_poll(
        status_payload,
        goal_id=GOAL_ID,
        registry_path=registry,
        execute=True,
        source="heartbeat",
        agent_id=AGENT_ID,
        todo_id=monitor["todo_id"],
        target_key="public-release:42",
        result_hash="unchanged-42",
        status_reloader=reload_status,
    )

    assert result["todo_writeback"]["material_change"] is False
    assert reloaded_status is not None
    fresh = build_quota_should_run(
        reloaded_status,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
    )
    assert result["after"]["should_run"] == fresh["should_run"]
    assert result["after"]["effective_action"] == fresh["effective_action"]
    assert result["after"].get("selected_todo") == fresh.get("selected_todo")
    assert result["decision_summary"]["after"]["should_run"] == fresh["should_run"]
    assert (
        result["decision_summary"]["after"]["effective_action"]
        == fresh["effective_action"]
    )


def test_same_turn_material_monitor_poll_is_no_spend_closeout_before_successor(
    tmp_path: Path,
) -> None:
    registry, runtime, _state = _write_fixture(tmp_path)
    admitted = _add_monitor(
        registry,
        text="[P1] Poll the admitted public release target.",
        target_key="public-release:receipt-settlement",
        next_due_at="2000-01-01T00:00:00+00:00",
    )
    turn_id = "2026-08-21T09:48:02.405Z"
    guard_args = (
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )

    guard = run_json_cli(
        *guard_args,
        registry_path=registry,
        runtime_root=runtime,
    )
    assert guard["selected_todo"]["todo_id"] == admitted["todo_id"]

    poll = run_json_cli(
        "quota",
        "monitor-poll",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        "--todo-id",
        admitted["todo_id"],
        "--target-key",
        "public-release:receipt-settlement",
        "--result-hash",
        "merged-receipt-settlement",
        "--material-change",
        "--next-agent-todo",
        "Validate the exact merged release head.",
        "--next-action-kind",
        "validate_release_head",
        "--next-task-repository",
        "git:github.com/huangruiteng/loopx",
        "--next-required-capability",
        "network",
        "--next-continuation-policy",
        "same_agent_non_delivery",
        "--next-target-key",
        "release-head:receipt-settlement",
        "--next-claimed-by",
        AGENT_ID,
        "--execute",
        registry_path=registry,
        runtime_root=runtime,
    )
    successor_id = poll["successor_todo_ids"][0]
    assert poll["after"]["selected_todo"]["todo_id"] == admitted["todo_id"]
    assert poll["turn_continuation"] == {
        "schema_version": "quota_turn_continuation_v0",
        "settlement_binding_matches_observation": True,
        "current_turn_settled": True,
        "same_turn_independent_settlement_allowed": False,
        "next_turn_required": True,
        "next_action": (
            "rerun quota should-run with a fresh --turn-instance-id before "
            "independent work"
        ),
        "reason": "the committed monitor-poll is this Turn's single settlement identity",
    }

    # The production CLI must not confuse an observation row with a committed
    # closeout. Keep the exact guard and Todo fixed while corrupting only the
    # commit evidence in this disposable runtime.
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    committed_index = index.read_text(encoding="utf-8")
    rows = [json.loads(line) for line in committed_index.splitlines()]
    for metadata in (None, {}, {"effect_id": "quota-monitor-poll:wrong-turn"}):
        mutated = [
            {**row, "quota_monitor_poll_commit": metadata}
            if row["classification"] == "quota_monitor_poll" else row
            for row in rows
        ]
        index.write_text(
            "".join(json.dumps(row) + "\n" for row in mutated), encoding="utf-8"
        )
        incomplete = run_json_cli(*guard_args, registry_path=registry, runtime_root=runtime)
        assert incomplete["effective_action"] == "unsettled_host_turn_recovery"
        assert incomplete["unsettled_host_turn_recovery"]["binding_id"] == admitted["todo_id"]
        assert incomplete["unsettled_host_turn_recovery"]["turn_instance_id"] == turn_id
        assert incomplete["settlement_progress"]["state"] == "writeback_receipt_required"
        assert incomplete.get("selected_todo") is None
        assert incomplete["normal_delivery_allowed"] is False
    index.write_text(committed_index, encoding="utf-8")

    replay = run_json_cli(
        *guard_args,
        registry_path=registry,
        runtime_root=runtime,
    )
    assert replay["heartbeat_receipt"]["settlement_identity"]["todo_id"] == admitted["todo_id"]
    assert replay["selected_todo"]["todo_id"] == admitted["todo_id"]
    assert replay["agent_lane_next_action"]["receipt_bound_monitor_phase"] == "settled"
    assert replay["should_run"] is False
    assert replay["effective_action"] == "heartbeat_settled_skip"
    assert replay["execution_obligation"]["must_attempt_work"] is False
    assert replay["heartbeat_recommendation"]["agent_must_attempt"] is False
    assert replay["interaction_contract"]["mode"] == "heartbeat_settled_skip"
    assert replay["interaction_contract"]["user_channel"]["notify"] == "DONT_NOTIFY"
    assert replay["automation_liveness"]["automation_action"] == "keep_active_quiet"
    assert replay["heartbeat_receipt"]["status"] == "replayed"

    classifications = [
        row["classification"]
        for row in map(json.loads, index.read_text(encoding="utf-8").splitlines())
    ]
    assert classifications.count("quota_monitor_poll") == 1
    assert "state_refreshed" not in classifications
    assert "quota_slot_spent" not in classifications

    next_turn_args = list(guard_args)
    next_turn_args[next_turn_args.index(turn_id)] = "2026-08-21T09:51:02.405Z"
    next_turn = run_json_cli(
        *next_turn_args,
        registry_path=registry,
        runtime_root=runtime,
    )
    assert next_turn["selected_todo"]["todo_id"] == successor_id


def _check_monitor_turn(turn_id, registry, runtime):
    guard_args = (
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
    )
    guard = run_json_cli(
        *guard_args,
        registry_path=registry,
        runtime_root=runtime,
    )
    return guard_args, guard


def test_receipt_bound_monitor_replay_requires_an_explicit_phase() -> None:
    with pytest.raises(
        ValueError,
        match="receipt-bound monitor selection requires an explicit monitor phase",
    ):
        preserve_heartbeat_receipt_bound_work_lane(
            {
                "schema_version": "work_lane_contract_v1",
                "lane": "continuous_monitor",
                "must_attempt_work": True,
            },
            selected_todo={
                "todo_id": "todo_monitor_without_phase",
                "task_class": "continuous_monitor",
                "selection_binding": "heartbeat_receipt",
            },
        )


def test_same_turn_unchanged_monitor_poll_is_already_settled(tmp_path: Path) -> None:
    registry, runtime, _state = _write_fixture(tmp_path)
    monitor = _add_monitor(
        registry,
        text="[P1] Poll an unchanged public release target.",
        target_key="public-release:unchanged-settlement",
        next_due_at="2000-01-01T00:00:00+00:00",
    )
    turn_id = "2026-08-21T10:48:02.405Z"
    guard_args, guard = _check_monitor_turn(turn_id, registry, runtime)
    assert guard["selected_todo"]["todo_id"] == monitor["todo_id"]
    poll = run_json_cli(
        "quota",
        "monitor-poll",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--runtime-profile",
        "generic_cli",
        "--turn-instance-id",
        turn_id,
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        "--todo-id",
        monitor["todo_id"],
        "--target-key",
        "public-release:unchanged-settlement",
        "--result-hash",
        "unchanged-settlement",
        "--execute",
        registry_path=registry,
        runtime_root=runtime,
    )
    assert poll["material_change"] is False
    assert poll["turn_continuation"]["settlement_binding_matches_observation"] is True
    assert poll["turn_continuation"]["current_turn_settled"] is True
    for mode in ("full", "compact", "brief", "thin"):
        prompt = run_json_cli(
            "heartbeat-prompt", f"--{mode}", "--goal-id", GOAL_ID,
            "--agent-id", AGENT_ID, "--runtime-profile", "generic_cli",
            registry_path=registry, runtime_root=runtime,
        )
        assert "Exact monitor settlement=no refresh/spend" in prompt["task_body"]
        assert "auxiliary poll: continue work" in prompt["task_body"]

    replay = run_json_cli(
        *guard_args,
        registry_path=registry,
        runtime_root=runtime,
    )
    assert replay["heartbeat_receipt"]["settlement_identity"]["todo_id"] == monitor["todo_id"]
    assert replay["selected_todo"]["todo_id"] == monitor["todo_id"]
    assert replay["agent_lane_next_action"]["receipt_bound_monitor_phase"] == "settled"
    assert replay["effective_action"] == "heartbeat_settled_skip"
    assert replay["execution_obligation"]["must_attempt_work"] is False
    assert replay["heartbeat_recommendation"]["agent_must_attempt"] is False


def test_next_user_task_class_contract_requires_explicit_semantics() -> None:
    with pytest.raises(
        ValueError,
        match=(
            "--next-user-todo requires explicit --next-user-task-class "
            r"user_action\|user_gate"
        ),
    ):
        resolve_next_user_task_class("Review the release.", None)

    assert (
        resolve_next_user_task_class("Review the release.", "user_action")
        == "user_action"
    )
    assert (
        resolve_next_user_task_class("Approve the release.", "user_gate")
        == "user_gate"
    )


def test_material_poll_reload_failure_reports_persisted_writeback(
    tmp_path: Path,
) -> None:
    registry, runtime, state = _write_fixture(tmp_path)
    monitor = _add_public_release_monitor(registry)
    status_payload = collect_status(
        registry_path=registry,
        runtime_root_override=str(runtime),
        limit=20,
    )

    def fail_status_reload() -> dict:
        raise RuntimeError("synthetic status reload failure")

    result = record_quota_monitor_poll(
        status_payload,
        goal_id=GOAL_ID,
        registry_path=registry,
        execute=True,
        source="heartbeat",
        agent_id=AGENT_ID,
        todo_id=monitor["todo_id"],
        result_hash="merged-42",
        material_change=True,
        next_agent_todo="Validate the persisted material transition successor.",
        next_action_kind="validate_material_transition",
        status_reloader=fail_status_reload,
    )

    assert result["ok"] is True
    warning = result["status_reload_warning"]
    assert warning["schema_version"] == "monitor_poll_status_reload_warning_v0"
    assert warning["error_type"] == "RuntimeError"
    assert warning["persisted_writeback"] is True
    assert warning["after_projection_fresh"] is False
    assert "rerun quota should-run" in warning["recommended_action"]
    assert result["monitor_event"]["status_reload_warning"] == warning
    successor = result["todo_writeback"]["next_todos"][0]
    assert successor["continuation_policy"] == "independent_handoff"
    assert successor["target_key"].startswith(
        f"monitor-successor:{monitor['todo_id']}:"
    )
    assert "Validate the persisted material transition successor." in state.read_text(
        encoding="utf-8"
    )


def test_todo_help_distinguishes_assignment_from_lifecycle_actor() -> None:
    from loopx.cli import build_parser

    parser = build_parser()
    todo_action = next(
        action
        for action in parser._actions
        if getattr(action, "dest", None) == "command"
    )
    todo_parser = todo_action.choices["todo"]
    claimed_by = next(
        action for action in todo_parser._actions if action.dest == "claimed_by"
    )
    agent_id = next(
        action for action in todo_parser._actions if action.dest == "agent_id"
    )

    assert "assignment target" in claimed_by.help
    assert "not the lifecycle actor" in claimed_by.help
    assert "attribute the lifecycle actor" in agent_id.help


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    "leading_monitors",
    [(), (("P2", True),), (("P0", True),), (("P0", False),), (("P0", True), ("P0", False))],
    ids=["ordinary", "restricted-p2-first", "restricted-p0-first", "executable-p0-first", "restricted-p0-then-executable-p0"],
)
def test_overdue_lower_priority_poll_returns_to_original_work(tmp_path, provider, leading_monitors):
    from test_replan_context_evidence import _settled_pair
    from test_replan_context_order import _append_runs

    registry, runtime, _ = _write_fixture(tmp_path, provider=provider)
    work = add_goal_todo(
        registry_path=registry, goal_id=GOAL_ID, role="agent", claimed_by=AGENT_ID,
        text="[P1] Validate the original result.", task_class="advancement_task",
    )
    urgent = None
    for idx, (priority, restricted) in enumerate(leading_monitors):
        created = add_goal_todo(
            registry_path=registry, goal_id=GOAL_ID, role="agent", claimed_by=AGENT_ID,
            text=f"[{priority}] Check {'restricted' if restricted else 'urgent'} material.",
            task_class="continuous_monitor",
            action_kind="private_material" if restricted else "monitor",
            monitor_metadata={
                "target_key": f"restricted:{idx}" if restricted else "public:urgent", "cadence": "1h",
                "next_due_at": "1999-01-01T00:00:00Z" if restricted else "2000-01-02T00:00:00Z",
                "expires_at": "2099-01-01T00:00:00Z",
            },
        )
        if not restricted:
            urgent = created
    monitor = add_goal_todo(
        registry_path=registry, goal_id=GOAL_ID, role="agent", claimed_by=AGENT_ID,
        text="[P2] Inspect the dependency.", task_class="continuous_monitor",
        monitor_metadata={"target_key": "public:release", "cadence": "1h",
                          "next_due_at": "2000-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z"},
    )
    index = runtime / "goals" / GOAL_ID / "runs/index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    row, _ = _settled_pair(goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=work["todo_id"])
    _append_runs(index, dict(row, delivery_outcome="outcome_progress"))
    args, guard = _check_monitor_turn("2026-08-21T10:48:02.405Z", registry, runtime)
    summary = guard["agent_todo_summary"]
    assert summary["monitor_due_count"] == len(leading_monitors) + 1
    if urgent is not None:
        assert guard["selected_todo"]["todo_id"] == urgent["todo_id"]
        assert "overdue_monitor_turn" not in summary
        assert "due_monitor_priority_preempts_advancement" in guard["work_lane_contract"]["reason_codes"]
        return
    assert guard["selected_todo"]["todo_id"] == monitor["todo_id"]
    assert summary["overdue_monitor_turn"] == {"todo_id": monitor["todo_id"], "after_todo_id": work["todo_id"]}
    assert "overdue_monitor_turn" in guard["work_lane_contract"]["reason_codes"]
    repeated = run_json_cli(*args, registry_path=registry, runtime_root=runtime)
    assert repeated["selected_todo"]["todo_id"] == monitor["todo_id"]
    assert repeated["heartbeat_receipt"]["settlement_identity"] == guard["heartbeat_receipt"]["settlement_identity"]
    poll = run_json_cli(
        "quota", "monitor-poll", *args[2:], "--todo-id", monitor["todo_id"],
        "--target-key", "public:release", "--result-hash", "unchanged", "--execute",
        registry_path=registry, runtime_root=runtime,
    )
    assert poll["turn_continuation"]["current_turn_settled"] is True
    replay = run_json_cli(*args, registry_path=registry, runtime_root=runtime)
    assert replay["effective_action"] == "heartbeat_settled_skip"
    _, following = _check_monitor_turn("2026-08-21T10:50:02.405Z", registry, runtime)
    assert following["selected_todo"]["todo_id"] == work["todo_id"]
    kinds = [json.loads(line)["classification"] for line in index.read_text().splitlines()]
    assert kinds.count("quota_monitor_poll") == 1 and "quota_slot_spent" not in kinds


def test_age_only_changes_an_unbound_repeat_offer_and_peer_watch_is_diagnostic():
    from loopx.control_plane.testing.quota_fixtures import quota_status_payload

    peer = "codex-main-control"
    common = dict(role="agent", status="open", claimed_by=AGENT_ID)
    work = dict(common, index=1, text="[P1] Verify result.", priority="P1",
                task_class="advancement_task", todo_id="todo_verify")
    poll = dict(common, index=2, text="[P2] Poll source.", priority="P2", task_class="continuous_monitor",
                todo_id="todo_poll", action_kind="monitor", schedule=None, next_due_at="2000-01-01T00:00:00Z")
    watch = dict(poll, index=3, todo_id="todo_watch", watch_only=True, claimed_by=peer)
    delivery = dict(agent_id=AGENT_ID, classification="validated_progress", todo_id="todo_verify",
                    delivery_outcome="outcome_progress", generated_at="2026-01-01T00:00:00Z")

    def decide(history, *, advance=work, monitor=poll, other=watch, extra=(), **options):
        status = quota_status_payload(
            goal_id=GOAL_ID, status="active", recommended_action="Verify result.",
            agent_todo_items=[advance, monitor, other, *extra], latest_runs=history,
            coordination={"registered_agents": [AGENT_ID, peer]},
        )
        return build_quota_should_run(status, goal_id=GOAL_ID, agent_id=AGENT_ID, **options)

    initial = decide([])
    assert initial["selected_todo"]["todo_id"] == "todo_verify"
    assert initial["agent_todo_summary"]["monitor_due_count"] == 1
    alert = initial["agent_todo_summary"]["stale_peer_watches"]
    assert alert["count"] == 1 and alert["items"][0]["todo_id"] == "todo_watch"
    assert decide([delivery])["selected_todo"]["todo_id"] == "todo_poll"
    for priority in ("P2", "P0"):
        for boundary in ({"action_kind": "private_material"}, {"action_kind": "local_department_doc"},
                         {"result_hash": "private_boundary_no_authorized_read"}):
            restricted = dict(poll, **boundary, todo_id="todo_restricted", priority=priority,
                              text=f"[{priority}] Poll restricted source.", next_due_at="1999-01-01T00:00:00Z")
            assert "overdue_monitor_turn" not in decide([delivery], monitor=restricted)["agent_todo_summary"]
            mixed = decide([delivery], other=restricted)
            assert mixed["selected_todo"]["todo_id"] == "todo_poll"
            assert mixed["agent_todo_summary"]["monitor_due_count"] == 2
            # Catch-up cannot cross the leading claim bucket to borrow unclaimed work.
            unclaimed = decide([delivery], monitor=dict(poll, claimed_by=None), other=restricted)
            assert unclaimed["selected_todo"]["todo_id"] == "todo_verify"
    urgent = dict(poll, todo_id="todo_urgent", priority="P0",
                  text="[P0] Poll urgent source.", next_due_at="2000-01-02T00:00:00Z")
    urgent_decision = decide([delivery], other=urgent)
    assert urgent_decision["selected_todo"]["todo_id"] == "todo_urgent"
    assert "overdue_monitor_turn" not in urgent_decision["agent_todo_summary"]
    restricted_p0 = dict(poll, todo_id="todo_restricted_p0", priority="P0", action_kind="private_material",
                         text="[P0] Poll restricted source.", next_due_at="1999-01-01T00:00:00Z")
    mixed_urgent = decide([delivery], other=restricted_p0, extra=(urgent,))
    assert mixed_urgent["selected_todo"]["todo_id"] == "todo_urgent"
    assert "overdue_monitor_turn" not in mixed_urgent["agent_todo_summary"]
    assert "due_monitor_priority_preempts_advancement" in mixed_urgent["work_lane_contract"]["reason_codes"]
    checked = {"agent_id": AGENT_ID, "classification": "quota_monitor_poll",
               "generated_at": "2026-01-01T01:00:00Z", "monitor_event": {"todo_id": "todo_poll"}}
    for guard in (
        decide([dict(delivery, agent_id=peer)]),
        decide([dict(delivery, generated_at="1999-12-31T23:59:59Z")]),
        decide([delivery, checked]),
        decide([delivery], requested_action_todo_id="todo_verify"),
        decide([delivery], advance=dict(work, priority="P0", text="[P0] Verify result.")),
        decide([delivery], monitor=dict(poll, watch_only=True)),
        decide([delivery], monitor=dict(poll, required_capabilities=["network"]), available_capabilities=[]),
        decide([delivery], monitor=dict(poll, expires_at="2001-01-01T00:00:00Z")),
        decide([delivery], monitor=dict(poll, last_checked_at="2026-01-01T00:00:00Z")),
        decide([delivery], monitor=dict(poll, action_kind="private_material")),
    ):
        assert guard["selected_todo"]["todo_id"] == "todo_verify"
    for other in (dict(watch, last_checked_at="2026-01-01T00:00:00Z"),
                  dict(watch, next_due_at="2099-01-01T00:00:00Z")):
        assert "stale_peer_watches" not in decide([], other=other)["agent_todo_summary"]

"""A portfolio is a set of possibilities until the Agent binds a Turn."""
from __future__ import annotations

import json

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime
from loopx.control_plane.quota.should_run import build_quota_should_run
from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from loopx.control_plane.testing.quota_fixtures import quota_status_payload, quota_todo_item
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
from test_quota_settlement_cli import (
    AGENT_ID, ALTERNATIVE_TODO_ID, GOAL_ID, TODO_ID, _classification_count,
    _initialize_fixture_authority, _initialize_git_checkout, _run_cli, _write_fixture,
)


def _decision(*, primary="P1", **options):
    def task(index, priority, todo_id):
        return quota_todo_item(todo_id=todo_id, index=index, priority=priority,
                               claimed_by=AGENT_ID, title=f"Validate segment {index}.")

    tasks = [task(1, primary, TODO_ID), *[task(i, "P1", f"todo_pending_{i}") for i in range(2, 13)],
             task(13, "P2", ALTERNATIVE_TODO_ID)]
    tasks[-1]["required_capabilities"] = ["network"]
    status = quota_status_payload(
        goal_id=GOAL_ID, status="active", agent_todo_items=tasks,
        recommended_action=tasks[0]["text"], next_action=tasks[0]["text"],
        coordination={"registered_agents": [AGENT_ID]},
        latest_runs=[dict(classification="validated_progress", agent_id=AGENT_ID,
                          delivery_outcome="outcome_progress", todo_id=TODO_ID,
                          turn_instance_id=f"slice-{i}", generated_at=f"2026-09-26T00:00:0{i}Z")
                     for i in (3, 2, 1)],
    )
    return build_quota_should_run(status, goal_id=GOAL_ID, agent_id=AGENT_ID,
                                 turn_instance_id="choose-next", **options)


def test_deep_choice_survives_caps_and_signed_host_projection():
    packet = _decision(available_capabilities=["network"])
    assert not packet.get("selected_todo") and not packet.get("agent_lane_next_action")
    assert "advancement_choice" not in packet["agent_todo_summary"]
    authority = extract_turn_authority({"turn_envelope": build_turn_envelope(packet)})
    assert not authority.get("selected_todo")
    portfolio = authority["action"]["action_portfolio"]
    assert portfolio == packet["action_portfolio"] and "primary" not in portfolio
    assert portfolio["selection_policy"]["recommendation_role"] == "none"
    suggestions = portfolio["suggested_actions"]
    assert len(suggestions) == 3
    assert all("selection_role" not in row for row in suggestions)
    turns = {row["todo_id"]: row["recent_progress_turns"] for row in suggestions}
    assert turns[TODO_ID] == 3 and turns[ALTERNATIVE_TODO_ID] == 0
    assert packet["interaction_contract"]["cli_channel"]["selection_required"] is True
    assert authority["action"]["delivery_allowed"] is False


def test_choice_does_not_displace_urgent_work_or_grant_capabilities():
    urgent = _decision(primary="P0", available_capabilities=["network"])
    assert urgent["selected_todo"]["todo_id"] == TODO_ID
    missing = _decision(available_capabilities=[])
    assert missing["selected_todo"]["todo_id"] == TODO_ID
    assert ALTERNATIVE_TODO_ID not in {
        row["todo_id"] for row in missing["action_portfolio"]["suggested_actions"]
    }


@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_repeated_turns_expose_both_paths_and_settle_only_the_explicit_choice(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    with state.open("a") as source:
        source.write("- [ ] [P2] Verify the export.\n"
                     f"  <!-- loopx:todo todo_id={ALTERNATIVE_TODO_ID} status=open claimed_by={AGENT_ID} "
                     "task_class=advancement_task action_kind=validate -->\n")
    config = json.loads(registry.read_text())
    config["goals"][0]["quota"]["allowed_slots"] = 12
    registry.write_text(json.dumps(config))
    _initialize_git_checkout(project)
    _initialize_fixture_authority(project, runtime, provider=provider)

    for index, choice in enumerate([TODO_ID] * 3 + [ALTERNATIVE_TODO_ID, TODO_ID]):
        binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", f"slice-{index}")
        guard = ("quota", "should-run", "--codex-app", *binding)
        rc, packet = _run_cli(registry, runtime, *guard, cwd=project)
        assert rc == 0 and packet["should_run"]
        if index >= 3:
            assert not packet.get("selected_todo")
            assert "primary" not in packet["action_portfolio"]
            horizon = packet["planning_horizon"]
            assert not horizon.get("selected_todo_id")
            assert {row["todo_id"] for row in horizon["work_items"] if row["planning_state"] == "runnable"} == {
                TODO_ID, ALTERNATIVE_TODO_ID,
            }
            assert packet["interaction_contract"]["cli_channel"]["selection_required"] is True
            assert _classification_count(runtime, "quota_slot_spent") == index
        rc, bound = _run_cli(registry, runtime, *guard, "--todo-id", choice, cwd=project)
        assert rc == 0 and bound["selected_todo"]["todo_id"] == choice
        rc, _ = _run_cli(registry, runtime, "refresh-state", *binding, "--todo-id", choice,
            "--classification", "validated_progress", "--delivery-batch-scale", "implementation",
            "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
            "--no-global-sync", "--suppress-external-sinks", "--settle-turn", "--settlement-receipt", cwd=project)
        assert rc == 0 and _classification_count(runtime, "quota_slot_spent") == index + 1
        if index == 3:
            rc, replay = _run_cli(registry, runtime, *guard, cwd=project)
            assert rc == 0 and not replay["should_run"]
            assert _classification_count(runtime, "quota_slot_spent") == index + 1

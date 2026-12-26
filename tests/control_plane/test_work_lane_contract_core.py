from __future__ import annotations

import os

import pytest

from loopx.control_plane.testing.quota_fixtures import quota_status_payload
from loopx.control_plane.quota.selected_todo_projection import (
    selected_todo_projection,
)
from loopx.control_plane.scheduler.execution_context import (
    scheduler_execution_context_for_runtime_profile,
)
from loopx.control_plane.todos.summary_item import todo_text_content_revision
from loopx.control_plane.work_items.work_lane import (
    build_work_lane_contract,
    preserve_heartbeat_receipt_bound_work_lane,
    scoped_user_gate_due_monitor_contract,
)
from loopx.control_plane.work_items.work_lane_context import (
    item_progress_scope,
    latest_run_progress_scope,
)
from loopx.quota import build_quota_should_run
from loopx.status import compact_post_handoff_run

GOAL_ID = "work-lane-policy-fixture"
PAST_DUE_AT = "2000-01-01T00:00:00+00:00"


def test_scoped_gate_monitor_keeps_canonical_revision_for_selected_work_readback() -> None:
    revision = "sha256:" + "a" * 64
    lane = scoped_user_gate_due_monitor_contract(
        {
            "selected_executable": {
                "todo_id": "todo_monitor",
                "text": "Observe the independent target.",
                "content_revision": revision,
                "status": "open",
                "task_class": "continuous_monitor",
                "claimed_by": "agent-a",
            }
        },
        current_contract={"lane": "advancement_task"},
    )

    assert lane is not None
    assert lane["monitor_due_items"][0]["content_revision"] == revision
    selected = selected_todo_projection(
        agent_lane_next_action=None,
        work_lane_contract=lane,
    )
    assert selected is not None
    assert selected["content_revision"] == revision


def _status(
    *,
    agent_todo_items: list[dict],
    status: str = "monitor_backlog_fairness",
    next_action: str = "Observe dependency state and then advance backlog if unchanged.",
    latest_runs: list[dict] | None = None,
) -> dict:
    return quota_status_payload(
        goal_id=GOAL_ID,
        status=status,
        agent_todo_items=agent_todo_items,
        recommended_action=next_action,
        next_action=next_action,
        latest_runs=latest_runs,
    )


def _monitor_and_advancement() -> list[dict]:
    return [
        {
            "index": 1,
            "text": "[P0] Monitor one overdue dependency.",
            "role": "agent",
            "status": "open",
            "priority": "P0",
            "task_class": "continuous_monitor",
            "action_kind": "monitor",
            "next_due_at": PAST_DUE_AT,
        },
        {
            "index": 2,
            "text": "[P1] Advance the bounded product slice.",
            "role": "agent",
            "status": "open",
            "priority": "P1",
            "task_class": "advancement_task",
        },
    ]


def test_unchanged_monitor_attempt_yields_to_advancement() -> None:
    unchanged_poll = {
        "classification": "quota_monitor_poll",
        "agent_id": "codex-fixture",
        "health_check": "due monitor observation unchanged; no quota spend",
        "monitor_event": {
            "monitor_mode": "due_monitor_observed_without_material_transition",
            "material_change": False,
        },
    }
    payload = _status(
        agent_todo_items=_monitor_and_advancement(),
        next_action="Advance the bounded product slice.",
        latest_runs=[unchanged_poll],
    )
    guard = build_quota_should_run(
        payload,
        goal_id=GOAL_ID,
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
    )
    lane = guard["work_lane_contract"]

    assert lane["lane"] == "advancement_task"
    assert "auxiliary_monitor_poll" not in lane
    assert lane["reason_codes"] == [
        "open_agent_todo",
        "due_monitor_context",
        "monitor_attempt_already_recorded",
    ]
    assert guard["recommended_action"] == "[P1] Advance the bounded product slice."
    channel = guard["interaction_contract"]["agent_channel"]
    assert channel["must_attempt"] is True
    assert channel["delivery_allowed"] is True
    assert channel["quiet_noop_allowed"] is False
    assert "advance" in channel["primary_action"].lower()


@pytest.mark.parametrize("priority", ["P1", "P2"])
def test_future_monitor_cannot_hide_executable_advancement(priority: str) -> None:
    items = _monitor_and_advancement()
    items[0]["next_due_at"] = "2999-01-01T00:00:00+00:00"
    items[1].update(
        {
            "todo_id": f"todo_advancement_{priority.lower()}",
            "priority": priority,
            "text": f"[{priority}] Advance the bounded product slice.",
        }
    )
    payload = _status(
        agent_todo_items=items,
        next_action=f"[{priority}] Advance the bounded product slice.",
    )

    guard = build_quota_should_run(
        payload,
        goal_id=GOAL_ID,
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
    )
    lane = guard["work_lane_contract"]
    channel = guard["interaction_contract"]["agent_channel"]

    assert lane["lane"] == "advancement_task"
    assert guard["recommended_action"] == f"[{priority}] Advance the bounded product slice."
    assert channel["must_attempt"] is True
    assert channel["delivery_allowed"] is True
    assert channel["quiet_noop_allowed"] is False
    assert guard["scheduler_hint"]["cadence_class"] == "active_work"


def test_due_monitor_preempts_lower_priority_advancement() -> None:
    payload = _status(agent_todo_items=_monitor_and_advancement())
    guard = build_quota_should_run(payload, goal_id=GOAL_ID)
    lane = guard["work_lane_contract"]

    assert lane["lane"] == "continuous_monitor"
    assert lane["monitor_due_count"] == 1
    assert lane["selected_todo_id"]
    assert guard["recommended_action"] == "[P0] Monitor one overdue dependency."


@pytest.mark.parametrize("boundary", [
    {"action_kind": "private_monitor"},
    {"result_hash": "private_boundary_no_authorized_read"},
    {"next_due_at": "2099-01-01T00:00:00Z"},
    {"required_capabilities": ["network"]},
])
def test_auxiliary_poll_cannot_promote_restricted_or_future_work(boundary) -> None:
    items = _monitor_and_advancement()
    items[0].update(todo_id="todo_ordinary", priority="P2", text="[P2] Check source.", **boundary)
    guard = build_quota_should_run(
        _status(agent_todo_items=items), goal_id=GOAL_ID,
        available_capabilities=["shell"], turn_instance_id="turn-bounded-monitor",
    )
    lane = guard["work_lane_contract"]
    assert lane["lane"] == "advancement_task"
    assert "auxiliary_monitor_poll" not in lane
    assert "auxiliary_monitor_poll" not in guard["interaction_contract"]["cli_channel"]


@pytest.mark.parametrize(("watch_priority", "expected"), [
    ("P0", "todo_watch"), ("P3", "todo_ordinary"),
])
def test_one_auxiliary_observation_follows_the_ranked_due_head(watch_priority, expected) -> None:
    items = _monitor_and_advancement()
    items[0].update(todo_id="todo_ordinary", priority="P2", text="[P2] Observe source.")
    items.insert(1, {
        **items[0], "index": 3, "todo_id": "todo_watch", "watch_only": "true",
        "priority": watch_priority, "text": f"[{watch_priority}] Watch source.",
    })
    guard = build_quota_should_run(
        _status(agent_todo_items=items), goal_id=GOAL_ID, turn_instance_id="turn-mixed-due",
    )
    lane = guard["work_lane_contract"]
    assert lane["lane"] == "advancement_task"
    poll = lane["auxiliary_monitor_poll"]
    assert poll["selected_todo_id"] == expected
    assert [item["todo_id"] for item in poll["monitor_due_items"]] == [expected]


def test_due_watch_only_monitor_is_an_auxiliary_no_spend_route() -> None:
    items = _monitor_and_advancement()
    items[0].update(
        {
            "todo_id": "todo_watch_due",
            "watch_only": "true",
        }
    )
    items[1].update(
        {
            "todo_id": "todo_advancement",
        }
    )
    payload = _status(
        agent_todo_items=items,
        next_action="Advance the bounded product slice.",
    )
    turn_instance_id = "turn-watch-only-auxiliary"
    guard = build_quota_should_run(
        payload,
        goal_id=GOAL_ID,
        turn_instance_id=turn_instance_id,
    )

    assert guard["recommended_action"] == "[P1] Advance the bounded product slice."
    lane = guard["work_lane_contract"]
    assert lane["lane"] == "advancement_task"
    assert lane["auxiliary_monitor_poll"] == {
        "schema_version": "auxiliary_monitor_poll_v0",
        "required": False,
        "preempts_advancement": False,
        "spend_policy": "no_spend",
        "continuation": "advancement_remains_primary",
        "monitor_due_count": 1,
        "monitor_due_items": [
            {
                "index": 1,
                "text": "[P0] Monitor one overdue dependency.",
                "content_revision": todo_text_content_revision(
                    "[P0] Monitor one overdue dependency."
                ),
                "todo_id": "todo_watch_due",
                "status": "open",
                "priority": "P0",
                "task_class": "continuous_monitor",
                "action_kind": "monitor",
                "next_due_at": PAST_DUE_AT,
                "watch_only": "true",
            }
        ],
        "selected_todo_id": "todo_watch_due",
        "selected_next_due_at": PAST_DUE_AT,
    }
    summary = guard["agent_todo_summary"]
    assert summary["watch_only_monitor_due_count"] == 1
    assert summary["watch_only_monitor_due_items"][0]["todo_id"] == (
        "todo_watch_due"
    )
    interaction = guard["interaction_contract"]
    assert interaction["agent_channel"]["auxiliary_monitor_poll"][
        "required"
    ] is False
    auxiliary_cli = interaction["cli_channel"]["auxiliary_monitor_poll"]
    assert auxiliary_cli["schema_version"] == "auxiliary_monitor_poll_cli_v0"
    assert auxiliary_cli["availability"] == "ready"
    assert auxiliary_cli["turn_instance_id"] == turn_instance_id
    assert auxiliary_cli["spend_policy"] == "no_spend"
    assert f"--turn-instance-id {turn_instance_id}" in auxiliary_cli["command"]
    assert "--todo-id todo_watch_due" in auxiliary_cli["command"]
    assert "--use-current-task-lease" in auxiliary_cli["command"]
    if os.name == "nt":
        assert '--result-hash "$(if (-not $env:LOOPX_MONITOR_RESULT_HASH)' in auxiliary_cli["command"]
    else:
        assert '--result-hash "${LOOPX_MONITOR_RESULT_HASH:?}"' in auxiliary_cli["command"]
    assert auxiliary_cli["command"].endswith("--execute")
    assert "--material-change --execute" in auxiliary_cli[
        "material_change_command"
    ]
    assert auxiliary_cli["input_contract"] == {
        "schema_version": "auxiliary_monitor_observation_input_v0",
        "result_hash": {
            "required": True,
            "environment_variable": "LOOPX_MONITOR_RESULT_HASH",
            "source": "fresh_external_observation_digest",
        },
        "material_change": {
            "required": True,
            "unchanged_command_key": "command",
            "changed_command_key": "material_change_command",
        },
        "task_lease_proof": {
            "required_when": "canonical_hard_lease",
            "source": "canonical_lease_or_same_turn_receipt",
            "acquires_or_renews_lease": False,
        },
    }


def test_due_watch_only_monitor_without_turn_binding_is_not_executable() -> None:
    items = _monitor_and_advancement()
    items[0].update({"todo_id": "todo_watch_due", "watch_only": "true"})
    items[1]["todo_id"] = "todo_advancement"

    guard = build_quota_should_run(
        _status(agent_todo_items=items),
        goal_id=GOAL_ID,
    )

    auxiliary_cli = guard["interaction_contract"]["cli_channel"][
        "auxiliary_monitor_poll"
    ]
    assert auxiliary_cli["availability"] == "turn_binding_required"
    assert auxiliary_cli["reason_code"] == (
        "auxiliary_monitor_turn_instance_id_missing"
    )
    assert "command" not in auxiliary_cli
    assert "material_change_command" not in auxiliary_cli


def test_watch_only_priority_cannot_hide_an_ordinary_due_monitor() -> None:
    items = _monitor_and_advancement()
    items[0].update(
        {
            "todo_id": "todo_watch_due",
            "watch_only": "true",
        }
    )
    items.insert(
        1,
        {
            "index": 3,
            "todo_id": "todo_ordinary_due",
            "text": "[P1] Poll the ordinary due dependency.",
            "role": "agent",
            "status": "open",
            "priority": "P1",
            "task_class": "continuous_monitor",
            "action_kind": "monitor",
            "next_due_at": PAST_DUE_AT,
        },
    )
    items[-1].update(
        {
            "priority": "P2",
            "text": "[P2] Advance the bounded product slice.",
        }
    )
    payload = _status(agent_todo_items=items)

    guard = build_quota_should_run(payload, goal_id=GOAL_ID)
    lane = guard["work_lane_contract"]

    assert lane["lane"] == "continuous_monitor"
    assert lane["selected_todo_id"] == "todo_ordinary_due"
    assert lane["monitor_due_items"][0]["todo_id"] == "todo_ordinary_due"
    assert lane.get("auxiliary_monitor_poll") is None


def test_receipt_bound_advancement_retains_auxiliary_due_monitor_context() -> None:
    due_monitor = {
        "todo_id": "todo_due_monitor",
        "task_class": "continuous_monitor",
        "status": "open",
    }
    preserved = preserve_heartbeat_receipt_bound_work_lane(
        {
            "schema_version": "work_lane_contract_v1",
            "lane": "continuous_monitor",
            "obligation": "attempt_due_monitor",
            "must_attempt_work": True,
            "monitor_kind": "todo_monitor_due",
            "monitor_due_count": 1,
            "monitor_due_items": [due_monitor],
        },
        selected_todo={
            "todo_id": "todo_bound_advancement",
            "task_class": "advancement_task",
            "selection_binding": "heartbeat_receipt",
        },
    )

    assert preserved is not None
    assert preserved["selected_todo_id"] == "todo_bound_advancement"
    assert preserved["monitor_due_items"] == [due_monitor]
    assert "auxiliary_monitor_observation_allowed" in preserved["reason_codes"]
    assert preserved["monitor_policy"] == (
        "auxiliary_no_spend_observation_then_continue_bound_todo"
    )


@pytest.mark.parametrize("contract", [
    None,
    {},
    {"monitor_kind": "todo_monitor_due", "must_attempt_work": False},
    {"monitor_kind": "todo_monitor_due", "must_attempt_work": 1},
    {"monitor_kind": "external_monitor", "must_attempt_work": True},
])
def test_bound_advancement_does_not_invent_due_monitor_authority(contract) -> None:
    preserved = preserve_heartbeat_receipt_bound_work_lane(
        contract,
        selected_todo={
            "todo_id": "todo_bound_advancement",
            "task_class": "advancement_task",
            "selection_binding": "heartbeat_receipt",
        },
    )

    assert preserved is contract


def test_quiet_monitor_explains_blocked_non_monitor_todos() -> None:
    payload = _status(
        agent_todo_items=[
            {
                "index": 1,
                "text": "[P0] Wait for the blocked product dependency.",
                "role": "agent",
                "status": "blocked",
                "priority": "P0",
                "task_class": "advancement_task",
            },
            {
                "index": 2,
                "text": "[P1] Preserve the explicit blocker.",
                "role": "agent",
                "status": "blocked",
                "priority": "P1",
                "task_class": "blocker",
            },
            {
                "index": 3,
                "text": "[P3] Check the dependency next week.",
                "role": "agent",
                "status": "open",
                "priority": "P3",
                "task_class": "continuous_monitor",
                "action_kind": "monitor",
                "next_due_at": "2999-01-01T00:00:00+00:00",
            },
        ],
        next_action="Wait for a material dependency transition.",
    )

    guard = build_quota_should_run(payload, goal_id=GOAL_ID)
    lane = guard["work_lane_contract"]

    assert guard["effective_action"] == "monitor_quiet_skip"
    assert lane["non_runnable_non_monitor_count"] == 2
    assert lane["reason_codes"] == ["non_runnable_non_monitor_todos_present"]
    assert "no executable advancement todo is runnable" in guard["reason"]
    assert "all visible open agent todos are monitor-class" not in guard["reason"]


def test_true_monitor_only_lane_keeps_existing_reason_code() -> None:
    payload = _status(
        agent_todo_items=[
            {
                "index": 1,
                "text": "[P3] Check the dependency next week.",
                "role": "agent",
                "status": "open",
                "priority": "P3",
                "task_class": "continuous_monitor",
                "action_kind": "monitor",
                "next_due_at": "2999-01-01T00:00:00+00:00",
            },
        ],
        next_action="Wait for a material dependency transition.",
    )

    guard = build_quota_should_run(payload, goal_id=GOAL_ID)
    lane = guard["work_lane_contract"]

    assert guard["effective_action"] == "monitor_quiet_skip"
    assert lane["non_runnable_non_monitor_count"] == 0
    assert lane["reason_codes"] == ["monitor_todo_only"]


def test_work_lane_context_progress_scope_sources() -> None:
    payload = _status(
        agent_todo_items=_monitor_and_advancement(),
        status="side_bypass_dependency_observation",
        next_action="Observe dependency state and then advance backlog if unchanged.",
    )
    item = payload["attention_queue"]["items"][0]

    assert item_progress_scope(item) == "primary_goal"
    assert latest_run_progress_scope(
        {"classification": "runner_dependency_observed"}
    ) == "primary_goal"
    assert latest_run_progress_scope(
        {
            "classification": "runner_dependency_observed",
            "progress_scope": "primary_goal",
        }
    ) == "primary_goal"
    for explicit in ("goal", "agent_lane", "dependency_observation", "unrecognized_scope"):
        assert latest_run_progress_scope(
            {"classification": "runner_dependency_observed", "progress_scope": explicit}
        ) == explicit
    item["progress_scope"] = "dependency_observation"
    assert item_progress_scope(item) == "dependency_observation"
    item.pop("progress_scope")
    item["project_asset"]["progress_scope"] = "dependency_observation"
    assert item_progress_scope(item) == "dependency_observation"
    unknown = _status(agent_todo_items=[_monitor_and_advancement()[1]])
    unknown["attention_queue"]["items"][0]["project_asset"]["progress_scope"] = "unrecognized_scope"
    assert build_quota_should_run(unknown, goal_id=GOAL_ID)["work_lane_contract"]["lane"] == "advancement_task"


def test_post_handoff_compaction_keeps_authored_scope_without_inventing_one() -> None:
    for scope in ("goal", "agent_lane"):
        compact = compact_post_handoff_run({
            "classification": "dependency_observed_in_narrative",
            "progress_scope": scope,
        })
        assert compact["progress_scope"] == scope
        assert latest_run_progress_scope(compact) == scope
    historical = compact_post_handoff_run({"classification": "dependency_observed_in_narrative"})
    assert "progress_scope" not in historical
    assert latest_run_progress_scope(historical) == "primary_goal"


@pytest.mark.parametrize("delivery_outcome", [None, "surface_only"])
def test_narrative_status_cannot_change_work_lane_obligation(delivery_outcome: str | None) -> None:
    run = {"classification": "routine_progress"}
    if delivery_outcome:
        run.update(delivery_outcome=delivery_outcome, delivery_batch_scale="implementation")
    payload = _status(
        agent_todo_items=[_monitor_and_advancement()[1]],
        status="routine_progress",
        next_action="Advance the bounded product slice.",
    )
    item = payload["attention_queue"]["items"][0]
    item["handoff_readiness"] = {"post_handoff_latest_run": run}
    baseline = build_quota_should_run(payload, goal_id=GOAL_ID)
    run["classification"] = "routine_progress_dependency_observation_note"
    item["status"] = "routine_progress_dependency_observation_note"
    changed = build_quota_should_run(payload, goal_id=GOAL_ID)

    expected = (
        "advance_primary_outcome_or_write_blocker"
        if delivery_outcome else "advance_one_bounded_segment"
    )
    assert baseline["work_lane_contract"]["obligation"] == expected
    assert changed["work_lane_contract"]["obligation"] == expected
    assert changed["work_lane_contract"]["lane"] == "advancement_task"
    if delivery_outcome:
        assert changed["work_lane_contract"]["outcome_followthrough"]["required"] is True


@pytest.mark.parametrize("agent_items,user_items", [
    (_monitor_and_advancement()[:1], []),
    ([{**_monitor_and_advancement()[0], "next_due_at": "2999-01-01T00:00:00+00:00"}], []),
    ([], [{"index": 1, "text": "[P1] Owner must approve the step.", "role": "user", "status": "open"}]),
])
def test_narrative_status_keeps_typed_monitor_and_user_gates(
    agent_items: list[dict], user_items: list[dict],
) -> None:
    payload = quota_status_payload(
        goal_id=GOAL_ID, status="routine_progress", agent_todo_items=agent_items,
        user_todo_items=user_items, recommended_action="Observe the typed work state.",
    )
    before = build_quota_should_run(payload, goal_id=GOAL_ID)
    payload["attention_queue"]["items"][0]["status"] = "routine_progress_dependency_observation_note"
    after = build_quota_should_run(payload, goal_id=GOAL_ID)
    assert after.get("work_lane_contract") == before.get("work_lane_contract")
    assert after["should_run"] == before["should_run"]
    assert after["heartbeat_recommendation"]["recommended_mode"] == before["heartbeat_recommendation"]["recommended_mode"]


def test_auxiliary_poll_preserves_full_eligible_due_count_across_sampled_lanes() -> None:
    base_monitor, advancement = _monitor_and_advancement()
    advancement.update(todo_id="todo_advancement", priority="P1", text="[P1] Deliver core slice.")
    watches = [
        {
            **base_monitor,
            "index": index + 2,
            "todo_id": f"todo_watch_{index}",
            "priority": "P2",
            "watch_only": "true",
            "next_due_at": PAST_DUE_AT,
            "text": f"[P2] Watch upstream feed {index}.",
        }
        for index in range(5)
    ]
    ordinary = [
        {
            **base_monitor,
            "index": index + 7,
            "todo_id": f"todo_ordinary_{index}",
            "priority": "P2",
            "next_due_at": PAST_DUE_AT,
            "text": f"[P2] Poll legacy due-only check {index}.",
        }
        for index in range(4)
    ]
    for item in ordinary:
        item.pop("cadence", None)
    guard = build_quota_should_run(
        _status(agent_todo_items=[advancement, *watches, *ordinary]),
        goal_id=GOAL_ID,
        turn_instance_id="turn-nine-due-monitors",
    )
    summary = guard["agent_todo_summary"]
    assert summary["monitor_due_count"] == 9
    assert summary["watch_only_monitor_due_count"] == 5
    assert len(summary["monitor_due_items"]) == 1
    poll = guard["work_lane_contract"]["auxiliary_monitor_poll"]
    assert poll["monitor_due_count"] == 9
    assert len(poll["monitor_due_items"]) == 1

    # When ordinary polling is suppressed or restricted, only watch-only due monitors count.
    suppressed = build_work_lane_contract(
        progress_scope="primary_goal",
        external_poll_signal=False,
        todo_counts={"open": 10, "advancement": 1, "monitor": 9, "complete": True},
        monitor_due_count=9,
        due_monitor_items=summary["monitor_due_items"],
        watch_only_monitor_due_count=5,
        watch_only_due_monitor_items=summary["watch_only_monitor_due_items"],
        non_watch_only_due_monitor_items=summary["non_watch_only_monitor_due_items"],
        first_advancement=advancement,
        due_monitor_preempts_advancement=False,
        outcome_followthrough=None,
        next_action_requires_advancement=False,
        monitor_due_item_limit=1,
        monitor_attempt_already_recorded=True,
    )
    assert suppressed is not None
    assert suppressed["auxiliary_monitor_poll"]["monitor_due_count"] == 5
    assert suppressed["auxiliary_monitor_poll"]["selected_todo_id"] == "todo_watch_0"

    restricted_ordinary = [{**ordinary[0], "action_kind": "private_monitor"}]
    restricted_guard = build_quota_should_run(
        _status(agent_todo_items=[advancement, *watches, *restricted_ordinary]),
        goal_id=GOAL_ID,
        turn_instance_id="turn-restricted-plus-watches",
    )
    assert restricted_guard["agent_todo_summary"]["monitor_due_count"] == 6
    assert restricted_guard["agent_todo_summary"]["eligible_non_watch_only_monitor_due_count"] == 0
    assert restricted_guard["work_lane_contract"]["auxiliary_monitor_poll"]["monitor_due_count"] == 5

    # Swapping a restricted ordinary monitor between index 0 and index 1 yields identical eligible count (5 + 3 = 8).
    for restricted_idx in (0, 1):
        mixed_ordinary = [
            {**item, "action_kind": "private_monitor"} if idx == restricted_idx else dict(item)
            for idx, item in enumerate(ordinary)
        ]
        mixed_guard = build_quota_should_run(
            _status(agent_todo_items=[advancement, *watches, *mixed_ordinary]),
            goal_id=GOAL_ID,
            turn_instance_id=f"turn-mixed-restricted-{restricted_idx}",
        )
        mixed_summary = mixed_guard["agent_todo_summary"]
        assert mixed_summary["monitor_due_count"] == 9
        assert mixed_summary["watch_only_monitor_due_count"] == 5
        assert mixed_summary["eligible_non_watch_only_monitor_due_count"] == 3
        mixed_poll = mixed_guard["work_lane_contract"]["auxiliary_monitor_poll"]
        assert mixed_poll["monitor_due_count"] == 8
        assert mixed_poll["selected_todo_id"] == "todo_watch_0"

    # A restricted claimed ordinary head must not count an unclaimed lower-bucket ordinary monitor.
    cross_bucket_restricted = build_work_lane_contract(
        progress_scope="primary_goal",
        external_poll_signal=False,
        todo_counts={"open": 8, "advancement": 1, "monitor": 7, "complete": True},
        monitor_due_count=7,
        due_monitor_items=[watches[0]],
        watch_only_monitor_due_count=5,
        watch_only_due_monitor_items=[watches[0]],
        non_watch_only_due_monitor_items=[{**ordinary[0], "action_kind": "private_monitor"}],
        eligible_non_watch_only_monitor_due_count=1,
        first_advancement=advancement,
        due_monitor_preempts_advancement=False,
        outcome_followthrough=None,
        next_action_requires_advancement=False,
        monitor_due_item_limit=1,
    )
    assert cross_bucket_restricted is not None
    assert cross_bucket_restricted["auxiliary_monitor_poll"]["monitor_due_count"] == 5
    assert cross_bucket_restricted["auxiliary_monitor_poll"]["selected_todo_id"] == "todo_watch_0"

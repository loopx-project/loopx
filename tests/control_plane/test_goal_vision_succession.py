from __future__ import annotations

import pytest

from loopx.control_plane.goals.goal_frontier import (
    acceptance_gaps_from_agent_vision,
    derive_goal_frontier_replan_obligation_from_summaries,
)
from tests.control_plane.outcome_fixture import checkpoint_sample
from loopx.control_plane.goals.goal_frontier.replan_rules import project_outcome_continuity
from loopx.control_plane.todos.quota_summary import (
    compact_quota_todo_summary_for_payload,
    summarize_user_todos_for_quota,
)
from loopx.control_plane.todos.todo_summary import compact_todo_group

AGENT_ID = "fixture-agent"


def vision(state: str) -> dict[str, object]:
    return {
        "schema_version": "goal_vision_replan_contract_v0",
        "agent_id": AGENT_ID,
        "state": state,
        "vision_patch": {
            "vision_summary": "Complete one bounded stage.",
            "acceptance_summary": "Stage evidence is complete.",
        },
        "generated_at": "2026-07-12T00:00:00Z",
    }


@pytest.mark.parametrize("state", ["vision_closed", "closed", "satisfied"])
@pytest.mark.parametrize("goal_status", ["active", "active-read-only"])
def test_active_goal_closed_stage_requires_successor_vision(
    state: str,
    goal_status: str,
) -> None:
    gaps = acceptance_gaps_from_agent_vision(vision(state), goal_status=goal_status)

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_successor_required"
    assert gaps[0]["advancement_policy"] == "repeat_until_closed"


@pytest.mark.parametrize(
    ("state", "goal_status"),
    [
        ("vision_closed", "completed"),
        ("retired", "active"),
        ("retired_or_superseded", "active"),
        ("superseded", "active"),
        ("no_followup", "active"),
    ],
)
def test_terminal_goal_or_lane_closure_does_not_require_successor(
    state: str,
    goal_status: str,
) -> None:
    assert (
        acceptance_gaps_from_agent_vision(
            vision(state),
            goal_status=goal_status,
        )
        == []
    )


@pytest.mark.parametrize("ready_deferred_count", [0, 2])
def test_successor_vision_replan_precedes_existing_work(
    ready_deferred_count: int,
) -> None:
    gaps = acceptance_gaps_from_agent_vision(
        vision("vision_closed"),
        goal_status="active",
    )
    todo = {
        "todo_id": "todo_successor123",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": AGENT_ID,
    }
    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary={"open_count": 0},
        agent_todo_summary={
            "open_count": 1,
            "current_agent_claimed_open_count": 1,
            "current_agent_claimed_advancement_count": 1,
            "current_agent_deferred_resume_count": ready_deferred_count,
            "unclaimed_open_count": 0,
            "executable_backlog_items": [todo],
        },
        work_lane_contract={
            "lane": "advancement_task",
            "must_attempt_work": True,
        },
        agent_id=AGENT_ID,
        existing_replan_obligation=None,
        acceptance_gaps=gaps,
    )

    assert obligation is not None
    assert obligation["required"] is True
    assert obligation["triggers"][0]["kind"] == "vision_successor_required"


def test_user_gate_still_precedes_successor_vision_replan() -> None:
    gaps = acceptance_gaps_from_agent_vision(
        vision("vision_closed"),
        goal_status="active",
    )
    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary={"open_count": 1},
        agent_todo_summary={"open_count": 0},
        work_lane_contract={"lane": "advancement_task", "must_attempt_work": True},
        agent_id=AGENT_ID,
        existing_replan_obligation=None,
        acceptance_gaps=gaps,
    )

    assert obligation is None


def test_other_agent_work_does_not_satisfy_scoped_repeat_vision() -> None:
    active_vision = vision("vision_active")
    active_vision["vision_patch"]["advancement_policy"] = "repeat_until_closed"
    gaps = acceptance_gaps_from_agent_vision(active_vision, goal_status="active")
    other_agent_todo = {
        "todo_id": "todo_other_agent",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "fixture-other-agent",
    }

    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary={"open_count": 0},
        agent_todo_summary={
            "open_count": 1,
            "claimed_advancement_open_count": 1,
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_priority_open_items": [],
            "executable_backlog_items": [],
            "claim_scope": {"other_agent_claimed_items": [other_agent_todo]},
        },
        work_lane_contract=None,
        agent_id=AGENT_ID,
        existing_replan_obligation=None,
        acceptance_gaps=gaps,
    )

    assert obligation is not None
    assert obligation["agent_id"] == AGENT_ID
    assert obligation["triggers"][0]["kind"] == "vision_acceptance_gap"
    assert obligation["todo_actions"][0]["action"] == "add"


def test_open_vision_projects_only_active_todo_delta_lineage() -> None:
    active_vision = vision("vision_active")
    active_vision["todo_delta"] = [
        "complete:todo_previous",
        "activate:todo_current",
        "create:todo_successor",
        "supersede:todo_obsolete",
    ]

    gaps = acceptance_gaps_from_agent_vision(
        active_vision,
        goal_status="active",
    )

    assert gaps[0]["vision_todo_ids"] == [
        "todo_current",
        "todo_successor",
    ]


def _outcome_vision(
    *,
    generated_at: str = "2026-07-12T00:01:00Z",
    outcome: str = "continue",
    evidence_refs: list[str] | None = None,
) -> dict[str, object]:
    packet = vision("vision_active")
    packet["generated_at"] = generated_at
    packet["path_delta"] = {
        "schema_version": "goal_path_delta_v0",
        "outcome": outcome,
        "evidence_refs": evidence_refs or [],
    }
    return packet


def _material_checkpoint(
    *,
    generated_at: str = "2026-07-12T00:01:00Z",
    decision: str = "patched",
) -> dict[str, object]:
    triggers: list[dict[str, object]] = [
        {
            "kind": "material_delivery_outcome",
            "delivery_outcome": "outcome_progress",
        }
    ]
    return {
        "schema_version": "vision_checkpoint_v0",
        "agent_id": AGENT_ID,
        "required": True,
        "satisfied": True,
        "decision": decision,
        "triggers": triggers,
        "generated_at": generated_at,
    }


def test_material_unchanged_checkpoint_rejects_stale_planning_evidence() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:00:00Z",
        evidence_refs=["todo:planned-stage"],
    )
    checkpoint = _material_checkpoint(decision="unchanged_with_reason")

    gaps = checkpoint_sample(active_vision, checkpoint)["outcome_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_outcome_checkpoint_required"
    assert gaps[0]["fresh_vision_patch"] is False


def test_typed_unchanged_checkpoint_preserves_same_evidence_linked_revision() -> None:
    generated_at = "2026-07-12T00:00:00Z"
    active_vision = _outcome_vision(
        generated_at=generated_at,
        outcome="replan",
        evidence_refs=["result:bounded-route-decision"],
    )
    checkpoint = {
        **_material_checkpoint(
            generated_at="2026-07-12T00:01:00Z",
            decision="unchanged_with_reason",
        ),
        "continuity_basis": {
            "kind": "existing_vision_unchanged",
            "vision_generated_at": generated_at,
        },
    }

    assert checkpoint_sample(active_vision, checkpoint)["outcome_gaps"] == []


def test_unchanged_checkpoint_cannot_borrow_a_different_vision_revision() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:02:00Z",
        evidence_refs=["result:newer-route-decision"],
    )
    checkpoint = {
        **_material_checkpoint(decision="unchanged_with_reason"),
        "continuity_basis": {
            "kind": "existing_vision_unchanged",
            "vision_generated_at": "2026-07-12T00:00:00Z",
        },
    }

    gaps = checkpoint_sample(active_vision, checkpoint)["outcome_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["unchanged_vision_revision"] is False


def test_same_revision_unchanged_closeout_does_not_rearm_accepted_vision_gap() -> None:
    vision_generated_at = "2026-07-12T00:00:00Z"
    active_vision = _outcome_vision(
        generated_at=vision_generated_at,
        outcome="replan",
        evidence_refs=["result:accepted-route-decision"],
    )
    active_vision["vision_patch"]["advancement_policy"] = "repeat_until_closed"
    checkpoint = {
        **_material_checkpoint(
            generated_at="2026-07-12T00:01:00Z",
            decision="unchanged_with_reason",
        ),
        "continuity_basis": {
            "kind": "existing_vision_unchanged",
            "vision_generated_at": vision_generated_at,
        },
    }
    gaps = acceptance_gaps_from_agent_vision(
        active_vision,
        goal_status="active",
    ) + checkpoint_sample(active_vision, checkpoint)["outcome_gaps"]
    summaries = {
        "user_todo_summary": {"open_count": 0},
        "agent_todo_summary": {
            "open_count": 1,
            "current_agent_claimed_advancement_count": 1,
            "unclaimed_priority_open_items": [],
            "executable_backlog_items": [],
            "claim_scope": {"other_agent_claimed_items": []},
        },
        "work_lane_contract": {
            "lane": "advancement_task",
            "must_attempt_work": True,
        },
        "agent_id": AGENT_ID,
        "existing_replan_obligation": None,
        "acceptance_gaps": gaps,
        "latest_replan_ack": {
            "recorded": True,
            "generated_at": vision_generated_at,
            "semantic_delta": {
                "accepted": True,
                "outcomes": ["fresh_vision_path_outcome"],
            },
        },
    }

    assert derive_goal_frontier_replan_obligation_from_summaries(**summaries) is None

    changed_checkpoint = {
        **checkpoint,
        "generated_at": "2026-07-12T00:02:00Z",
        "satisfied": False,
        "decision": "missing_required",
        "continuity_basis": {},
    }
    changed_gaps = acceptance_gaps_from_agent_vision(
        active_vision,
        goal_status="active",
    ) + checkpoint_sample(active_vision, changed_checkpoint)["outcome_gaps"]

    rearmed = derive_goal_frontier_replan_obligation_from_summaries(
        **{**summaries, "acceptance_gaps": changed_gaps}
    )

    assert rearmed is not None
    assert "vision_outcome_checkpoint_required" in {
        trigger["kind"] for trigger in rearmed["triggers"]
    }


def test_fresh_evidence_linked_continue_checkpoint_preserves_frontier() -> None:
    active_vision = _outcome_vision(evidence_refs=["result:final-outcome-receipt"])
    checkpoint = _material_checkpoint()

    assert checkpoint_sample(active_vision, checkpoint)["outcome_gaps"] == []


def test_fresh_path_without_final_outcome_claim_names_the_missing_component() -> None:
    active_vision = _outcome_vision(evidence_refs=["result:milestone-receipt"])
    active_vision["vision_patch"].pop("acceptance_summary")

    gaps = checkpoint_sample(active_vision, _material_checkpoint())["outcome_gaps"]

    assert len(gaps) == 1
    gap = gaps[0]
    assert gap["kind"] == "vision_outcome_checkpoint_required"
    assert gap["reason_code"] == "final_outcome_claim_missing"
    assert gap["component_checks"] == {
        "checkpoint_satisfied": True,
        "checkpoint_fresh": True,
        "path_outcome_valid": True,
        "evidence_refs_present": True,
        "final_outcome_claim_present": False,
        "no_reported_outcome_gap": True,
    }
    assert "acceptance_summary" in gap["resolution_hint"]
    assert "without a fresh" not in gap["replan_trigger_summary"]


def test_unsatisfied_material_checkpoint_cannot_preserve_frontier() -> None:
    active_vision = _outcome_vision(evidence_refs=["result:final-outcome-receipt"])
    checkpoint = {**_material_checkpoint(), "satisfied": False}

    gaps = checkpoint_sample(active_vision, checkpoint)["outcome_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_outcome_checkpoint_required"


def test_fresh_evidence_linked_replan_checkpoint_preserves_frontier() -> None:
    active_vision = _outcome_vision(
        outcome="replan",
        evidence_refs=["result:outcome-conflict"],
    )
    checkpoint = _material_checkpoint()

    assert checkpoint_sample(active_vision, checkpoint)["outcome_gaps"] == []


@pytest.mark.parametrize(
    ("checkpoint_generated_at", "expects_gap"),
    [
        ("2026-07-12T00:01:00Z", True),
        ("2026-07-12T00:03:00Z", False),
    ],
)
def test_completed_todo_chain_requires_a_later_outcome_checkpoint(
    checkpoint_generated_at: str,
    expects_gap: bool,
) -> None:
    active_vision = _outcome_vision(
        generated_at=checkpoint_generated_at,
        evidence_refs=["result:completed-milestone"],
    )
    checkpoint = _material_checkpoint(generated_at=checkpoint_generated_at)
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_milestone_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": f"2026-07-12T00:02:0{index}Z",
            }
            for index in range(5)
        ]
    }

    gaps = checkpoint_sample(
        active_vision,
        checkpoint,
        agent_todo_summary=summary,
        agent_id=AGENT_ID,
    )["completion_gaps"]

    assert bool(gaps) is expects_gap
    if expects_gap:
        assert gaps[0]["completed_todo_count"] == 5
        assert gaps[0]["completed_todo_threshold"] == 5


def test_completed_todo_chain_without_vision_baseline_still_requires_checkpoint() -> None:
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_no_vision_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": f"2026-07-12T00:02:0{index}Z",
            }
            for index in range(5)
        ]
    }

    gaps = checkpoint_sample(
        None,
        None,
        agent_todo_summary=summary,
        agent_id=AGENT_ID,
    )["completion_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_outcome_checkpoint_required"
    assert gaps[0]["completed_todo_count"] == 5
    assert gaps[0]["completed_todo_threshold"] == 5
    assert "Write a bounded agent vision patch" in gaps[0]["acceptance_summary"]


def test_legacy_replan_checkpoint_does_not_cover_completed_chain() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:03:00Z",
        outcome="replan",
        evidence_refs=["todo:bounded-watch"],
    )
    checkpoint = {
        "schema_version": "vision_checkpoint_v0",
        "agent_id": AGENT_ID,
        "required": True,
        "satisfied": True,
        "decision": "patched",
        "triggers": [{"kind": "autonomous_replan_recorded"}],
        "repair_delta_kinds": ["goal_vision_patch", "watch_lane_continuation"],
        "generated_at": "2026-07-12T00:03:00Z",
        "qualification_agent_vision": active_vision,
    }
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_milestone_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": f"2026-07-12T00:02:0{index}Z",
            }
            for index in range(5)
        ]
    }

    gaps = checkpoint_sample(
        active_vision,
        checkpoint,
        agent_todo_summary=summary,
        agent_id=AGENT_ID,
    )["completion_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_outcome_checkpoint_required"


def test_four_completed_todos_do_not_force_a_chain_checkpoint() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:01:00Z",
        evidence_refs=["result:bounded-progress"],
    )
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_slice_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": f"2026-07-12T00:02:0{index}Z",
            }
            for index in range(4)
        ]
    }

    assert (
        checkpoint_sample(
            active_vision,
            _material_checkpoint(generated_at="2026-07-12T00:01:00Z"),
            agent_todo_summary=summary,
            agent_id=AGENT_ID,
        )["completion_gaps"]
        == []
    )


def test_qualified_checkpoint_resets_the_completed_todo_chain() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:02:00Z",
        evidence_refs=["result:checkpointed-milestone"],
    )
    checkpoint = _material_checkpoint(generated_at="2026-07-12T00:02:00Z")
    completed_at = [
        "2026-07-12T00:01:00Z",
        "2026-07-12T00:03:00Z",
        "2026-07-12T00:04:00Z",
        "2026-07-12T00:05:00Z",
        "2026-07-12T00:06:00Z",
    ]
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_slice_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": timestamp,
            }
            for index, timestamp in enumerate(completed_at)
        ]
    }

    assert (
        checkpoint_sample(
            active_vision,
            checkpoint,
            agent_todo_summary=summary,
            agent_id=AGENT_ID,
        )["completion_gaps"]
        == []
    )


def test_completed_chain_replan_precedes_runnable_advancement() -> None:
    active_vision = _outcome_vision(
        generated_at="2026-07-12T00:01:00Z",
        evidence_refs=["result:bounded-progress"],
    )
    completed_items = [
        {
            "todo_id": f"todo_completed_slice_{index}",
            "claimed_by": AGENT_ID,
            "completed_at": f"2026-07-12T00:02:0{index}Z",
        }
        for index in range(5)
    ]
    gaps = checkpoint_sample(
        active_vision,
        _material_checkpoint(generated_at="2026-07-12T00:01:00Z"),
        agent_todo_summary={
            "recent_completed_advancement_items": completed_items,
        },
        agent_id=AGENT_ID,
    )["completion_gaps"]
    runnable = {
        "todo_id": "todo_next_slice",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": AGENT_ID,
    }

    obligation = derive_goal_frontier_replan_obligation_from_summaries(
        user_todo_summary={"open_count": 0},
        agent_todo_summary={
            "open_count": 1,
            "current_agent_claimed_open_count": 1,
            "current_agent_claimed_advancement_count": 1,
            "unclaimed_open_count": 0,
            "executable_backlog_items": [runnable],
        },
        work_lane_contract={"lane": "advancement_task", "must_attempt_work": True},
        agent_id=AGENT_ID,
        existing_replan_obligation=None,
        acceptance_gaps=gaps,
    )

    assert obligation is not None
    trigger = obligation["triggers"][0]
    assert trigger["kind"] == "vision_outcome_checkpoint_required"
    assert trigger["completed_todo_count"] == 5
    assert trigger["completed_todo_threshold"] == 5


def test_plain_refresh_after_completed_todo_does_not_clear_checkpoint_gap() -> None:
    active_vision = _outcome_vision(generated_at="2026-07-12T00:00:00Z")
    checkpoint = {
        **_material_checkpoint(generated_at="2026-07-12T00:03:00Z"),
        "triggers": [{"kind": "heartbeat_refresh"}],
    }
    summary = {
        "recent_completed_advancement_items": [
            {
                "todo_id": f"todo_completed_milestone_{index}",
                "claimed_by": AGENT_ID,
                "completed_at": f"2026-07-12T00:02:0{index}Z",
            }
            for index in range(5)
        ]
    }

    gaps = checkpoint_sample(
        active_vision,
        checkpoint,
        agent_todo_summary=summary,
        agent_id=AGENT_ID,
    )["completion_gaps"]

    assert len(gaps) == 1
    assert gaps[0]["kind"] == "vision_outcome_checkpoint_required"


def test_plain_refresh_does_not_supersede_older_material_checkpoint() -> None:
    status = {
        "run_history": {
            "goals": [
                {
                    "id": "goal-outcome",
                    "latest_runs": [
                        {
                            "agent_id": AGENT_ID,
                            "generated_at": "2026-07-12T00:03:00Z",
                            "vision_checkpoint": {
                                "agent_id": AGENT_ID,
                                "satisfied": True,
                                "decision": "not_required",
                                "triggers": [{"kind": "heartbeat_refresh"}],
                            },
                        },
                        {
                            "agent_id": AGENT_ID,
                            "generated_at": "2026-07-12T00:02:00Z",
                            "vision_checkpoint": _material_checkpoint(
                                generated_at="2026-07-12T00:02:00Z",
                                decision="unchanged_with_reason",
                            ),
                        },
                    ],
                }
            ]
        }
    }

    checkpoint = project_outcome_continuity(
        agent_vision=None, status_payload=status,
        goal_id="goal-outcome",
        agent_id=AGENT_ID,
    )["checkpoint"]

    assert checkpoint is not None
    assert checkpoint["generated_at"] == "2026-07-12T00:02:00Z"


def test_later_vision_patch_does_not_invalidate_qualified_checkpoint() -> None:
    qualified_vision = _outcome_vision(
        generated_at="2026-07-12T00:02:00Z",
        evidence_refs=["result:qualified-milestone"],
    )
    status = {
        "run_history": {
            "goals": [
                {
                    "id": "goal-outcome",
                    "latest_runs": [
                        {
                            "agent_id": AGENT_ID,
                            "generated_at": "2026-07-12T00:03:00Z",
                            "agent_vision": _outcome_vision(
                                generated_at="2026-07-12T00:03:00Z",
                                outcome="replan",
                                evidence_refs=["result:new-planning-evidence"],
                            ),
                        },
                        {
                            "agent_id": AGENT_ID,
                            "generated_at": "2026-07-12T00:02:00Z",
                            "agent_vision": qualified_vision,
                            "vision_checkpoint": _material_checkpoint(
                                generated_at="2026-07-12T00:02:00Z",
                            ),
                        },
                    ],
                }
            ]
        }
    }
    checkpoint = project_outcome_continuity(
        agent_vision=None, status_payload=status,
        goal_id="goal-outcome",
        agent_id=AGENT_ID,
    )["checkpoint"]

    assert checkpoint is not None
    assert (
        checkpoint_sample(
            _outcome_vision(generated_at="2026-07-12T00:03:00Z"),
            checkpoint,
        )["outcome_gaps"]
        == []
    )


def test_recent_completed_advancement_projection_is_agent_scoped() -> None:
    source = compact_todo_group(
        [
            *[
                {
                    "todo_id": f"todo_current_completed_{minute}",
                    "role": "agent",
                    "status": "done",
                    "done": True,
                    "text": "Complete a current-agent milestone.",
                    "task_class": "advancement_task",
                    "claimed_by": AGENT_ID,
                    "completed_at": f"2026-07-12T00:0{minute}:00Z",
                }
                for minute in range(1, 8)
            ],
            {
                "todo_id": "todo_other_completed",
                "role": "agent",
                "status": "done",
                "done": True,
                "text": "Complete another agent milestone.",
                "task_class": "advancement_task",
                "claimed_by": "other-agent",
                "completed_at": "2026-07-12T00:08:00Z",
            },
        ],
        source_section="Agent Todo",
        role="agent",
        include_empty_source=True,
        item_limit=None,
    )

    summary = summarize_user_todos_for_quota(
        source,
        agent_identity={"agent_id": AGENT_ID},
    )

    assert summary is not None
    assert len(summary["recent_completed_advancement_items"]) == 7
    payload = compact_quota_todo_summary_for_payload(summary)
    assert [
        item["todo_id"]
        for item in payload["recent_completed_advancement_items"]
    ] == [
        "todo_current_completed_7",
        "todo_current_completed_6",
        "todo_current_completed_5",
        "todo_current_completed_4",
        "todo_current_completed_3",
    ]
    gaps = checkpoint_sample(
        _outcome_vision(
            generated_at="2026-07-12T00:02:00Z",
            evidence_refs=["result:checkpointed-milestone"],
        ),
        _material_checkpoint(generated_at="2026-07-12T00:02:00Z"),
        agent_todo_summary=summary,
        agent_id=AGENT_ID,
    )["completion_gaps"]
    assert gaps[0]["completed_todo_count"] == 5
    assert gaps[0]["completed_todo_threshold"] == 5


def test_latest_agent_vision_from_runs_handles_large_index_and_snapshot_cap(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected
    from loopx.control_plane.goals.goal_vision_read_model import latest_agent_vision_from_runs
    from loopx.history import load_index_snapshot

    goal_id = "large-vision-goal"
    padding = "汉" * 650
    filler_count = 4496

    def _row(idx: int, *, agent_id: str = AGENT_ID, agent_vision: dict[str, object] | None = None) -> dict[str, object]:
        payload: dict[str, object] = {
            "generated_at": f"2026-07-12T{idx // 3600:02d}:{(idx // 60) % 60:02d}:{idx % 60:02d}Z",
            "goal_id": goal_id,
            "agent_id": agent_id,
            "classification": "state_refreshed",
            "summary": padding,
            "json_path": f"runs/{goal_id}/run_{idx:04d}.json",
            "markdown_path": f"runs/{goal_id}/run_{idx:04d}.md",
        }
        if agent_vision is not None:
            payload["agent_vision"] = agent_vision
        return payload

    def _active_vision(agent_id: str, label: str, generated_at: str) -> dict[str, object]:
        return {
            "schema_version": "goal_vision_replan_contract_v0",
            "agent_id": agent_id,
            "state": "vision_replanned",
            "vision_patch": {
                "vision_summary": label,
                "acceptance_summary": f"Verify {label}.",
            },
            "generated_at": generated_at,
        }

    # Case 1: valid vision at newest (head) with other-agent noise.
    head_index = tmp_path / "head_index.jsonl"
    head_rows = [
        *(_row(idx) for idx in range(filler_count)),
        _row(filler_count, agent_id="other-agent", agent_vision=_active_vision("other-agent", "other-lane", "2026-07-12T01:20:00Z")),
        _row(filler_count + 1, agent_id=AGENT_ID, agent_vision=_active_vision(AGENT_ID, "head-vision", "2026-07-12T01:21:00Z")),
    ]
    head_index.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in head_rows) + "\n", encoding="utf-8")
    head_runs = list(reversed(load_index_snapshot(head_index, include_artifact_status=False).records))
    assert len(head_index.read_bytes()) > effect_runtime.MAX_REQUEST_BYTES
    found_head = latest_agent_vision_from_runs(head_runs, goal_id=goal_id, agent_id=AGENT_ID)
    assert found_head is not None
    assert found_head["vision_patch"]["vision_summary"] == "head-vision"

    # Case 2: valid vision at oldest (tail) with other-agent noise at head.
    tail_index = tmp_path / "tail_index.jsonl"
    tail_rows = [
        _row(0, agent_id=AGENT_ID, agent_vision=_active_vision(AGENT_ID, "tail-vision", "2026-07-12T00:00:00Z")),
        *(_row(idx) for idx in range(1, filler_count + 1)),
        _row(filler_count + 1, agent_id="other-agent", agent_vision=_active_vision("other-agent", "other-head", "2026-07-12T01:21:00Z")),
    ]
    tail_index.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in tail_rows) + "\n", encoding="utf-8")
    tail_runs = list(reversed(load_index_snapshot(tail_index, include_artifact_status=False).records))
    found_tail = latest_agent_vision_from_runs(tail_runs, goal_id=goal_id, agent_id=AGENT_ID)
    assert found_tail is not None
    assert found_tail["vision_patch"]["vision_summary"] == "tail-vision"

    # Case 3: exceeding the bounded local snapshot cap still fails closed.
    monkeypatch.setattr(effect_runtime, "MAX_LOCAL_SNAPSHOT_BYTES", effect_runtime.MAX_REQUEST_BYTES + 1024)
    with pytest.raises(EffectRuntimeRejected) as exc_info:
        latest_agent_vision_from_runs(head_runs, goal_id=goal_id, agent_id=AGENT_ID)
    assert exc_info.value.diagnostic_code == "request_too_large"


@pytest.mark.parametrize("nested_agent_id", [[], {}, None, "other"])
def test_latest_agent_vision_empty_nested_agent_id_falls_back_to_outer_run_agent(
    tmp_path,
    nested_agent_id: object,
) -> None:
    import json
    from loopx.control_plane.goals.goal_vision_read_model import latest_agent_vision_from_runs
    from loopx.history import load_index_snapshot

    goal_id = "dual-agent-goal"
    index_path = tmp_path / "dual_agent_index.jsonl"
    rows = [
        {
            "generated_at": "2026-12-23T11:00:00Z",
            "goal_id": goal_id,
            "agent_id": "worker",
            "classification": "state_refreshed",
            "agent_vision": {
                "schema_version": "goal_vision_replan_contract_v0",
                "agent_id": "worker",
                "state": "vision_replanned",
                "vision_patch": {
                    "vision_summary": "worker-goal",
                    "acceptance_summary": "worker-acceptance",
                },
            },
        },
        {
            "generated_at": "2026-12-23T12:00:00Z",
            "goal_id": goal_id,
            "agent_id": "other",
            "classification": "state_refreshed",
            "agent_vision": {
                "schema_version": "goal_vision_replan_contract_v0",
                "agent_id": nested_agent_id,
                "state": "vision_replanned",
                "vision_patch": {
                    "vision_summary": "other-goal",
                    "acceptance_summary": "other-acceptance",
                },
            },
        },
    ]
    index_path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    runs = list(reversed(load_index_snapshot(index_path, include_artifact_status=False).records))

    selected = latest_agent_vision_from_runs(runs, goal_id=goal_id, agent_id="worker")
    assert selected is not None
    assert selected["agent_id"] == "worker"
    assert selected["vision_patch"]["vision_summary"] == "worker-goal"
    assert selected["vision_patch"]["acceptance_summary"] == "worker-acceptance"


def test_bom_prefixed_closed_state_retains_acceptance_gap_parity() -> None:
    bom_gaps = acceptance_gaps_from_agent_vision(
        vision("\ufeffno_followup"),
        goal_status="active",
    )
    assert len(bom_gaps) == 1
    assert bom_gaps[0]["kind"] == "vision_acceptance_gap"

    assert (
        acceptance_gaps_from_agent_vision(
            vision("\u0085no_followup"),
            goal_status="active",
        )
        == []
    )
    assert (
        acceptance_gaps_from_agent_vision(
            vision("no_followup"),
            goal_status="active",
        )
        == []
    )
    successor_gaps = acceptance_gaps_from_agent_vision(
        vision("vision_closed"),
        goal_status="active",
    )
    assert len(successor_gaps) == 1
    assert successor_gaps[0]["kind"] == "vision_successor_required"

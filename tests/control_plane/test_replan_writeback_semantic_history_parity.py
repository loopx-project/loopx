from __future__ import annotations

from pathlib import Path
from typing import Any

from loopx.control_plane.goals.goal_frontier import (
    build_goal_frontier_projection_context_from_status,
)
from loopx.control_plane.goals.goal_frontier.semantic_history import (
    latest_autonomous_replan_ack_from_status_payload,
)
from loopx.control_plane.runtime.run_context_retention import (
    goal_semantic_history_from_runs,
)
from loopx.control_plane.status.autonomous_replan_projection import (
    AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
    autonomous_replan_obligation_from_runs,
)
from loopx.control_plane.work_items.autonomous_replan_ack import (
    AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
)
from loopx.control_plane.work_items.semantic_replan_writeback import (
    qualify_replan_writeback,
)
from loopx.control_plane.work_items.work_lane_context import (
    build_work_lane_context_contract,
)


def _vision_packet() -> dict[str, Any]:
    return {
        "schema_version": "goal_vision_replan_contract_v0",
        "goal_id": "goal-parity",
        "agent_id": "agent-supervisor",
        "state": "vision_patch_proposed",
        "vision_patch": {
            "vision_summary": "Drive parity goal to completion.",
            "role_scope": "Supervisor coordinates delivery.",
            "acceptance_summary": "Initial acceptance pending verification.",
            "advancement_policy": "as_needed",
            "replan_trigger_summary": "Replan on milestone completion.",
            "dreaming_policy": "Root-cause bottlenecks.",
            "last_patch_summary": "Initial vision.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "replan",
            "prior_assumption": "Baseline route.",
            "observed_reality": "Baseline verified.",
            "retained": ["Baseline guard"],
            "evidence_refs": ["evidence:initial"],
        },
    }


def _build_runs_with_legacy_ack_beyond_window() -> list[dict[str, Any]]:
    goal_id = "goal-parity"
    agent_id = "agent-supervisor"
    newest_missing_checkpoint = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "generated_at": "2026-12-16T14:16:33+00:00",
        "classification": "validated_progress",
        "delivery_outcome": "outcome_progress",
        "delivery_batch_scale": "implementation",
        "vision_checkpoint": {
            "schema_version": "vision_checkpoint_v0",
            "agent_id": agent_id,
            "required": True,
            "satisfied": False,
            "decision": "missing_required",
            "triggers": [{"kind": "material_delivery_outcome", "delivery_outcome": "outcome_progress"}],
            "delivery_boundary": "semantic_closeout",
            "acceptance_gaps": [
                {
                    "kind": "vision_outcome_checkpoint_required",
                    "source": "latest_vision_checkpoint",
                    "agent_id": agent_id,
                    "reason_code": "final_outcome_checkpoint_incomplete",
                    "acceptance_summary": "Initial acceptance pending verification.",
                    "advancement_policy": "as_needed",
                    "checkpoint_decision": "missing_required",
                    "generated_at": "2026-12-16T14:16:33+00:00",
                }
            ],
        },
    }
    intervening = [
        {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "generated_at": f"2026-12-15T15:{index:02d}:00+00:00",
            "classification": f"material_step_{index}",
            "delivery_outcome": "outcome_progress",
            "agent_vision": _vision_packet(),
        }
        for index in range(AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW + 2, 0, -1)
    ]
    intervening[0]["agent_vision"] = {
        **_vision_packet(),
        "stride_decision": {
            "schema_version": "stride_decision_v3",
            "strategy_version": "evidence_conditioned_v1",
            "reference_context_id": "replan-context-prior",
            "reference_obligation_id": "replan-7d2f0def291089a4",
            "basis": "supported_progress",
            "action": "verify",
            "axes": {
                "work_slice": "Continue slice.",
                "route_distance": "Direct path.",
                "validation_scope": "Unit tests.",
            },
            "next_probe": {
                "scope": "Check parity.",
                "minimum_evidence": "Green test.",
            },
            "previous_review": {
                "reference_decision_ref": "replan-decision-prior",
                "adoption": "unknown",
                "information_gain": "unknown",
                "goal_gain": "unknown",
                "evidence_refs": [],
                "lesson": "Baseline.",
            },
        },
    }
    legacy_ack_run = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "generated_at": "2026-12-15T06:45:10+00:00",
        "classification": "bounded_replan_progress",
        "agent_vision": _vision_packet(),
        "autonomous_replan_ack": {
            "schema_version": "autonomous_replan_ack_v0",
            "recorded": True,
            "source": "refresh_state",
            "semantic_delta": {
                "schema_version": "replan_semantic_delta_v0",
                "accepted": True,
                "outcomes": ["fresh_vision_path_outcome"],
                "satisfying_outcomes": ["fresh_vision_path_outcome"],
                "required_any_of": ["fresh_vision_path_outcome"],
                "trigger_kinds": [
                    "vision_acceptance_gap",
                    "vision_checkpoint_missing",
                    "vision_outcome_checkpoint_required",
                ],
                "trigger_checkpoints": [],
                "obligation_id": "replan-7d2f0def291089a4",
            },
        },
    }
    return [newest_missing_checkpoint, *intervening, legacy_ack_run]


def test_refresh_replan_writeback_matches_quota_obligation_id_after_material_window(
    tmp_path: Path,
) -> None:
    runs = _build_runs_with_legacy_ack_beyond_window()
    goal_id = "goal-parity"
    agent_id = "agent-supervisor"
    cadence = {
        "threshold": 12,
        "settlement_source": {
            "runtime_root": str(tmp_path.resolve()),
            "goal_id": goal_id,
        },
    }
    registry_goal = {
        "id": goal_id,
        "status": "active",
        "coordination": {"registered_agents": [agent_id]},
    }
    todo_fields = {
        "user_todos": {"open_count": 0, "items": []},
        "agent_todos": {
            "open_count": 1,
            "items": [
                {
                    "todo_id": "todo_parity_1",
                    "role": "agent",
                    "status": "open",
                    "priority": "P1",
                    "task_class": "advancement_task",
                    "claimed_by": agent_id,
                    "text": "[P1] Keep parity.",
                }
            ],
        },
    }
    quota_status_payload = {
        "run_history": {
            "goals": [
                {
                    **registry_goal,
                    "latest_runs": runs,
                    "semantic_history": goal_semantic_history_from_runs(runs),
                }
            ]
        }
    }
    run_obligation = autonomous_replan_obligation_from_runs(
        runs,
        agent_todos=todo_fields["agent_todos"],
        agent_id=agent_id,
        effective_turn_cadence=cadence,
    )
    quota_ack = latest_autonomous_replan_ack_from_status_payload(
        quota_status_payload,
        goal_id=goal_id,
        agent_id=agent_id,
        neutral_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
    )
    quota_ctx = build_goal_frontier_projection_context_from_status(
        goal_id=goal_id,
        agent_id=agent_id,
        status_payload=quota_status_payload,
        item={
            **({"autonomous_replan_obligation": run_obligation} if run_obligation else {}),
            **({"autonomous_replan_ack": quota_ack} if quota_ack else {}),
        },
        project_asset={},
        user_todo_summary=todo_fields["user_todos"],
        agent_todo_summary=todo_fields["agent_todos"],
        agent_todo_source_items=list(todo_fields["agent_todos"]["items"]),
        fallback_todo_source_items=list(todo_fields["agent_todos"]["items"]),
        work_lane_contract=build_work_lane_context_contract(
            {"progress_scope": "primary_goal"},
            agent_todo_summary=todo_fields["agent_todos"],
        ),
        neutral_replan_ack_classifications=AUTONOMOUS_RUN_HISTORY_NEUTRAL_CLASSIFICATIONS,
        registered_agent_ids=[agent_id],
        goal_status="active",
    )
    quota_obligation = quota_ctx["replan_obligation"]
    assert quota_obligation is not None
    assert quota_obligation.get("rearmed_after_obligation_id") == "replan-7d2f0def291089a4"
    expected_id = quota_obligation["obligation_id"]

    writeback_obligation, _delta = qualify_replan_writeback(
        newest_first_runs=runs,
        state_text="",
        todo_fields=todo_fields,
        agent_id=agent_id,
        goal_id=goal_id,
        registry_goal=registry_goal,
        effective_turn_cadence=cadence,
        guard_scoped=True,
        guard_semantic_replan_obligation_id=expected_id,
        settlement_todo_id="todo_parity_1",
    )
    assert writeback_obligation is not None
    assert writeback_obligation["obligation_id"] == expected_id
    assert writeback_obligation.get("rearmed_after_obligation_id") == "replan-7d2f0def291089a4"

from __future__ import annotations

from typing import Any
from dataclasses import asdict
import json
from pathlib import Path

import pytest

from loopx.control_plane.effect_runtime import EffectRuntimeRejected
from loopx.control_plane.goals.goal_frontier import (
    GOAL_TERMINAL_SOURCE_COMPLETENESS_SCHEMA_VERSION,
    GOAL_TERMINAL_STATE_SCHEMA_VERSION,
)
from loopx.control_plane.quota.decision_summary import (
    QuotaRunDecision,
    resolve_quota_run_decision,
)
from loopx.control_plane.quota.task_orchestration import apply_task_route_hint_override


def _resolve(**overrides: Any) -> QuotaRunDecision:
    values: dict[str, Any] = {
        "normal_delivery_allowed": True,
        "recovery_delivery_allowed": False,
        "self_repair_allowed": False,
        "stall_self_repair": None,
        "state": "eligible",
        "quota": {"state": "eligible"},
        "reason": "eligible",
        "capability_gate": None,
        "capability_monitor_fallback": None,
        "workspace_guard": None,
        "automation_prompt_upgrade": None,
        "automation_prompt_upgrade_required": False,
        "replan_obligation": None,
        "goal_health_ok": True,
        "inbox_reply_due": False,
        "inbox_material_review_due": False,
        "agent_frontier_id": "agent-a",
        "registered_agent_ids": ["agent-a"],
        "goal_frontier_projection": None,
        "task_orchestration_contract": None,
    }
    values.update(overrides)
    return resolve_quota_run_decision(**values)


def test_base_eligible_decision_runs_normally() -> None:
    decision = _resolve()

    assert decision.should_run is True
    assert decision.normal_delivery_allowed is True
    assert decision.effective_action == "normal_run"


def test_workspace_guard_overrides_capability_repair() -> None:
    decision = _resolve(
        capability_gate={"action": "repair_bridge", "reason": "repair capability"},
        workspace_guard={"reason": "use independent worktree"},
    )

    assert decision.should_run is True
    assert decision.capability_repair_allowed is False
    assert decision.workspace_repair_allowed is True
    assert decision.effective_action == "agent_workspace_repair"
    assert decision.reason == "use independent worktree"


def test_automation_upgrade_precedes_inbox_reply() -> None:
    decision = _resolve(
        automation_prompt_upgrade={"reason": "refresh prompt identity"},
        automation_prompt_upgrade_required=True,
        inbox_reply_due=True,
    )

    assert decision.should_run is False
    assert decision.normal_delivery_allowed is False
    assert decision.effective_action == "automation_prompt_upgrade_required"
    assert decision.reason == "refresh prompt identity"


def test_inbox_reply_prevents_replan_and_precedes_normal_delivery() -> None:
    decision = _resolve(
        replan_obligation={"required": True, "agent_id": "agent-a"},
        inbox_reply_due=True,
    )

    assert decision.replan_decision_allowed is False
    assert decision.should_run is True
    assert decision.normal_delivery_allowed is True
    assert decision.effective_action == "lark_inbox_reply_due"


@pytest.mark.parametrize("invalid", [0, None, "false"])
def test_legacy_material_flag_still_requires_a_boolean(invalid: object) -> None:
    with pytest.raises(EffectRuntimeRejected, match="inbox_material_review_due must be a boolean"):
        _resolve(inbox_material_review_due=invalid)


def test_material_review_does_not_preempt_replan() -> None:
    decision = _resolve(
        replan_obligation={"required": True, "agent_id": "agent-a"},
        inbox_material_review_due=True,
    )

    assert decision.should_run is True
    assert decision.normal_delivery_allowed is False
    assert decision.effective_action == "autonomous_replan_required"
    assert decision.replan_decision_allowed is True


def test_replan_precedes_normal_delivery() -> None:
    decision = _resolve(
        replan_obligation={"required": True, "agent_id": "agent-a"},
    )

    assert decision.replan_decision_allowed is True
    assert decision.should_run is True
    assert decision.normal_delivery_allowed is False
    assert decision.effective_action == "autonomous_replan_required"


def _terminal_projection() -> dict[str, Any]:
    return {
        "terminal_state": {
            "schema_version": GOAL_TERMINAL_STATE_SCHEMA_VERSION,
            "kind": "no_followup",
            "derived": True,
            "source": "validated_goal_closure",
        },
        "source_completeness": {
            "schema_version": GOAL_TERMINAL_SOURCE_COMPLETENESS_SCHEMA_VERSION,
            "user_todos": "valid",
            "agent_todos": "valid",
        },
        "normalized_progress": {
            "user_open_count": 0,
            "agent_open_count": 0,
            "agent_advancement_open_count": 0,
            "agent_monitor_open_count": 0,
            "agent_monitor_due_count": 0,
        },
        "remaining_advancement_frontier": {
            "current_agent_claimed_advancement_count": 0,
            "unclaimed_advancement_count": 0,
            "other_agent_claimed_advancement_count": 0,
        },
        "monitor_only_lanes": {
            "present": False,
            "quiet_until_material_transition": False,
        },
        "deferred_successors": {
            "ready_count": 0,
            "blocked_count": 0,
            "current_agent_ready_count": 0,
        },
        "acceptance_gaps": [],
        "autonomy_blockers": [],
        "replan_required": False,
    }


def test_terminal_closure_precedes_automation_upgrade() -> None:
    decision = _resolve(
        automation_prompt_upgrade={"reason": "refresh prompt identity"},
        automation_prompt_upgrade_required=True,
        goal_frontier_projection=_terminal_projection(),
    )

    assert decision.should_run is False
    assert decision.state == "terminal_no_followup"
    assert decision.effective_action == "terminal_no_followup"
    assert decision.quota["state"] == "terminal_no_followup"


def test_task_orchestration_refines_normal_run_action() -> None:
    decision = _resolve(
        task_orchestration_contract={
            "coordinator_obligation": "coordinate eligible peers"
        }
    )

    assert decision.should_run is True
    assert decision.normal_delivery_allowed is True
    assert decision.effective_action == "coordinate_task_bundle"
    assert decision.goal_route_hint_override == {
        "omit_current_agent_next_action": True,
        "kind": "task_orchestration",
        "route_decision": "coordinate_task_bundle",
        "reason": "task-scoped coordinator must activate/resume eligible peer lanes",
        "peer_lane_count": 0,
    }
    decision = _resolve(task_orchestration_contract={"execution_state": "ready", "mode": "adaptive",
        "eligible_child_lanes": [{}, {}]})
    assert decision.goal_route_hint_override["peer_lane_count"] == 2


def test_goal_route_hint_applies_only_the_typed_owner_patch() -> None:
    hint = {"kind": "agent_lane_synthesis", "current_agent_next_action": {"todo_id": "todo-a"},
        "has_durable_next_action": True}
    patched = apply_task_route_hint_override(hint, {
        "omit_current_agent_next_action": True,
        "kind": "task_orchestration",
        "route_decision": "coordinate_task_bundle",
        "reason": "task-scoped coordinator may spawn admitted child lanes",
        "peer_lane_count": 2,
    })
    assert patched == {
        "kind": "task_orchestration",
        "route_decision": "coordinate_task_bundle",
        "reason": "task-scoped coordinator may spawn admitted child lanes",
        "peer_lane_count": 2,
        "has_durable_next_action": True,
    }
    assert hint["current_agent_next_action"] == {"todo_id": "todo-a"}


@pytest.mark.parametrize(
    "reply,material,action,reason",
    [
        (
            True,
            False,
            "lark_inbox_reply_due",
            "a direct Lark question, bot mention, or verified reply to the bot is pending reply",
        ),
        (
            True,
            True,
            "lark_inbox_reply_due",
            "a direct Lark question, bot mention, or verified reply to the bot is pending reply",
        ),
    ],
)
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("upgrade", [False, True])
def test_inbox_admission_preserves_guard_and_source_priority(
    reply: bool,
    material: bool,
    action: str,
    reason: str,
    terminal: bool,
    upgrade: bool,
) -> None:
    decision = _resolve(
        normal_delivery_allowed=False,
        recovery_delivery_allowed=True,
        self_repair_allowed=True,
        capability_gate={"action": "repair_bridge"},
        workspace_guard={"reason": "workspace repair"},
        inbox_reply_due=reply,
        inbox_material_review_due=material,
        goal_frontier_projection=_terminal_projection() if terminal else None,
        automation_prompt_upgrade_required=upgrade,
        automation_prompt_upgrade={"reason": "refresh prompt identity"},
        replan_obligation={"required": True, "agent_id": "agent-a"},
        task_orchestration_contract={"execution_state": "ready", "mode": "adaptive"},
    )

    # A nonterminal prompt upgrade wins; terminal inbox work retains the
    # existing exception. Neither inbox source becomes coordinator work.
    blocked = upgrade and not terminal
    assert decision.should_run is (not blocked)
    assert decision.normal_delivery_allowed is (not blocked)
    assert decision.effective_action == (
        "automation_prompt_upgrade_required" if blocked else action
    )
    assert decision.reason == ("refresh prompt identity" if blocked else reason)
    assert decision.recovery_delivery_allowed is False
    assert decision.self_repair_allowed is False
    assert decision.capability_repair_allowed is False
    assert decision.workspace_repair_allowed is False
    assert decision.replan_decision_allowed is False
    assert decision.state == "eligible"
    assert decision.quota == {"state": "eligible"}


_RULE_CASES = json.loads((Path(__file__).parents[1] / "control_plane_ts" /
    "fixtures/quota_run_decision.json").read_text())


@pytest.mark.parametrize("case", _RULE_CASES["cases"], ids=lambda case: case["name"])
def test_ordered_guard_contract(case: dict[str, Any]) -> None:
    facts = {**_RULE_CASES["base_facts"], **case["facts"]}
    quota = {"state": facts["state"], "focus_wait": facts["quota_focus_wait"]}
    decision = _resolve(
        **{key: facts[key] for key in (
            "normal_delivery_allowed", "recovery_delivery_allowed", "self_repair_allowed",
            "state", "reason", "capability_gate", "workspace_guard",
            "automation_prompt_upgrade", "automation_prompt_upgrade_required",
            "goal_health_ok", "inbox_reply_due", "inbox_material_review_due",
            "task_orchestration_contract",
        )},
        quota=quota,
        stall_self_repair={"effective_action": facts["repair_effective_action"]},
        capability_monitor_fallback={"selected": True} if facts["capability_monitor_fallback"] else None,
        replan_obligation={"required": True,
            "agent_id": "agent-a" if facts["replan_applies"] else "other-agent"}
            if facts["replan_required"] else None,
        goal_frontier_projection=_terminal_projection() if facts["terminal_no_followup"] else None,
    )
    expected = {**_RULE_CASES["base_result"], **case["expected"]}
    expected["quota"] = {**quota, **expected.pop("quota_patch")}
    assert asdict(decision) == expected


@pytest.mark.parametrize("terminal", [False, True])
def test_quota_source_numbers_survive_guard_projection(terminal: bool) -> None:
    quota = {"compute": 1.0, "spent_slots": 9007199254740993,
             "nested": {"amount": 2.0}, "state": "eligible"}
    before = json.dumps(quota, sort_keys=True)
    decision = _resolve(quota=quota,
        goal_frontier_projection=_terminal_projection() if terminal else None)
    assert json.dumps(quota, sort_keys=True) == before
    assert type(decision.quota["compute"]) is float
    assert decision.quota["spent_slots"] == 9007199254740993
    assert decision.quota["nested"] == {"amount": 2.0}
    assert decision.quota["state"] == ("terminal_no_followup" if terminal else "eligible")


@pytest.mark.parametrize("value,expected", [
    (0, "agent workspace guard blocks delivery"),
    ([1], "[1]"), ({"source": True}, "{'source': True}"), (" ", " "),
])
def test_legacy_guard_reason_codec_preserves_caller_text(value: Any, expected: str) -> None:
    decision = _resolve(workspace_guard={"reason": value})
    assert decision.reason == expected
    assert decision.workspace_repair_allowed is True


@pytest.mark.parametrize("changes", [
    {"normal_delivery_allowed": False}, {"workspace_guard": {"reason": "wrong checkout"}},
    {"capability_gate": {"action": "blocked"}}, {"state": "operator_gate"},
    {"state": "waiting"}, {"quota": {"allowed_slots": 1, "spent_slots": 1}},
    {"automation_prompt_upgrade_required": True}, {"goal_frontier_projection": _terminal_projection()},
])
def test_periodic_replan_selection_cannot_open_closed_delivery(changes: dict[str, Any]) -> None:
    work = {"requested": "chosen", "bound": None, "phase": None, "receipt_action": None,
            "monitor_only": False, "lane": "advancement_task",
            "candidate": {"todo_id": "chosen", "status": "open", "task_class": "advancement_task"}}
    replan = {"agent_id": "agent-a", "required": True, "obligation_id": "replan-fixture",
              "triggers": [{"kind": "periodic_review_due"}]}
    assert _resolve(replan_obligation=replan, periodic_replan_work=work).normal_delivery_allowed
    assert not _resolve(replan_obligation=replan, periodic_replan_work=work, **changes).normal_delivery_allowed


def test_periodic_replan_never_upgrades_planning_receipts_or_mixed_triggers() -> None:
    work = {"requested": None, "bound": "chosen", "phase": "open", "receipt_action": "normal_run",
            "receipt_delivery": True, "receipt_replan_obligation_id": "replan-fixture",
            "monitor_only": False, "lane": "advancement_task",
            "candidate": {"todo_id": "chosen", "status": "open", "task_class": "advancement_task"}}
    replan = {"agent_id": "agent-a", "required": True, "obligation_id": "replan-fixture",
              "selection_binding": "heartbeat_receipt", "triggers": [{"kind": "periodic_review_due"}]}
    assert _resolve(replan_obligation=replan, periodic_replan_work=work).normal_delivery_allowed
    for patch in ({"receipt_delivery": False}, {"bound": "other"}, {"phase": "settlement_pending"},
                  {"receipt_action": "autonomous_replan_required"}, {"receipt_replan_obligation_id": "replan-other"},
                  {"monitor_only": True}, {"candidate": None}):
        assert not _resolve(replan_obligation=replan, periodic_replan_work={**work, **patch}).normal_delivery_allowed
    for omitted in ({"trigger_count": 2}, {"omitted_trigger_kind_counts": {"workspace_guard_stall": 1}}):
        assert not _resolve(replan_obligation={**replan, **omitted}, periodic_replan_work=work).normal_delivery_allowed
    mixed = {**replan, "triggers": [{"kind": "periodic_review_due"}, {"kind": "workspace_guard_stall"}]}
    assert not _resolve(replan_obligation=mixed, periodic_replan_work=work).normal_delivery_allowed

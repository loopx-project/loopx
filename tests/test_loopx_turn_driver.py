from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import loopx.cli_commands.turn_run_once as turn_run_once_command
from loopx.cli_commands.turn_rendering import render_loopx_turn_execution_markdown
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)
from loopx.cli import main as cli_main
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from loopx.control_plane.turn_driver import (
    LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
    LoopXTurnRoute,
    build_loopx_turn_host_request,
    build_loopx_turn_plan,
    codex_cli_session_binding,
    loopx_turn_execution_committed,
    reward_memory_reflection_digest,
    run_loopx_turn_once,
)
from loopx.control_plane.turn_driver.codex_sessions import (
    _session_path,
    _store_codex_cli_session,
    load_codex_cli_session,
)
from loopx.control_plane.turn_driver.subagent_execution_topology import (
    CHILD_FALLBACK_ACTIONS,
)
from loopx.control_plane.turn_driver.executor import BuiltInHostError
from loopx.control_plane.quota.live_decision import bind_scheduler_followup_cli_routes


def _envelope(
    *,
    should_run: bool = True,
    effective_action: str = "normal_run",
    action_required: bool = False,
    quiet_noop_allowed: bool = False,
) -> dict[str, object]:
    return {
        "ok": True,
        "schema_version": "loopx_turn_envelope_v0",
        "goal_id": "fixture-goal",
        "agent_id": "codex-fixture",
        "should_run": should_run,
        "effective_action": effective_action,
        "action": {
            "must_attempt": should_run,
            "delivery_allowed": should_run,
            "quiet_noop_allowed": quiet_noop_allowed,
            "selected_todo": {
                "todo_id": "todo_fixture0001",
                "text": "Advance one public fixture",
            },
        },
        "user": {
            "action_required": action_required,
            "open_count": 1 if action_required else 0,
            "notify": "NOTIFY" if action_required else "DONT_NOTIFY",
        },
        "writeback": {"spend_after_validation": should_run},
        "scheduler": {"action": "run_now" if should_run else "wait"},
        "action_signature": {
            "matches": True,
            "source_hash": "sha256:fixture",
            "envelope_hash": "sha256:fixture",
        },
        "compaction": {"within_budget": True},
    }


@pytest.mark.parametrize("primary, expected", [
    (None, None), (False, None), (0, None), (" \t", None),
    (" todo_other ", "todo_other"), (True, "True"), (1e-7, "1e-07"),
    (["owner"], "['owner']"), ({"id": "owner"}, "{'id': 'owner'}"),
    ("\x1c todo_other \x1f", "todo_other"), ("\u0085todo_other\u0085", "todo_other"),
    ("\ufefftodo_other\ufeff", "\ufefftodo_other\ufeff"),
])
def test_planning_and_recovery_retain_historical_selected_work_codec(primary, expected):
    """Old journal identity/hash encoding survives migration to the typed selector."""
    from hashlib import sha256
    from loopx.control_plane.quota.turn_envelope import turn_envelope_action_signature_document
    from loopx.control_plane.turn_driver.driver import reconcile_failed_turn_session_request

    for schema, mode in (("task_orchestration_contract_v2", "adaptive"),
                         ("task_orchestration_contract_v1", "adaptive"),
                         ("task_orchestration_contract_v2", "parallel")):
        envelope = _envelope()
        envelope["task_orchestration_contract"] = {
            "schema_version": schema, "mode": mode, "primary_todo_id": primary,
        }
        selected = ({"todo_id": expected, "source": "task_orchestration_contract.primary_todo_id"}
                    if expected is not None and schema == "task_orchestration_contract_v2" and mode == "adaptive"
                    else envelope["action"]["selected_todo"])
        signature = turn_envelope_action_signature_document(envelope)
        signature["action"]["selected_todo"] = selected
        action_hash = "sha256:" + sha256(json.dumps(signature, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        plan = build_loopx_turn_plan(envelope, host="codex-cli", execution_mode="isolated-headless",
                                     session_scope="todo", turn_instance_id="legacy-selected-work")
        assert plan["route"]["selected_todo"] == selected
        identity = {"lineage": {"goal_id": "fixture-goal", "agent_id": "codex-fixture",
                               "todo_id": selected["todo_id"], "action_hash": action_hash},
                    "host": "codex-cli", "execution_mode": "isolated-headless",
                    "scheduler_owner": plan["host"]["scheduler_owner"], "session_action": "start_new",
                    "turn_instance_id": "legacy-selected-work"}
        assert plan["transaction"]["turn_key"] == "sha256:" + sha256(json.dumps(identity, ensure_ascii=False,
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        binding = {"schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
                   "goal_id": "fixture-goal", "agent_id": "codex-fixture", "todo_id": selected["todo_id"]}
        recovered = reconcile_failed_turn_session_request({"turn_envelope": envelope, "session": plan["session"]},
                                                          session_binding=binding)
        assert recovered["session"]["action"] == "resume"
        assert recovered["session"]["binding_status"] == "failed_turn_recovery"


def _interactive_codex_plan(envelope):
    return build_loopx_turn_plan(
        envelope,
        host="codex-cli",
        execution_mode="interactive-visible",
    )


def test_turn_plan_projects_ready_route_without_side_effects() -> None:
    envelope = _envelope()

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert payload["schema_version"] == "loopx_turn_plan_v0"
    assert payload["mode"] == "plan"
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert payload["route"]["would_invoke_host"] is True
    assert payload["route"]["host_invocation_allowed"] is False
    assert payload["session"] == {
        "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
        "action": "start_new",
        "context_policy": {
            "schema_version": "loopx_iteration_context_policy_v0",
            "mode": "resume",
            "scope": "iteration",
            "binding_scope": "agent",
        },
    }
    assert payload["transaction"]["status"] == "planned"
    assert payload["transaction"]["phases"] == [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
        "quota_spend",
        "scheduler_apply",
        "scheduler_ack",
    ]
    assert payload["transaction"]["receipt_seed"]["status"] == "not_executed"
    assert payload["transaction"]["receipt_seed"]["next_phase"] == "host_execute"
    settlement_plan = payload["transaction"]["settlement_plan"]
    assert settlement_plan["identity"]["goal_id"] == "fixture-goal"
    assert settlement_plan["identity"]["agent_id"] == "codex-fixture"
    assert settlement_plan["identity"]["todo_id"] == "todo_fixture0001"
    assert [step["kind"] for step in settlement_plan["ordered_steps"]] == [
        "validation",
        "durable_writeback",
        "quota_spend",
        "terminal_closeout",
    ]
    for step in settlement_plan["ordered_steps"]:
        assert step["owner"]
        assert step["precondition"]
        assert step["idempotency_key_ref"] == "$.identity.effect_id"
        assert step["expected_receipt"]
    assert settlement_plan["host_handoff"]["inside_agent_settlement"] is False
    assert payload["turn_envelope"] == envelope
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "scheduler_acknowledged": False,
        "quota_spent": False,
    }
    assert payload["boundary"]["read_only"] is True


def test_dsh_turn_plan_uses_the_headless_outer_controller_context() -> None:
    payload = build_loopx_turn_plan(
        _envelope(),
        host="dsh",
        execution_mode="isolated-headless",
    )

    assert payload["ok"] is True
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert payload["host"]["kind"] == "dsh"
    assert payload["host"]["explicit_isolation"] is True
    assert payload["scheduler_execution_context"] == {
        "schema_version": "scheduler_execution_context_v0",
        "host_surface": "generic_cli",
        "scheduler_owner": "outer_controller",
        "execution_mode": "isolated_headless",
        "source": "loopx_turn",
        "valid": True,
        "codex_app_applicability": "not_applicable",
    }


def test_app_server_turn_retains_agent_session_and_names_its_actual_host() -> None:
    payload = build_loopx_turn_plan(_envelope(), host="codex-app-server",
        execution_mode="isolated-headless", session_scope="agent",
        session_binding={"schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
            "goal_id": "fixture-goal", "agent_id": "codex-fixture"})
    assert payload["ok"] and payload["session"]["action"] == "resume"
    assert payload["host"]["kind"] == "codex-app-server"
    assert payload["scheduler_execution_context"]["host_surface"] == "codex_app_server"
    assert payload["scheduler_execution_context"]["scheduler_owner"] == "outer_controller"
    assert payload["scheduler_execution_context"]["codex_app_applicability"] == "not_applicable"


def _adaptive_envelope() -> dict[str, object]:
    envelope = _envelope()
    envelope["task_orchestration_contract"] = {
        "schema_version": "task_orchestration_contract_v2",
        "mode": "adaptive",
        "coordinator_agent_id": "codex-fixture",
        "child_brief_defaults": {
            "schema_version": "subagent_control_plane_handoff_v0",
            "parent_goal_id": "fixture-goal",
            "authority_artifact": "quota_should_run.goal_boundary",
            "latest_state_ref": "quota_should_run.action_signature.source_hash",
            "context_policy": {
                "selection_owner": "task_coordinator",
                "default": "fresh",
                "allowed": ["fresh", "resume"],
            },
            "expected_output": "public_safe_evidence",
            "execution_policy": {
                "timeout": "bounded_by_host_turn",
                "cancel": "task_coordinator_or_host_timeout",
            },
            "child_guard_policy": "prevention_first_v0",
            "validation_policy": "report validation commands and results",
            "acceptance": [
                "report completed scope and evidence",
                "do not write LoopX state or spend quota",
            ],
        },
        "eligible_child_lanes": [
            {
                "todo_id": "todo_child001",
                "task_domain": "validation",
                "execution_kind": "ephemeral_child",
                "child_brief": {
                    "todo_id": "todo_child001",
                    "objective": "Validate one independent fixture.",
                    "action_kind": "validate",
                    "task_domain": "validation",
                    "required_capabilities": [],
                    "task_repository": None,
                    "required_write_scopes": [],
                    "workspace_isolation": "not_required",
                },
            }
        ],
        "writeback_owner": "task_coordinator",
    }
    return envelope


def _signed_adaptive_envelope(
    *,
    stale_selected_todo_id: str,
    recommended_action: str = "Advance one public fixture",
) -> dict[str, object]:
    decision = {
        "ok": True,
        "goal_id": "fixture-goal",
        "agent_identity": {"agent_id": "codex-fixture"},
        "decision": "run",
        "should_run": True,
        "effective_action": "normal_run",
        "state": "eligible",
        "recommended_action": recommended_action,
        "selected_todo": {
            "todo_id": stale_selected_todo_id,
            "text": "A stale pre-orchestration selection",
        },
        "interaction_contract": {
            "schema_version": "loopx_interaction_contract_v0",
            "mode": "normal_run",
            "user_channel": {
                "action_required": False,
                "notify": "DONT_NOTIFY",
            },
            "agent_channel": {
                "must_attempt": True,
                "delivery_allowed": True,
                "quiet_noop_allowed": False,
            },
            "cli_channel": {
                "spend_after_validation": True,
            },
        },
        "task_orchestration_contract": {
            **_adaptive_envelope()["task_orchestration_contract"],
            "primary_todo_id": "todo_primary",
        },
    }
    return build_turn_envelope(decision)


def test_turn_plan_maps_admitted_child_to_codex_native_operation() -> None:
    payload = build_loopx_turn_plan(
        _adaptive_envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
    )

    orchestration = payload["turn_envelope"]["task_orchestration_contract"]
    lane_brief = orchestration["eligible_child_lanes"][0]["child_brief"]
    brief = {
        **orchestration["child_brief_defaults"],
        **lane_brief,
        "evidence_boundary": {
            "task_domain": "validation",
            "task_repository": None,
            "required_write_scopes": [],
        },
    }
    topology = payload["subagent_execution_topology"]
    lane = topology["lanes"][0]
    task_packet = lane["task_packet"]
    source_state_ref = "sha256:fixture"
    assert payload["child_operations"] == [
        {
            "schema_version": "loopx_child_host_operation_v0",
            "todo_id": "todo_child001",
            "host": "codex-cli",
            "selection_owner": "task_coordinator",
            "recommended_context": "fresh",
            "available_contexts": ["fresh"],
            "brief": brief,
            "result_channel": "public_safe_typed_evidence",
            "writeback_owner": "task_coordinator",
            "bundle_id": topology["bundle_id"],
            "lane_id": lane["lane_id"],
            "execution_kind": "ephemeral_child",
            "source_state_ref": source_state_ref,
            "task_packet_digest": lane["task_packet_digest"],
            "task_packet": task_packet,
            "effect_boundary": "held_evidence_only",
            "workspace_ref": None,
            "host_adapter": {
                "host": "codex-cli",
                "native_operation": "spawn_agent",
                "arguments": {"fork_turns": "none"},
                "requires_session": False,
            },
        }
    ]
    assert topology == {
        "schema_version": "subagent_execution_topology_v0",
        "goal_id": "fixture-goal",
        "bundle_id": topology["bundle_id"],
        "coordinator_agent_id": "codex-fixture",
        "source_state_ref": source_state_ref,
        "topology": "ephemeral_children",
        "execution_envelope": {
            "source": "task_orchestration_contract_v2",
            "expires_with_turn": True,
            "max_children": 1,
            "allowed_effect_classes": ["local_read"],
        },
        "rationale_codes": ["admitted_ephemeral_child_lanes"],
        "lanes": [
            {
                "lane_id": lane["lane_id"],
                "todo_id": "todo_child001",
                "execution_kind": "ephemeral_child",
                "admission_ref": "task_orchestration_contract_v2:todo_child001",
                "effect_boundary": "held_evidence_only",
                "allowed_effect_classes": ["local_read"],
                "workspace_requirement": "not_required",
                "workspace_ref": None,
                "task_packet": task_packet,
                "task_packet_digest": lane["task_packet_digest"],
            }
        ],
    }
    assert task_packet["schema_version"] == "child_execution_task_packet_v0"
    assert task_packet["objective"] == "Validate one independent fixture."
    assert task_packet["action_kind"] == "validate"
    assert task_packet["deliverable"] == "public_safe_evidence"
    assert task_packet["acceptance_mode"] == "parent_review_only"
    assert task_packet["acceptance"] == [
        "report completed scope and evidence",
        "do not write LoopX state or spend quota",
    ]
    assert task_packet["context"] == {
        "mode": "fresh",
        "inheritance": "none",
    }
    assert task_packet["guard"] == {
        "schema_version": "child_execution_guard_v0",
        "pre_spawn": "require_complete_task_packet",
        "on_deviation": "project_stop_and_quarantine_child",
        "evidence_disposition": "candidate_until_parent_accepts",
        "parent_blocked": False,
        "parent_continuation": "continue",
        "fallback_actions": [
            "retry_fresh",
            "replace_child",
            "serial_takeover",
            "ignore_optional_result",
        ],
    }
    assert lane["task_packet_digest"].startswith("sha256:")


def test_turn_plan_rejects_incomplete_child_lane_without_blocking_parent() -> None:
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    defaults = orchestration["child_brief_defaults"]
    assert isinstance(defaults, dict)
    defaults.pop("acceptance")
    lanes = orchestration["eligible_child_lanes"]
    assert isinstance(lanes, list)
    lanes.append(
        {
            "todo_id": "todo_child002",
            "task_domain": "validation",
            "execution_kind": "ephemeral_child",
            "child_brief": {
                "todo_id": "todo_child002",
                "objective": "Validate another independent fixture.",
                "action_kind": "validate",
                "task_domain": "validation",
                "required_capabilities": [],
                "task_repository": None,
                "required_write_scopes": [],
                "workspace_isolation": "not_required",
                "acceptance": ["return one bounded validation result"],
            },
        }
    )

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert [item["todo_id"] for item in payload["child_operations"]] == [
        "todo_child002"
    ]
    topology = payload["subagent_execution_topology"]
    assert topology["topology"] == "ephemeral_children"
    assert [lane["todo_id"] for lane in topology["lanes"]] == ["todo_child002"]
    assert topology["pre_spawn_rejections"] == [
        {
            "schema_version": "child_execution_rejection_v0",
            "todo_id": "todo_child001",
            "stage": "pre_spawn",
            "reason_codes": ["child_task_packet_incomplete"],
            "launch_allowed": False,
            "recommended_child_action": "do_not_launch",
            "parent_blocked": False,
            "parent_continuation": "continue",
            "fallback_actions": list(CHILD_FALLBACK_ACTIONS),
        }
    ]


def test_turn_plan_falls_back_to_serial_when_every_child_packet_is_incomplete() -> (
    None
):
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    defaults = orchestration["child_brief_defaults"]
    assert isinstance(defaults, dict)
    defaults.pop("acceptance")

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert "child_operations" not in payload
    topology = payload["subagent_execution_topology"]
    assert topology["topology"] == "serial"
    assert topology["rationale_codes"] == [
        "parent_serial_fallback",
        "child_launch_rejected",
    ]
    assert topology["lanes"] == []
    assert topology["pre_spawn_rejections"][0]["parent_blocked"] is False


def test_turn_plan_rejects_excess_child_lane_without_blocking_admitted_sibling() -> (
    None
):
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    orchestration["max_children"] = 1
    lanes = orchestration["eligible_child_lanes"]
    assert isinstance(lanes, list)
    lanes.append(
        {
            "todo_id": "todo_child002",
            "task_domain": "validation",
            "execution_kind": "ephemeral_child",
            "child_brief": {
                "todo_id": "todo_child002",
                "objective": "Validate another independent fixture.",
                "task_domain": "validation",
            },
        }
    )

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert [item["todo_id"] for item in payload["child_operations"]] == [
        "todo_child001"
    ]
    topology = payload["subagent_execution_topology"]
    assert [lane["todo_id"] for lane in topology["lanes"]] == ["todo_child001"]
    rejection = topology["pre_spawn_rejections"][0]
    assert rejection["todo_id"] == "todo_child002"
    assert rejection["reason_codes"] == ["child_capacity_exceeded"]
    assert rejection["parent_blocked"] is False
    assert rejection["fallback_actions"] == list(CHILD_FALLBACK_ACTIONS)


def test_turn_plan_exposes_forked_snapshot_only_when_explicitly_selected() -> None:
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    defaults = orchestration["child_brief_defaults"]
    assert isinstance(defaults, dict)
    defaults["context_policy"] = {
        "selection_owner": "task_coordinator",
        "default": "forked_snapshot",
        "allowed": ["fresh", "forked_snapshot"],
    }

    payload = _interactive_codex_plan(envelope)

    operation = payload["child_operations"][0]
    assert operation["recommended_context"] == "forked_snapshot"
    assert operation["available_contexts"] == ["fresh", "forked_snapshot"]
    assert operation["task_packet"]["context"] == {
        "mode": "forked_snapshot",
        "inheritance": "parent_conversation_snapshot",
    }
    assert operation["host_adapter"] == {
        "host": "codex-cli",
        "native_operation": "spawn_agent",
        "arguments": {"fork_turns": "all"},
        "requires_session": False,
    }


def test_turn_plan_keeps_declared_validation_with_registered_parent() -> None:
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    lanes = orchestration["eligible_child_lanes"]
    assert isinstance(lanes, list)
    child_brief = lanes[0]["child_brief"]
    assert isinstance(child_brief, dict)
    child_brief.update(
        validation_declared=True,
        validation_label="child regression",
    )

    payload = _interactive_codex_plan(envelope)

    validation = payload["child_operations"][0]["task_packet"]["validation"]
    assert validation == {
        "declared": True,
        "authority_ref": "todo:todo_child001:completion_validation",
        "execution_owner": "registered_parent",
        "command_disclosed": False,
        "label": "child regression",
        "policy": (
            "registered parent runs declared todo completion validation; "
            "child reports relevant validation evidence"
        ),
    }
    assert payload["child_operations"][0]["task_packet"]["acceptance_mode"] == (
        "parent_validation_then_review"
    )


def test_turn_plan_rejects_context_not_supported_by_selected_host() -> None:
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    defaults = orchestration["child_brief_defaults"]
    assert isinstance(defaults, dict)
    defaults["context_policy"] = {
        "selection_owner": "task_coordinator",
        "default": "forked_snapshot",
        "allowed": ["fresh", "forked_snapshot"],
    }

    payload = build_loopx_turn_plan(
        envelope,
        host="claude-code",
        execution_mode="interactive-visible",
    )

    assert payload["ok"] is True
    assert "child_operations" not in payload
    rejection = payload["subagent_execution_topology"][
        "pre_spawn_rejections"
    ][0]
    assert rejection["reason_codes"] == ["child_task_packet_incomplete"]
    assert rejection["parent_blocked"] is False


def test_turn_plan_rejects_resume_without_child_session_binding() -> None:
    envelope = _adaptive_envelope()
    orchestration = envelope["task_orchestration_contract"]
    assert isinstance(orchestration, dict)
    defaults = orchestration["child_brief_defaults"]
    assert isinstance(defaults, dict)
    defaults["context_policy"] = {
        "selection_owner": "task_coordinator",
        "default": "resume",
        "allowed": ["fresh", "resume"],
    }

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert "child_operations" not in payload
    rejection = payload["subagent_execution_topology"][
        "pre_spawn_rejections"
    ][0]
    assert rejection["reason_codes"] == ["child_task_packet_incomplete"]
    assert rejection["parent_blocked"] is False


def test_task_packet_digest_is_independent_of_host_adapter() -> None:
    envelope = _adaptive_envelope()

    codex = _interactive_codex_plan(envelope)
    claude = build_loopx_turn_plan(
        envelope,
        host="claude-code",
        execution_mode="interactive-visible",
    )

    codex_operation = codex["child_operations"][0]
    claude_operation = claude["child_operations"][0]
    assert codex_operation["task_packet"] == claude_operation["task_packet"]
    assert codex_operation["task_packet_digest"] == claude_operation[
        "task_packet_digest"
    ]
    assert codex_operation["host_adapter"] != claude_operation["host_adapter"]


def test_turn_plan_uses_adaptive_primary_todo_for_bundle_lineage() -> None:
    first_envelope = _signed_adaptive_envelope(
        stale_selected_todo_id="todo_stale_selection",
    )
    second_envelope = _signed_adaptive_envelope(
        stale_selected_todo_id="todo_another_stale_selection",
    )
    assert first_envelope["action_signature"]["matches"] is True
    assert (
        first_envelope["action_signature"]["source_hash"]
        == first_envelope["action_signature"]["envelope_hash"]
    )
    assert second_envelope["action_signature"]["matches"] is True
    assert (
        second_envelope["action_signature"]["source_hash"]
        == second_envelope["action_signature"]["envelope_hash"]
    )
    assert (
        first_envelope["action_signature"]["source_hash"]
        != second_envelope["action_signature"]["source_hash"]
    )

    payload = build_loopx_turn_plan(
        first_envelope,
        host="codex-cli",
        execution_mode="interactive-visible",
    )

    assert payload["ok"] is True
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert payload["route"]["selected_todo"] == {
        "todo_id": "todo_primary",
        "source": "task_orchestration_contract.primary_todo_id",
    }
    same_primary_plan = build_loopx_turn_plan(
        second_envelope,
        host="codex-cli",
        execution_mode="interactive-visible",
    )
    changed_action_plan = build_loopx_turn_plan(
        _signed_adaptive_envelope(
            stale_selected_todo_id="todo_stale_selection",
            recommended_action="Advance a different public fixture",
        ),
        host="codex-cli",
        execution_mode="interactive-visible",
    )
    assert (
        payload["transaction"]["turn_key"]
        == same_primary_plan["transaction"]["turn_key"]
    )
    assert (
        payload["subagent_execution_topology"]["source_state_ref"]
        != same_primary_plan["subagent_execution_topology"]["source_state_ref"]
    )
    assert (
        payload["subagent_execution_topology"]["bundle_id"]
        == same_primary_plan["subagent_execution_topology"]["bundle_id"]
    )
    assert (
        payload["transaction"]["turn_key"]
        != changed_action_plan["transaction"]["turn_key"]
    )


def test_turn_plan_exposes_only_qualified_claude_child_contexts() -> None:
    envelope = _adaptive_envelope()
    payload = build_loopx_turn_plan(
        envelope,
        host="claude-code",
        execution_mode="interactive-visible",
    )
    orchestration = envelope["task_orchestration_contract"]
    lane_brief = orchestration["eligible_child_lanes"][0]["child_brief"]
    brief = {
        **orchestration["child_brief_defaults"],
        **lane_brief,
        "evidence_boundary": {
            "task_domain": "validation",
            "task_repository": None,
            "required_write_scopes": [],
        },
    }
    topology = payload["subagent_execution_topology"]
    lane = topology["lanes"][0]
    source_state_ref = topology["source_state_ref"]

    assert payload["child_operations"][0] == {
        "schema_version": "loopx_child_host_operation_v0",
        "todo_id": "todo_child001",
        "host": "claude-code",
        "selection_owner": "task_coordinator",
        "recommended_context": "fresh",
        "available_contexts": ["fresh"],
        "brief": brief,
        "result_channel": "public_safe_typed_evidence",
        "writeback_owner": "task_coordinator",
        "bundle_id": topology["bundle_id"],
        "lane_id": lane["lane_id"],
        "execution_kind": "ephemeral_child",
        "source_state_ref": source_state_ref,
        "task_packet_digest": lane["task_packet_digest"],
        "task_packet": lane["task_packet"],
        "effect_boundary": "held_evidence_only",
        "workspace_ref": None,
        "host_adapter": {
            "host": "claude-code",
            "native_operation": "Task",
            "arguments": {},
            "requires_session": False,
        },
    }


def test_codex_session_binding_uses_adaptive_primary_todo(
    tmp_path: Path,
) -> None:
    envelope = _adaptive_envelope()
    envelope["action"]["selected_todo"] = {
        "todo_id": "todo_stale_selection",
        "text": "A stale pre-orchestration selection",
    }
    envelope["task_orchestration_contract"]["primary_todo_id"] = "todo_primary"
    lineage = {
        "goal_id": "fixture-goal",
        "agent_id": "codex-fixture",
        "todo_id": "todo_primary",
    }
    _store_codex_cli_session(
        tmp_path,
        lineage=lineage,
        session_id="session-primary",
    )

    assert codex_cli_session_binding(tmp_path, envelope) == {
        "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
        **lineage,
    }


def test_codex_session_store_falls_back_when_fchmod_is_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(os, "fchmod", raising=False)
    envelope = _envelope()
    lineage = {
        "goal_id": "fixture-goal",
        "agent_id": "codex-fixture",
        "todo_id": "todo_fixture0001",
    }

    _store_codex_cli_session(
        tmp_path,
        lineage=lineage,
        session_id="session-without-fchmod",
    )

    assert codex_cli_session_binding(tmp_path, envelope) == {
        "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
        **lineage,
    }


@pytest.mark.parametrize(
    "digest", ["A" * 64, "a" * 63, "a" * 65, "sha256:" + "a" * 64,
               " " + "a" * 64, "a" * 64 + "\n", "é" * 64],
)
@pytest.mark.parametrize("retained", [False, True])
def test_checkpoint_session_digest_rejection_preserves_the_original_record(
    tmp_path: Path, digest: str, retained: bool,
) -> None:
    lineage = {"goal_id": "fixture-goal", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                            checkpoint_artifact_sha256="a" * 64)
    path = _session_path(tmp_path, lineage)
    if retained:
        document = json.loads(path.read_text(encoding="utf-8"))
        document["checkpoint_artifact_sha256"] = digest
        path.write_text(json.dumps(document), encoding="utf-8")
    before = path.read_bytes()
    message = "stored checkpoint session source digest is invalid" if retained else "checkpoint session source digest is invalid"
    with pytest.raises(ValueError) as failure:
        _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                                checkpoint_artifact_sha256=None if retained else digest)
    assert str(failure.value) == message
    assert path.read_bytes() == before


@pytest.mark.parametrize("digest", [42, False, [], {}])
@pytest.mark.parametrize("retained", [False, True])
def test_checkpoint_session_digest_type_rejection_has_no_partial_write(
    tmp_path: Path, digest: Any, retained: bool,
) -> None:
    lineage = {"goal_id": "fixture-goal", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    path = _session_path(tmp_path, lineage)
    if retained:
        _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                                checkpoint_artifact_sha256="a" * 64)
        document = json.loads(path.read_text(encoding="utf-8"))
        document["checkpoint_artifact_sha256"] = digest
        path.write_text(json.dumps(document), encoding="utf-8")
    before = path.read_bytes() if retained else None
    with pytest.raises(ValueError if retained else TypeError):
        _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                                checkpoint_artifact_sha256=None if retained else digest)
    assert (path.read_bytes() if path.exists() else None) == before


def test_checkpoint_session_observation_retains_provenance_and_refuses_replacement(tmp_path: Path) -> None:
    lineage = {"goal_id": "fixture-goal", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    root = str(tmp_path.resolve())
    _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                            checkpoint_artifact_sha256="a" * 64, checkpoint_artifact_root=root)
    path = _session_path(tmp_path, lineage)
    before = path.read_bytes()
    _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original")
    assert path.read_bytes() == before
    assert load_codex_cli_session(tmp_path, lineage=lineage)["checkpoint_artifact_root"] == root
    with pytest.raises(ValueError, match="checkpoint session source digest cannot change"):
        _store_codex_cli_session(tmp_path, lineage=lineage, session_id="original",
                                checkpoint_artifact_sha256="b" * 64)
    assert path.read_bytes() == before


def test_generic_host_does_not_project_unqualified_child_operations() -> None:
    payload = build_loopx_turn_plan(
        _adaptive_envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
    )

    assert payload["ok"] is True
    assert "child_operations" not in payload
    assert "subagent_execution_topology" not in payload


def test_turn_host_request_carries_typed_child_operations() -> None:
    plan = build_loopx_turn_plan(
        _adaptive_envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
    )

    request = build_loopx_turn_host_request(plan)

    assert request["child_operations"] == plan["child_operations"]
    assert (
        request["subagent_execution_topology"]
        == plan["subagent_execution_topology"]
    )
    assert request["child_operations"][0]["available_contexts"][0] == "fresh"
    assert request["child_operations"][0]["host_adapter"] == {
        "host": "codex-cli",
        "native_operation": "spawn_agent",
        "arguments": {"fork_turns": "none"},
        "requires_session": False,
    }
    assert request["result_contract"]["stdout"] == "one public-safe JSON object"


def test_turn_host_request_carries_reward_memory_decision_context() -> None:
    from tests.control_plane.reward_memory_host_fixture import enable_plan_memory
    plan = build_loopx_turn_plan(
        _adaptive_envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
    )
    enable_plan_memory(plan)
    plan["reward_memory_recall"].update({
        "schema_version": "agent_turn_recall_v0",
        "status": "applied",
        "context": {
            "schema_version": "agent_turn_recall_context_v0",
            "guidance": [
                {
                    "candidate_ref": "candidate:reviewed",
                    "target_class": "soft_preference",
                    "content_summary": "Reuse the verified validation sequence.",
                }
            ],
        },
        "grants_new_action_authority": False,
    })

    from tests.control_plane.reward_memory_host_fixture import register_plan_memory
    register_plan_memory(plan)
    request = build_loopx_turn_host_request(plan)

    expected_recall = {
        **plan["reward_memory_recall"],
        "context": plan["turn_context_contributions"][0]["context_fields"][
            "reward_memory_recall"
        ]["context"],
    }
    assert request["reward_memory_recall"] == expected_recall
    assert request["reward_memory_recall"]["context"]["guidance"][0][
        "content_summary"
    ]


def test_turn_help_omits_legacy_agent_loop_entrypoint() -> None:
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(["--help"])

    assert exit_code == 0
    assert "agent-loop" not in output.getvalue()
    assert "turn" in output.getvalue()


@pytest.mark.parametrize(
    ("options", "error"),
    [
        (["--host", "codex-cli", "--dsh-context-pages"], "--dsh-context-pages requires the ordinary DSH SDK host"),
        (
            ["--dsh-operation-module", "relative.js", "--dsh-runner", "unused.py"],
            "--dsh-operation-module requires the dsh SDK host without --dsh-runner",
        ),
        (
            ["--dsh-operation-module", "relative.js", "--dsh-runner", "unused.py", "--dsh-context-pages"],
            "--dsh-context-pages requires the ordinary DSH SDK host",
        ),
    ],
)
def test_dsh_cli_rejects_conflicting_transport_options_before_launch(tmp_path, capsys, options, error):
    project, runtime, registry = _write_live_fixture(tmp_path)
    code = cli_main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "dsh", "--project", str(project), "--no-global-sync", "--execute", *options,
    ])

    payload = json.loads(capsys.readouterr().out)
    assert code == 1 and payload["error"] == error
    assert payload["effects"]["host_invoked"] is False
    assert payload["effects"]["quota_spent"] is False


def test_turn_plan_resumes_only_a_matching_session_binding() -> None:
    payload = build_loopx_turn_plan(
        _envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
        session_binding={
            "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        },
    )

    assert payload["ok"] is True
    assert payload["session"]["action"] == "resume"
    assert payload["boundary"]["opaque_session_handle_omitted"] is True


@pytest.mark.parametrize("field", ["goal_id", "agent_id", "todo_id"])
def test_agent_session_scope_preserves_current_turn_identity(field) -> None:
    binding = {
        "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
        "goal_id": "fixture-goal", "agent_id": "codex-fixture",
        "todo_id": "todo_fixture0001",
    }
    binding[field] = "different-identity"
    payload = build_loopx_turn_plan(
        _envelope(), host="codex-cli", execution_mode="interactive-visible",
        session_binding=binding, session_scope="agent",
    )
    assert payload["ok"] is (field == "todo_id")
    assert payload["session"]["action"] == ("resume" if field == "todo_id" else "reject")
    if field == "todo_id":
        assert payload["session"]["context_policy"]["binding_scope"] == "agent"
        assert payload["transaction"]["settlement_plan"]["identity"]["todo_id"] == "todo_fixture0001"


@pytest.mark.parametrize("host", ["dsh", "generic-cli"])
def test_session_scope_uses_builtin_capabilities_over_registry_overrides(monkeypatch, host):
    from loopx.hosts import capabilities
    from loopx.control_plane.turn_driver.driver import resolve_turn_session_scope

    registry = capabilities.HostCapabilitiesRegistry()
    override = capabilities.HostHarnessCapabilities(
        host_id=host,
        integration_tier="in_tree_codesigned",
        adapter_module="tests.fixture_host",
        supported_capabilities=("managed_thread_resume", "session_identity_binding"),
        description="A substitute descriptor for the capabilities display.",
    )
    registry.register(override)
    monkeypatch.setattr(capabilities, "DEFAULT_HOST_CAPABILITIES_REGISTRY", registry)
    assert capabilities.get_host_capabilities(host) == override
    assert resolve_turn_session_scope(host=host, requested_session_scope="agent") == "todo"
    with pytest.raises(ValueError, match="agent session scope requires a Codex conversation host"):
        build_loopx_turn_plan(_envelope(), host=host, execution_mode="isolated-headless", session_scope="agent")


def test_turn_plan_rejects_session_binding_identity_drift() -> None:
    payload = build_loopx_turn_plan(
        _envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
        session_binding={
            "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
            "goal_id": "another-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        },
    )

    assert payload["ok"] is False
    assert payload["route"]["kind"] == LoopXTurnRoute.CONTRACT_ERROR.value
    assert payload["route"]["would_invoke_host"] is False
    assert payload["session"]["action"] == "reject"
    assert payload["session"]["binding_status"] == "identity_mismatch"
    assert payload["transaction"]["status"] == "not_applicable"
    assert payload["effects"]["host_invoked"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_agent_session_reuses_planning_across_completed_todos(tmp_path, monkeypatch, provider):
    from benchmark.runtime.codex import Execution
    from benchmark.runtime.sessions import BenchmarkSessionWake
    from tests.test_loopx_turn_codex_cli import _fake_codex

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, extra_agent_todo_lines=(
        "- [ ] [P1] Complete the successor fixture.",
        "  <!-- loopx:todo todo_id=todo_fixture0002 status=open task_class=advancement_task "
        "action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
    ))
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    # A planning exec observes the native ID before either Todo is executed.
    env = {"LOOPX_RUNTIME_ROOT": str(runtime), "LOOPX_REGISTRY": str(registry),
           "LOOPX_GOAL_ID": "loopx-turn-fixture", "LOOPX_AGENT_ID": "codex-fixture",
           "LOOPX_PROJECT": str(project), "CODEX_HOME": str(home), "CODEX_BIN": str(binary),
           "MODEL_NAME": "fixture-model", "REASONING_EFFORT": "high"}
    wake = BenchmarkSessionWake(env, Execution(context="resume", sandbox="read-only"), {})
    observed = tmp_path / "planning-stream.jsonl"
    observed.write_text('{"type":"thread.started","thread_id":"session-fixture-0001"}\n')
    wake.observe(observed)
    binary.write_text(binary.read_text().replace('"validated_progress"', '"validated_completion"').replace(
        'result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))',
        'pathlib.Path("completed-todo.txt").write_text("complete")\nresult.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))',
    ))
    cli_route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    host_selection = ["--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                      "--host", "codex-cli", "--execution-mode", "isolated-headless"]
    argv = [*cli_route, "turn", "run-once", *host_selection, "--project", str(project),
            "--codex-bin", str(binary), "--codex-model", "fixture-model",
            "--codex-reasoning-effort", "high", "--codex-sandbox", "read-only",
            "--no-global-sync", "--validation-command-json",
            json.dumps([sys.executable, "-c", "from pathlib import Path; assert Path('completed-todo.txt').read_text() == 'complete'"]),
            "--execute"]
    results = []
    for number in range(2):
        instance = ["--turn-instance-id", f"completion-{number}"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*cli_route, "turn", "plan", *host_selection, *instance,
                             "--include-transaction-detail"])
        plan = json.loads(output.getvalue())
        assert code == 0, plan
        assert plan["session"]["action"] == "resume"
        assert not any(plan["effects"].values())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*argv, *instance])
        result = json.loads(output.getvalue())
        assert code == 0, result
        assert result["status"] == "committed", result
        assert result["resume_turn_key"] == plan["transaction"]["turn_key"]
        results.append(result)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 2 and all("resume" in call and "session-fixture-0001" in call for call in calls)
    assert results[0]["resume_turn_key"] != results[1]["resume_turn_key"]
    journals = [json.loads(path.read_text()) for path in (runtime / "goals/loopx-turn-fixture/turns").glob("*.json")]
    assert {journal["writeback"]["completion"]["todo_id"] for journal in journals} == {
        "todo_fixture0001", "todo_fixture0002",
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_once_claims_zero_lease_before_codex_host(
    tmp_path, monkeypatch, provider,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        guard_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "quota", "should-run", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--context-delivery", "off",
        ])
    before = read_cli_policy_payload(output.getvalue(), returncode=guard_code)
    assert guard_code == 0, before
    preparation = before["execution_preparation"]
    assert preparation["state"] == "claim_required", before
    assert preparation["reason_code"] == "task_lease_missing", before
    assert preparation["claim"]["host_execution_allowed"] is True, before
    assert before["normal_delivery_allowed"] is False, before
    assert not log.exists()

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
            "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
            "--codex-sandbox", "read-only", "--no-global-sync",
            "--validation-command-json",
            json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]),
            "--execute",
        ])
    result = json.loads(output.getvalue())
    assert exit_code == 0, result
    assert result["status"] == "committed", result
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 1, calls


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_once_conflicting_turn_identity_does_not_claim_another_todo(
    tmp_path, monkeypatch, provider,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        provider=provider,
        handoff_mode="hard_lease",
        extra_agent_todo_lines=(
            "- [ ] [P1] Complete the conflicting successor fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture "
            "priority=P1 -->",
        ),
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        guard_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "quota", "should-run", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--todo-id", "todo_fixture0001",
            "--turn-instance-id", "bound-preparation-turn", "--context-delivery", "off",
        ])
    bound = read_cli_policy_payload(output.getvalue(), returncode=guard_code)
    assert guard_code == 0, bound
    assert bound["heartbeat_receipt"]["turn_instance_id"] == "bound-preparation-turn"
    assert bound["heartbeat_receipt"]["settlement_identity"]["todo_id"] == "todo_fixture0001"

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--todo-id", "todo_fixture0002",
            "--turn-instance-id", "bound-preparation-turn",
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
            "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
            "--codex-sandbox", "read-only", "--no-global-sync",
            "--validation-command-json",
            json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]),
            "--execute",
        ])
    refused = json.loads(output.getvalue())
    assert exit_code == 1, refused
    assert "belongs to another settlement identity" in refused["error"]
    assert not log.exists()

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        lease_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "task-lease", "inspect", "--goal-id", "loopx-turn-fixture",
            "--todo-id", "todo_fixture0002",
        ])
    lease = read_cli_policy_payload(output.getvalue(), returncode=lease_code)
    assert lease_code == 0, lease
    assert lease["active"] is False, lease
    assert lease["lease"] is None, lease


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    ("requested_turn", "expected_error"),
    [
        (" bound-preparation-turn ", "belongs to another settlement identity"),
        ("bound preparation turn", "turn_instance_id must be"),
    ],
    ids=["padded-valid", "explicit-invalid"],
)
def test_run_once_validates_the_turn_identity_before_claiming(
    tmp_path, monkeypatch, provider, requested_turn, expected_error,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        provider=provider,
        handoff_mode="hard_lease",
        extra_agent_todo_lines=(
            "- [ ] [P1] Complete the conflicting successor fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture "
            "priority=P1 -->",
        ),
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        guard_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "quota", "should-run", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--todo-id", "todo_fixture0001",
            "--turn-instance-id", "bound-preparation-turn", "--context-delivery", "off",
        ])
    bound = read_cli_policy_payload(output.getvalue(), returncode=guard_code)
    assert guard_code == 0, bound
    assert bound["heartbeat_receipt"]["settlement_identity"]["todo_id"] == "todo_fixture0001"

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--todo-id", "todo_fixture0002",
            "--turn-instance-id", requested_turn,
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
            "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
            "--codex-sandbox", "read-only", "--no-global-sync",
            "--validation-command-json",
            json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]),
            "--execute",
        ])
    refused = json.loads(output.getvalue())
    assert exit_code == 1, refused
    assert expected_error in refused["error"]
    assert not log.exists()

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        lease_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "task-lease", "inspect", "--goal-id", "loopx-turn-fixture",
            "--todo-id", "todo_fixture0002",
        ])
    lease = read_cli_policy_payload(output.getvalue(), returncode=lease_code)
    assert lease_code == 0, lease
    assert lease["active"] is False, lease
    assert lease["lease"] is None, lease


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_once_reserves_turn_before_claim_under_competing_guard(
    tmp_path, monkeypatch, provider,
):
    from loopx.control_plane.turn_driver import codex_execution_preparation
    from tests.test_loopx_turn_codex_cli import _fake_codex

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        provider=provider,
        handoff_mode="hard_lease",
        extra_agent_todo_lines=(
            "- [ ] [P1] Compete for the same Turn fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture "
            "priority=P1 -->",
        ),
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))

    original_runner = codex_execution_preparation._default_runner
    competing_guard: dict[str, object] = {}

    def interleaving_runner(command, *, cwd, timeout):
        # This runs after the Turn reservation and immediately before the
        # ordinary claim subprocess, the exact window that previously let a
        # competing guard bind the same Turn to a different Todo first.
        if "claim" in command and "todo" in command:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                guard_code = cli_main([
                    "--registry", str(registry), "--runtime-root", str(runtime),
                    "--format", "json", "quota", "should-run",
                    "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                    "--todo-id", "todo_fixture0001",
                    "--turn-instance-id", "reserved-preparation-turn",
                    "--context-delivery", "off",
                ])
            competing_guard["code"] = guard_code
            competing_guard["payload"] = json.loads(output.getvalue())
        return original_runner(command, cwd=cwd, timeout=timeout)

    monkeypatch.setattr(codex_execution_preparation, "_default_runner", interleaving_runner)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "turn", "run-once",
            "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--todo-id", "todo_fixture0002",
            "--turn-instance-id", "reserved-preparation-turn",
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
            "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
            "--codex-sandbox", "read-only", "--no-global-sync",
            "--validation-command-json",
            json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]),
            "--execute",
        ])
    result = json.loads(output.getvalue())
    assert exit_code == 0, result
    assert result["status"] == "committed", result
    assert competing_guard["code"] == 1, competing_guard
    assert (
        competing_guard["payload"]["error_code"]
        == "heartbeat_receipt_identity_conflict"
    ), competing_guard
    assert (
        "settlement identity conflicts with the current selected Todo"
        in competing_guard["payload"]["reason"]
    ), competing_guard
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 1, calls

    for todo_id, expected_active in (
        ("todo_fixture0001", False),
        ("todo_fixture0002", True),
    ):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            lease_code = cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime),
                "--format", "json", "task-lease", "inspect",
                "--goal-id", "loopx-turn-fixture", "--todo-id", todo_id,
            ])
        lease = read_cli_policy_payload(output.getvalue(), returncode=lease_code)
        assert lease_code == 0, lease
        assert lease["active"] is expected_active, lease
        if not expected_active:
            assert lease["lease"] is None, lease


def test_turn_plan_transaction_key_is_stable_and_todo_scoped() -> None:
    first = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
    )
    repeated = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
    )
    changed_envelope = _envelope()
    changed_envelope["action"]["selected_todo"]["todo_id"] = "todo_fixture0002"
    changed = build_loopx_turn_plan(
        changed_envelope,
        host="generic-cli",
        execution_mode="isolated-headless",
    )

    assert first["transaction"]["turn_key"] == repeated["transaction"]["turn_key"]
    assert first["transaction"]["turn_key"] != changed["transaction"]["turn_key"]
    assert (
        first["transaction"]["settlement_plan"]["identity"]["effect_id"]
        == repeated["transaction"]["settlement_plan"]["identity"]["effect_id"]
    )
    assert (
        first["transaction"]["settlement_plan"]["identity"]["effect_id"]
        != changed["transaction"]["settlement_plan"]["identity"]["effect_id"]
    )


def test_source_goal_ref_scopes_turn_identity_without_changing_legacy_plan() -> None:
    legacy = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
    )
    instance_a = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        goal_ref={
            "goal_id": "fixture-goal",
            "goal_instance_id": "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        },
    )
    instance_b = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        goal_ref={
            "goal_id": "fixture-goal",
            "goal_instance_id": "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        },
    )

    assert "goal_ref" not in legacy
    assert "goal_ref" not in legacy["transaction"]
    assert instance_a["goal_ref"] == instance_a["transaction"]["goal_ref"]
    assert (
        instance_a["transaction"]["turn_key"]
        != instance_b["transaction"]["turn_key"]
    )
    assert (
        instance_a["transaction"]["turn_key"]
        != legacy["transaction"]["turn_key"]
    )


def test_turn_plan_instance_id_distinguishes_new_turns_from_retries() -> None:
    first = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        turn_instance_id="batch-42:turn-1",
    )
    retry = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        turn_instance_id="batch-42:turn-1",
    )
    second = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        turn_instance_id="batch-42:turn-2",
    )

    assert first["transaction"]["turn_instance_id"] == "batch-42:turn-1"
    assert first["transaction"]["turn_key"] == retry["transaction"]["turn_key"]
    assert first["transaction"]["turn_key"] != second["transaction"]["turn_key"]


def test_turn_plan_fresh_iteration_ignores_compatible_session_binding() -> None:
    payload = build_loopx_turn_plan(
        _envelope(),
        host="codex-cli",
        execution_mode="interactive-visible",
        session_binding={
            "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        },
        iteration_context_policy="fresh",
        turn_instance_id="cycle-2:iteration-1",
    )

    assert payload["ok"] is True
    assert payload["session"] == {
        "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
        "action": "start_new",
        "binding_status": "existing_binding_ignored",
        "context_policy": {
            "schema_version": "loopx_iteration_context_policy_v0",
            "mode": "fresh",
            "scope": "iteration",
            "binding_scope": "agent",
        },
    }
    assert payload["transaction"]["turn_instance_id"] == "cycle-2:iteration-1"


def test_turn_plan_rejects_unknown_iteration_context_policy() -> None:
    with pytest.raises(ValueError, match="iteration context policy"):
        build_loopx_turn_plan(
            _envelope(),
            host="codex-cli",
            execution_mode="interactive-visible",
            iteration_context_policy="automatic",
        )


@pytest.mark.parametrize(
    "instance_id",
    ["", "contains space", "private/path", "x" * 129],
)
def test_turn_plan_rejects_unsafe_instance_id(instance_id: str) -> None:
    with pytest.raises(ValueError, match="turn_instance_id"):
        build_loopx_turn_plan(
            _envelope(),
            host="generic-cli",
            execution_mode="isolated-headless",
            turn_instance_id=instance_id,
        )


@pytest.mark.parametrize(
    ("effective_action", "expected"),
    [
        ("capability_bridge_repair", LoopXTurnRoute.REPAIR_REQUIRED),
        ("autonomous_replan", LoopXTurnRoute.REPLAN_REQUIRED),
        ("successor_replan_required", LoopXTurnRoute.REPLAN_REQUIRED),
    ],
)
def test_turn_plan_projects_typed_recovery_routes(
    effective_action: str,
    expected: LoopXTurnRoute,
) -> None:
    payload = build_loopx_turn_plan(
        _envelope(effective_action=effective_action),
        host="generic-cli",
        execution_mode="isolated-headless",
    )

    assert payload["route"]["kind"] == expected.value
    assert payload["host"]["explicit_isolation"] is True
    assert payload["host"]["scheduler_owner"] == "outer_controller"
    assert payload["scheduler_execution_context"] == {
        "schema_version": "scheduler_execution_context_v0",
        "host_surface": "generic_cli",
        "scheduler_owner": "outer_controller",
        "execution_mode": "isolated_headless",
        "source": "loopx_turn",
        "valid": True,
        "codex_app_applicability": "not_applicable",
    }


def test_turn_plan_rejects_contradictory_scheduler_owner() -> None:
    payload = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
        scheduler_owner="host_automation",
    )

    assert payload["ok"] is False
    assert payload["route"]["kind"] == LoopXTurnRoute.CONTRACT_ERROR.value
    assert payload["route"]["would_invoke_host"] is False
    assert "cannot be owned by host_automation" in payload["error"]


def test_controller_replan_cannot_replace_an_original_todo_receipt(tmp_path: Path) -> None:
    from loopx.cli_commands.turn_decision import _attach_original_replan_settlement

    decision = {
        "should_run": True, "effective_action": "autonomous_replan_required",
        "selected_todo": {"todo_id": "todo_new_candidate"},
        "replan_action_packet": {"obligation_id": "replan-0000000000000001"},
        "interaction_contract": {
            "agent_channel": {"must_attempt": True, "delivery_allowed": False}, "cli_channel": {},
        },
    }
    with pytest.raises(ValueError, match="does not match the original replan receipt"):
        _attach_original_replan_settlement(
            decision, registry_path=tmp_path / "registry.json", runtime_root=tmp_path,
            goal_id="fixture-goal", agent_id="fixture-agent", turn_instance_id="original-turn",
            receipt_bound_todo_id="todo_original", goal_ref=None,
        )
    assert decision["selected_todo"] == {"todo_id": "todo_new_candidate"}
    assert decision["interaction_contract"]["cli_channel"] == {}


@pytest.mark.parametrize(
    "effective_action",
    ["autonomous_replan", "autonomous_replan_required", "successor_replan_required"],
)
def test_turn_plan_keeps_todoless_replan_for_controller(effective_action: str) -> None:
    envelope = _envelope(effective_action=effective_action)
    envelope["action"]["selected_todo"] = None
    payload = build_loopx_turn_plan(
        envelope, host="generic-cli", execution_mode="isolated-headless",
    )

    assert payload["ok"] is True
    assert payload["route"]["kind"] == "blocked"
    assert payload["route"]["would_invoke_host"] is False
    assert payload["session"]["action"] == "none"
    assert payload["transaction"]["status"] == "not_applicable"
    assert not any(payload["effects"].values())
    assert payload["turn_envelope"] == envelope


@pytest.mark.parametrize("hold", [None, "should_run", "must_attempt", "signature", "obligation", "business",
                                  "missing_binding", "identity", "turn"])
def test_signed_governance_can_run_while_normal_delivery_remains_withheld(hold):
    from loopx.control_plane.quota.settlement import build_turn_scoped_cli_settlement_plan
    obligation = "replan-" + "a" * 16
    settlement = build_turn_scoped_cli_settlement_plan(goal_id="fixture-goal", agent_id="codex-fixture",
        replan_obligation_id=obligation, turn_instance_id="fixture.replan", command_prefix="loopx",
        scoped_cli_args="", lifecycle_actor_args="").as_dict()
    decision = {"ok": True, "goal_id": "fixture-goal", "agent_id": "codex-fixture", "decision": "run",
        "should_run": hold != "should_run", "effective_action": "normal_run" if hold == "business" else "autonomous_replan_required",
        "replan_action_packet": {"schema_version": "replan_action_packet_v0", "decision": "replan_required", "obligation_id": obligation},
        "interaction_contract": {"schema_version": "loopx_interaction_contract_v0", "mode": "autonomous_replan",
            "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            "agent_channel": {"must_attempt": hold != "must_attempt", "delivery_allowed": False, "quiet_noop_allowed": False},
            "cli_channel": {"spend_after_validation": True, "settlement_plan": settlement}}}
    if hold == "missing_binding":
        del decision["interaction_contract"]["cli_channel"]["settlement_plan"]
    if hold == "identity":
        settlement["identity"]["agent_id"] = "different-agent"
    envelope = build_turn_envelope(decision)
    if hold == "signature":
        envelope["action_signature"]["matches"] = False
    if hold == "obligation":
        envelope["replan_action_packet"]["obligation_id"] = "replan-" + "b" * 16
    plan = build_loopx_turn_plan(envelope, host="codex-app-server", execution_mode="isolated-headless",
        session_scope="agent", turn_instance_id="different-turn" if hold == "turn" else "fixture.replan")
    assert plan["route"]["would_invoke_host"] is (hold is None)
    assert plan["route"]["selected_todo"] is None
    assert not any(plan["effects"].values())
    if hold is None:
        assert plan["route"]["kind"] == "replan_required"
        assert plan["transaction"]["settlement_plan"]["identity"]["replan_obligation_id"] == obligation


@pytest.mark.parametrize("invalid_signature", [False, True])
def test_turn_plan_without_todo_requires_signature_and_scoped_binding(
    invalid_signature: bool,
) -> None:
    envelope = _envelope(
        effective_action="autonomous_replan_required" if invalid_signature else "normal_run",
    )
    envelope["action"]["selected_todo"] = None
    if invalid_signature:
        envelope["action_signature"]["matches"] = False
    payload = build_loopx_turn_plan(
        envelope, host="generic-cli", execution_mode="isolated-headless",
    )

    assert payload["ok"] is (not invalid_signature)
    assert payload["route"]["kind"] == ("contract_error" if invalid_signature else "blocked")
    assert payload["route"]["would_invoke_host"] is False
    assert payload["route"]["host_invocation_allowed"] is False
    assert payload["session"]["action"] == "none"
    assert payload["transaction"]["status"] == "not_applicable"
    assert not any(payload["effects"].values())


def test_turn_plan_preserves_safe_bypass_when_user_action_is_visible() -> None:
    payload = build_loopx_turn_plan(
        _envelope(action_required=True),
        host="codex-cli",
        execution_mode="interactive-visible",
    )

    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value


@pytest.mark.parametrize(
    ("action_required", "quiet_noop_allowed", "expected"),
    [
        (True, False, LoopXTurnRoute.USER_ACTION_REQUIRED),
        (False, True, LoopXTurnRoute.WAIT),
        (False, False, LoopXTurnRoute.BLOCKED),
    ],
)
def test_turn_plan_projects_non_run_routes(
    action_required: bool,
    quiet_noop_allowed: bool,
    expected: LoopXTurnRoute,
) -> None:
    payload = build_loopx_turn_plan(
        _envelope(
            should_run=False,
            action_required=action_required,
            quiet_noop_allowed=quiet_noop_allowed,
        ),
        host="codex-cli",
        execution_mode="interactive-visible",
    )

    assert payload["route"]["kind"] == expected.value
    assert payload["route"]["would_invoke_host"] is False
    assert payload["session"]["action"] == "none"
    assert payload["transaction"]["status"] == "not_applicable"
    assert payload["transaction"]["phases"] == []


def test_turn_plan_fails_closed_on_action_signature_drift() -> None:
    envelope = _envelope()
    envelope["action_signature"] = {"matches": False}

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is False
    assert payload["route"]["kind"] == LoopXTurnRoute.CONTRACT_ERROR.value
    assert payload["route"]["would_invoke_host"] is False


def test_turn_plan_preserves_route_on_budget_warning() -> None:
    envelope = _envelope()
    envelope["compaction"] = {"within_budget": False}

    payload = _interactive_codex_plan(envelope)

    assert payload["ok"] is True
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert payload["turn_envelope"]["compaction"]["within_budget"] is False


def test_scheduler_followup_binding_preserves_turn_lineage(
    tmp_path: Path,
) -> None:
    payload = {
        "scheduler_hint": {
            "app_automation": {"ack_hint": {"cli_args": ["quota", "scheduler-ack-current"]}}
        }
    }

    bind_scheduler_followup_cli_routes(
        payload,
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        source="loopx_turn_plan",
    )

    ack_hint = payload["scheduler_hint"]["app_automation"]["ack_hint"]
    assert ack_hint["cli_args"][:2] == ["--registry", str(tmp_path / "registry.json")]
    assert ack_hint["route_binding"]["source"] == "loopx_turn_plan"


def _write_live_fixture(
    root: Path,
    *,
    todo_metadata_extra: str = "",
    todo_id: str = "todo_fixture0001",
    extra_agent_todo_lines: tuple[str, ...] = (),
    provider: str = "file",
    handoff_mode: str = "soft_claim",
) -> tuple[Path, Path, Path]:
    project = root / "project"
    runtime = root / "runtime"
    runtime.mkdir(parents=True)
    state = project / ".codex" / "goals" / "loopx-turn-fixture" / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    agent_todo_lines = [
        "- [ ] [P0] Advance one public fixture.",
        f"  <!-- loopx:todo todo_id={todo_id} status=open "
        "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture "
        "priority=P0"
        + (f" {todo_metadata_extra}" if todo_metadata_extra else "")
        + " -->",
        "",
    ]
    if extra_agent_todo_lines:
        agent_todo_lines.extend(extra_agent_todo_lines)
        agent_todo_lines.append("")
    state.write_text(
        "\n".join(
            [
                "---",
                "status: active",
                "updated_at: 2026-01-01T00:00:00+00:00",
                "---",
                "",
                "# LoopX Turn Fixture",
                "",
                "## Agent Todo",
                "",
                *agent_todo_lines,
            ]
        ),
        encoding="utf-8",
    )
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "loopx-turn-fixture",
                        "domain": "loopx-turn-public-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {
                            "kind": "fixture_v0",
                            "status": "connected-delivery",
                        },
                        "quota": {"compute": 1.0, "window_hours": 24},
                        "coordination": {
                            **({"handoff_mode": handoff_mode} if handoff_mode != "soft_claim" else {}),
                            "agent_model": "peer_v1",
                            "registered_agents": ["codex-fixture"],
                            "agent_profiles": {
                                "codex-fixture": {
                                    "schema_version": "agent_profile_v1",
                                    "profile_role": "fixture",
                                    "scope": "public qualification",
                                }
                            },
                            "write_scope": ["docs/**"],
                        },
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    parsed = parse_active_state_todos(
        state.read_text(encoding="utf-8"),
        item_limit=None,
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="loopx-turn-fixture",
        handoff_mode=handoff_mode,
        todos=parsed["agent_todos"]["items"],
    )
    initialize_canonical_authority(
        runtime,
        "loopx-turn-fixture",
        projection,
        state_path=state,
        provider=provider,
    )
    return project, runtime, registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_dsh_plan_and_launch_keep_both_session_transports(tmp_path, monkeypatch, provider):
    from types import SimpleNamespace

    from loopx.cli_commands import turn_dsh_host
    from loopx.control_plane.turn_driver.codex_sessions import (
        _session_path,
        _store_codex_cli_session,
        load_codex_cli_session,
    )
    from loopx.hosts.dsh import session_profile

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    lineage = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    argv = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", lineage["goal_id"], "--agent-id", lineage["agent_id"],
        "--host", "dsh", "--execution-mode", "isolated-headless", "--include-transaction-detail",
    ]

    def session_action(*context_flags):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert cli_main([*argv, *context_flags]) == 0
        plan = json.loads(output.getvalue())
        assert plan["effects"]["host_invoked"] is False
        assert plan["host"]["kind"] == "dsh"
        assert set(plan["host"]["supported_capabilities"]) == {
            "local_file_pointer_read", "session_identity_binding",
        }
        return plan["session"]["action"]

    assert session_action() == "start_new"
    _store_codex_cli_session(runtime, lineage=lineage, host="dsh", session_id="operation-session",
                             operation_profile_digest="a" * 64)
    operation_path = _session_path(runtime, lineage)
    original_operation = operation_path.read_bytes()
    assert session_action() == "start_new"
    monkeypatch.setattr(session_profile, "version", lambda _distribution: "0.2.3a3")
    monkeypatch.setitem(sys.modules, "deepseek_harness",
                        SimpleNamespace(DeepSeekHarness=SimpleNamespace(resume_session=lambda _id: None)))
    request = {"work_contract": {}, "session": {"action": "start_new", "context_policy": {"mode": "resume"}}}
    profile = {
        "provider": "deepseek-official", "model": "fixture-model", "reasoning_effort": "high",
        "max_tokens": 16384, "workspace": project, "session_root": tmp_path / "dsh-home", "env": {},
        "session_id": "ordinary-session",
    }
    created = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, profile)
    assert created is not None and created.store_created is not None
    created.store_created("native-assigned-session")

    assert session_action() == "resume"
    request["session"]["action"] = "resume"
    restored = turn_dsh_host._prepare_dsh_session(runtime, None, request, lineage, profile)
    assert restored is not None and restored.session_id == "native-assigned-session"
    assert restored.confirm_resume is not None
    restored.confirm_resume()
    ordinary_path = _session_path(runtime, lineage, session_file=turn_dsh_host.DSH_SDK_SESSION_FILE)
    ordinary_path.unlink()
    with pytest.raises(turn_dsh_host.BuiltInHostError, match="dsh_session_binding_changed"):
        restored.confirm_resume()
    assert session_action("--iteration-context", "fresh") == "start_new"
    assert operation_path.read_bytes() == original_operation
    assert load_codex_cli_session(runtime, lineage=lineage, host="dsh")["session_id"] == "operation-session"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_receipt_only_original_turn_keeps_its_quota_recovery_route(tmp_path, provider):
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    location = {"registry_path": registry, "runtime_root": runtime, "cwd": project}
    scope = ("--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture")
    guard = ("quota", "should-run", "--codex-app", "--context-delivery", "off", *scope)
    prior = "original-app-heartbeat"
    code, admitted = run_json_cli_result(
        *guard, "--turn-instance-id", prior, "--decision-output-dir", str(tmp_path / "capture"), **location,
    )
    assert code == 0 and admitted["should_run"] is True
    journal_dir = runtime / "goals" / "loopx-turn-fixture" / "turns"
    assert not list(journal_dir.glob("*.json"))

    host_started = tmp_path / "unexpected-host-start"
    codex = tmp_path / "codex"
    codex.write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\n"
        f"Path({str(host_started)!r}).touch()\nraise SystemExit(2)\n"
    )
    codex.chmod(0o700)
    execute = ("turn", "run-once", "--host", "codex-cli", *scope,
               "--project", str(project), "--codex-bin", str(codex), "--no-global-sync", "--execute")
    code, blocked = run_json_cli_result(*execute, "--turn-instance-id", prior, **location)
    assert code == 1
    assert not host_started.exists()
    assert blocked["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == prior
    assert blocked["effects"] == dict.fromkeys(("host_invoked", "state_written", "scheduler_acknowledged", "quota_spent"), False)
    assert "resume_turn_instance_id" not in blocked and "resume_turn_key" not in blocked
    assert "--resume-turn-instance-id" not in render_loopx_turn_execution_markdown(blocked)

    code, planned = run_json_cli_result(
        "turn", "plan", "--host", "generic-cli", "--execution-mode", "isolated-headless",
        *scope, "--turn-instance-id", prior, **location,
    )
    assert code == 0
    assert planned["route"]["effective_action"] == "unsettled_host_turn_recovery"
    assert planned["route"]["would_invoke_host"] is False

    command = next(action for action in blocked["next_cli_actions"] if f"--turn-instance-id {prior}" in action)
    argv = shlex.split(command)
    assert argv[0] == "loopx" and "quota should-run" in command
    args = argv[argv.index("quota"):]
    code, reentry = run_json_cli_result(*args, **location)
    assert code == 0 and reentry["selected_todo"]["todo_id"] == admitted["selected_todo"]["todo_id"]
    assert not list(journal_dir.glob("*.json"))


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("outcome", ["unknown-outcome", "typed-stop", "stale-plan", "earlier-observation"])
def test_dsh_dispatch_closeout_bounds_fresh_work(tmp_path, monkeypatch, provider, outcome):
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-test-credential")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:1")
    interrupted = outcome != "typed-stop"
    submissions = []

    from loopx.control_plane.turn_driver import host_binding
    from loopx.hosts.dsh import turn_host_adapter

    class FixtureOarClient:
        def open_session(self, params):
            return {"session_key": "fixture-session", "native_session_id": "fixture-native"}

        def prompt_stream(self, payload, *, timeout):
            assert payload["sessionKey"] == "fixture-session"
            submissions.append(payload["input"])
            if interrupted:
                raise KeyboardInterrupt
            return {
                "outcome": {"kind": "completed"},
                "text": json.dumps({
                    "result_kind": "iteration_failed",
                    "classification": "fixture_iteration_failed",
                    "summary": "The fixture iteration did not complete.",
                    "next_action": "Await a new controller decision.",
                }),
            }

        def close_session(self, session_key):
            assert session_key == "fixture-session"

    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda _probe=None: True)
    monkeypatch.setattr(turn_host_adapter, "default_oar_client", FixtureOarClient)
    cli = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    lineage = ["--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture"]
    host = [*lineage, "--host", "dsh", "--iteration-context", "fresh"]
    execute = ["turn", "run-once", *host, "--project", str(project), "--no-global-sync", "--execute"]

    def observe(*args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cli_main([*cli, *args])
        return json.loads(output.getvalue())

    def interrupt_original():
        with pytest.raises(KeyboardInterrupt):
            pytest.fail(str(observe(*execute, "--turn-instance-id", "original-dsh-turn")))

    fresh = ["--turn-instance-id", "fresh-dsh-turn"]
    if outcome == "earlier-observation":
        from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path

        goal = "loopx-turn-fixture"
        append_rollout_event(rollout_event_log_path(runtime, goal), build_rollout_event(
            goal_id=goal, agent_id="codex-fixture", event_kind="quota_should_run",
            run_id="fresh-dsh-turn", status="observed", summary="Earlier decision observation",
            details={"turn_instance_id": "fresh-dsh-turn"},
        ))
    if outcome in ("stale-plan", "earlier-observation"):
        execute_plan = turn_run_once_command.run_loopx_turn_once

        def execute_after_prior_dispatch(plan, **kwargs):
            assert plan["route"]["would_invoke_host"] is True
            monkeypatch.setattr(turn_run_once_command, "run_loopx_turn_once", execute_plan)
            interrupt_original()
            return execute_plan(plan, **kwargs)

        monkeypatch.setattr(turn_run_once_command, "run_loopx_turn_once", execute_after_prior_dispatch)
        try:
            stale = observe(*execute, *fresh)
        except KeyboardInterrupt:
            pytest.fail(f"Stale plan submitted a second prompt, with {len(submissions)} total submissions")
        assert stale.get("error_code") == "goal_launch_not_allowed", stale
        assert stale["effects"]["host_invoked"] is False and stale["effects"]["quota_spent"] is False, stale
        assert "resume_turn_key" not in stale and "journal_ref" not in stale, stale
        assert stale["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == "original-dsh-turn", stale
        assert stale["resume_turn_instance_id"] == "original-dsh-turn", stale
        assert "--resume-turn-instance-id original-dsh-turn" in render_loopx_turn_execution_markdown(stale)
        resumed = observe(*execute, "--resume-turn-instance-id", stale["resume_turn_instance_id"])
        assert resumed["recovery_decision"]["reason"] == "host_outcome_unknown", resumed
        assert resumed["recovery_decision"]["reinvoke_host"] is False, resumed
        assert resumed["resume_turn_key"] == _turn_journal(runtime)["turn_key"]
        assert len(submissions) == 1
    elif interrupted:
        interrupt_original()
    else:
        stopped = observe(*execute, "--turn-instance-id", "original-dsh-turn")
        assert stopped["status"] == "stopped" and stopped["effects"]["quota_spent"] is False
    original = _turn_journal(runtime)
    assert original["status"] == ("in_progress" if interrupted else "stopped")
    assert original["host_attempt_count"] == 1

    plan = observe("turn", "plan", *host, "--include-transaction-detail", *fresh)
    assert plan["route"]["would_invoke_host"] is not interrupted
    quota = observe("quota", "should-run", "--codex-app", "--context-delivery", "off", *lineage, *fresh)
    if interrupted:
        assert quota.get("unsettled_host_turn_recovery", {}).get("prior_turn_instance_id") == "original-dsh-turn", quota
        blocked = observe(*execute, "--turn-instance-id", "blocked-dsh-turn")
        assert blocked["resume_turn_instance_id"] == "original-dsh-turn", blocked
        assert "resume_turn_key" not in blocked and "journal_ref" not in blocked, blocked
        assert blocked["effects"]["host_invoked"] is False and blocked["effects"]["quota_spent"] is False, blocked
        execution = observe(*execute, "--todo-id", "todo_fixture0001", "--turn-instance-id", "independent-dsh-turn")
        assert execution["effects"]["host_invoked"] is False
        assert execution["effects"]["quota_spent"] is False
    else:
        assert quota.get("effective_action") == "normal_run", quota
    assert len(submissions) == 1
    assert _turn_journal(runtime) == original
    if outcome == "unknown-outcome":
        (journal_path,) = (runtime / "goals" / "loopx-turn-fixture" / "turns").glob("*.json")
        journal_path.unlink()
        unresolved = observe(*execute, "--turn-instance-id", "missing-journal")
        assert unresolved["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == "original-dsh-turn"
        assert "resume_turn_instance_id" not in unresolved
        assert any("--turn-instance-id original-dsh-turn" in action for action in unresolved["next_cli_actions"])
        assert unresolved["effects"]["host_invoked"] is False and unresolved["effects"]["quota_spent"] is False
        assert len(submissions) == 1


def _link_fixture_goal_source(tmp_path: Path, source_registry: Path) -> tuple[Path, Path]:
    shared_runtime = tmp_path / "shared"
    shared_runtime.mkdir()
    shared_registry = shared_runtime / "registry.global.json"
    source = json.loads(source_registry.read_text())
    linked = {
        **source,
        "registry_role": "global-local",
        "common_runtime_root": str(shared_runtime),
        "goals": [{**source["goals"][0], "source_registry": str(source_registry)}],
    }
    shared_registry.write_text(json.dumps(linked))
    return shared_runtime, shared_registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_linked_turn_plan_observes_stop_from_source(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    _, _, source_registry = _write_live_fixture(tmp_path, provider=provider)
    shared_runtime, shared_registry = _link_fixture_goal_source(tmp_path, source_registry)
    goal_id = "loopx-turn-fixture"
    stopped_code, stopped = run_json_cli_result(
        "goal-lifecycle", "--goal-id", goal_id, "--operation", "stop",
        "--actor-kind", "owner", "--reason", "Fixture owner stopped the source Goal.",
        "--execute", registry_path=source_registry,
    )
    assert stopped_code == 0 and stopped["ok"], stopped
    plan = ("turn", "plan", "--host", "codex-cli", "--goal-id", goal_id,
            "--agent-id", "codex-fixture", "--turn-instance-id", "linked-source-stop",
            "--include-transaction-detail")
    source_code, source = run_json_cli_result(*plan, registry_path=source_registry)
    linked_code, linked = run_json_cli_result(*plan, registry_path=shared_registry)
    assert source_code == linked_code == 0
    assert source["route"]["effective_action"] == linked["route"]["effective_action"] == "quota_skip"
    assert source["route"]["would_invoke_host"] is linked["route"]["would_invoke_host"] is False
    assert source["effects"]["state_written"] is linked["effects"]["state_written"] is False

    override_code, overridden = run_json_cli_result(
        *plan, registry_path=shared_registry, runtime_root=shared_runtime,
    )
    assert override_code == 1 and "Canonical authority is required" in overridden["error"]
    projection = json.loads(shared_registry.read_text())
    projection["goals"][0]["source_registry"] = str(tmp_path / "missing-registry.json")
    shared_registry.write_text(json.dumps(projection))
    unavailable_code, unavailable = run_json_cli_result(*plan, registry_path=shared_registry)
    assert unavailable_code == 1 and "source_registry is unavailable" in unavailable["error"]
    assert unavailable["effects"]["state_written"] is False
    override_missing_code, overridden_with_missing_source = run_json_cli_result(
        *plan, registry_path=shared_registry, runtime_root=shared_runtime,
    )
    assert override_missing_code == override_code
    assert overridden_with_missing_source["error"] == overridden["error"]
    assert not (shared_runtime / "goals" / goal_id).exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_linked_quota_guard_and_receipt_share_source_authority(tmp_path, monkeypatch, provider):
    from loopx.rollout_event_log import rollout_event_log_path

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    _, source_runtime, source_registry = _write_live_fixture(tmp_path, provider=provider)
    shared_runtime, shared_registry = _link_fixture_goal_source(tmp_path, source_registry)
    goal_id = "loopx-turn-fixture"
    binding = ("--goal-id", goal_id, "--agent-id", "codex-fixture",
               "--turn-instance-id", "linked-source-admission")
    guard = ("quota", "should-run", *binding, "--codex-app", "--context-delivery", "off")

    code, admitted = run_json_cli_result(*guard, registry_path=shared_registry)
    assert code == 0 and admitted["should_run"], admitted
    assert admitted["selected_todo"]["todo_id"] == "todo_fixture0001"
    assert admitted["heartbeat_receipt"]["status"] == "committed"
    receipt = ("quota", "receipt", *binding)
    source_code, original = run_json_cli_result(*receipt, registry_path=source_registry)
    linked_code, readback = run_json_cli_result(*receipt, registry_path=shared_registry)
    assert source_code == linked_code == 0
    assert readback == original and original["heartbeat_receipt"] == admitted["heartbeat_receipt"]
    replay_code, replay = run_json_cli_result(*guard, registry_path=source_registry)
    assert replay_code == 0 and replay["heartbeat_receipt"]["status"] == "replayed", replay

    override_code, overridden = run_json_cli_result(
        *receipt, registry_path=shared_registry, runtime_root=shared_runtime,
    )
    assert override_code == 0 and overridden["heartbeat_receipt"] is None
    assert not (shared_runtime / "goals" / goal_id).exists()

    source_index = rollout_event_log_path(source_runtime, goal_id)
    original_index = source_index.read_bytes() if source_index.exists() else None
    linked = json.loads(shared_registry.read_text())
    linked["goals"][0]["source_registry"] = str(tmp_path / "missing-registry.json")
    shared_registry.write_text(json.dumps(linked))
    missing_code, missing = run_json_cli_result(*guard, registry_path=shared_registry)
    assert missing_code == 1 and not missing["should_run"] and "source_registry" in missing["reason"], missing
    missing_code, missing = run_json_cli_result(*receipt, registry_path=shared_registry)
    assert missing_code == 1 and missing["schema_version"] == original["schema_version"]
    assert "source_registry" in missing["error"], missing

    quota_command = [sys.executable, "-m", "loopx.cli", "--registry", str(shared_registry), "--format", "json", "quota"]
    for limit in (256, 384, 512):
        missing_binding = (*binding[:-1], f"linked-source-missing-{limit}")
        bounded = subprocess.run(
            [*quota_command, "should-run", *missing_binding, "--codex-app", "--context-delivery", "auto",
             "--max-page-output-bytes", str(limit)],
            capture_output=True,
            timeout=45,
        )
        assert bounded.returncode == 1, bounded.stderr
        assert 0 < len(bounded.stdout) <= limit
        failure = json.loads(bounded.stdout)
        assert failure["ok"] is False and failure["error_code"] == "QUOTA_VALIDATION_FAILED"
        assert "source_registry" in failure["reason"] or "no guard was run." in failure["reason"]
        source_code, absent = run_json_cli_result("quota", "receipt", *missing_binding, registry_path=source_registry)
        assert source_code == 0 and absent["heartbeat_receipt"] is None

    spend_binding = (*binding[:-1], "linked-source-missing-spend")
    spend = subprocess.run(
        [*quota_command, "spend-slot", *spend_binding, "--execute", "--max-page-output-bytes", "256"],
        capture_output=True,
        timeout=45,
    )
    assert spend.returncode == 1 and 0 < len(spend.stdout) <= 256, spend.stderr
    failed_spend = json.loads(spend.stdout)
    assert failed_spend["ok"] is False and failed_spend["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert "source_registry" in failed_spend["reason"]
    source_code, absent = run_json_cli_result("quota", "receipt", *spend_binding, registry_path=source_registry)
    assert source_code == 0 and absent["heartbeat_receipt"] is None
    assert (source_index.read_bytes() if source_index.exists() else None) == original_index
    assert not (shared_runtime / "goals" / goal_id).exists()


def test_quota_cli_projects_outer_controller_without_codex_app_action(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                "should-run",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--host-surface",
                "generic_cli",
                "--scheduler-owner",
                "outer_controller",
                "--execution-mode",
                "isolated_headless",
            ]
        )

    payload = read_cli_policy_payload(output.getvalue(), returncode=exit_code)
    hint = payload["scheduler_hint"]
    assert exit_code == 0, payload
    assert hint["execution_context"]["codex_app_applicability"] == "not_applicable"
    assert hint["app_automation"]["applicability"] == "not_applicable"
    assert "stateful_backoff" not in hint["app_automation"]
    assert hint["execution_phase"]["scheduler_owner"] == "outer_controller"
    assert hint["execution_phase"]["completed"] is True
    assert hint["execution_phase"]["apply_needed"] is False
    assert hint["execution_phase"]["ack_needed"] is False


def test_quota_cli_without_scheduler_context_fails_closed(tmp_path: Path) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                "should-run",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
            ]
        )

    payload = read_cli_policy_payload(output.getvalue(), returncode=exit_code)
    hint = payload["scheduler_hint"]
    assert exit_code == 0, payload
    assert hint["action"] == "repair_scheduler_execution_context"
    assert hint["execution_context"]["valid"] is False
    assert hint["app_automation"]["applicability"] == "blocked_invalid_context"


@pytest.mark.parametrize("context_delivery", ["off", "on"])
@pytest.mark.parametrize(
    "profile_args",
    (
        ["--runtime-profile", "codex_app_heartbeat"],
        ["--codex-app"],
    ),
)
def test_quota_cli_codex_app_profile_is_explicit_and_applicable(
    tmp_path: Path,
    profile_args: list[str],
    context_delivery: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    from tests.control_plane.codex_checkpoint_fixture import reference_metadata_oracle
    from loopx.control_plane.turn_driver.codex_context import codex_context_hook

    monkeypatch.setenv("CODEX_THREAD_ID", "profile-fixture")
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    project, runtime, registry = _write_live_fixture(tmp_path)
    state = project / ".codex/goals/loopx-turn-fixture/ACTIVE_GOAL_STATE.md"
    original = state.read_bytes()

    def invoke(arguments: list[str]) -> tuple[int, dict[str, Any]]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main(
                ["--registry", str(registry), "--runtime-root", str(runtime),
                 "--format", "json", *arguments]
            )
        return code, json.loads(output.getvalue())

    native_args = []
    if context_delivery == "on":
        context, captures = tmp_path / "context", tmp_path / "captures"
        context.mkdir(mode=0o700)
        captures.mkdir(mode=0o700)
        codex_context_hook(str(context), {
            "session_id": "profile-fixture", "cwd": str(project),
            "hook_event_name": "SessionStart", "source": "startup",
        })
        native_args = ["--codex-context-dir", str(context),
                       "--decision-output-root", str(captures)]

    exit_code, payload = invoke([
        "quota", "should-run", "--goal-id", "loopx-turn-fixture",
        "--agent-id", "codex-fixture", "--turn-instance-id", "profile-turn",
        "--context-delivery", context_delivery, *profile_args, *native_args,
    ])
    assert exit_code == 0 and payload["ok"], payload
    ledger = runtime / "goals/loopx-turn-fixture/rollout-event-log.jsonl"
    recorded = ledger.read_bytes()
    admissions = [event for line in recorded.splitlines()
                  if (event := json.loads(line))["event_kind"] == "quota_should_run"
                  and event.get("run_id") == "profile-turn"]
    assert len(admissions) == 1
    if context_delivery == "on":
        assert payload["mode"] == "full"
        command, observed = payload["recovery"]["command"], b""
        recovery = reference_metadata_oracle(payload)["recovery"]
        while True:
            reader = subprocess.run(shlex.split(command), capture_output=True, text=True, timeout=60)
            assert reader.returncode == 0, reader.stderr
            page = json.loads(reader.stdout)
            assert page["ok"] and page["offset"] == len(observed)
            observed += page["content"].encode("utf-8")
            if page["eof"]:
                assert len(observed) == page["total_bytes"]
                break
            command = page["next_command"]
        assert hashlib.sha256(observed).hexdigest() == recovery["sha256"]
        payload = json.loads(observed)
        assert payload["heartbeat_receipt"]["turn_instance_id"] == "profile-turn"
    else:
        assert "recovery" not in payload
    assert ledger.read_bytes() == recorded
    assert state.read_bytes() == original
    runs = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
    if runs.exists():
        assert not any(
            json.loads(line).get("classification") == "quota_slot_spent"
            for line in runs.read_text().splitlines()
        )
    hint = payload["scheduler_hint"]
    assert "execution_context" not in hint
    assert "execution_phase" not in hint
    assert hint["app_automation"]["applicability"] == "applicable"
    assert "stateful_backoff" in hint["app_automation"]


def test_quota_cli_short_context_flags_preserve_all_typed_fields(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "quota",
                "should-run",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "-H",
                "generic_cli",
                "-O",
                "agent_cli_loop",
                "-M",
                "interactive",
            ]
        )

    payload = read_cli_policy_payload(output.getvalue(), returncode=exit_code)
    context = payload["scheduler_hint"]["execution_context"]
    assert exit_code == 0, payload
    assert context["host_surface"] == "generic_cli"
    assert context["scheduler_owner"] == "agent_cli_loop"
    assert context["execution_mode"] == "interactive"
    assert context["codex_app_applicability"] == "not_applicable"


def test_heartbeat_cli_codex_app_alias_reaches_generated_quota_guard(
    tmp_path: Path,
) -> None:
    _, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "heartbeat-prompt",
                "--thin",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--codex-app",
            ]
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["schema_version"] == "heartbeat_agent_input_v1"
    assert "runtime_profile" not in payload
    assert "quota_guard_command" not in payload
    assert "--codex-app" in payload["task_body"]


def test_turn_cli_consumes_live_state_without_writes(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    before = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "plan",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--include-transaction-detail",
            ]
        )

    payload = json.loads(output.getvalue())
    after = sorted(path.relative_to(tmp_path) for path in tmp_path.rglob("*"))
    assert exit_code == 0
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    assert payload["session"]["action"] == "start_new"
    assert "settlement_plan" not in payload["transaction"]
    assert payload["schema_version"] == "loopx_turn_plan_v1" and "turn_envelope" not in payload
    from loopx.control_plane.turn_driver.driver import turn_host_lineage

    assert turn_host_lineage(payload) == {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture",
                                       "todo_id": "todo_fixture0001"}
    assert payload["effects"]["state_written"] is False
    assert before == after


@pytest.mark.parametrize(
    ("configured_host", "selected_host", "execution_mode"),
    [
        ("dsh", "claude-code", "interactive-visible"),
        ("dsh", "codex-cli", "interactive-visible"),
        ("codex-cli", "dsh", "isolated-headless"),
        ("codex-cli", "generic-cli", "isolated-headless"),
    ],
)
def test_turn_plan_defaults_follow_selected_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    configured_host: str, selected_host: str, execution_mode: str,
) -> None:
    monkeypatch.setenv("LOOPX_TURN_HOST", configured_host)
    _, runtime, registry = _write_live_fixture(tmp_path)
    code = cli_main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", selected_host, "--include-transaction-detail",
    ])
    plan = json.loads(capsys.readouterr().out)
    assert code == 0, plan
    assert plan["host"]["kind"] == selected_host
    assert plan["host"]["execution_mode"] == execution_mode
    assert not any(plan["effects"].values())


@pytest.mark.parametrize("command", ["plan", "run-once"])
def test_turn_cli_guides_unsupported_headless_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    monkeypatch.setenv("LOOPX_TURN_HOST", "claude-code")
    project, runtime, registry = _write_live_fixture(tmp_path)
    tail = (["--host", "claude-code", "--include-transaction-detail"] if command == "plan"
            else ["--project", str(project)])
    code = cli_main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", command, "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--execution-mode", "isolated-headless", *tail,
    ])
    refused = json.loads(capsys.readouterr().out)
    assert code == 1 and refused["ok"] is False
    assert "--host generic-cli" in refused["error"]
    assert "--host-adapter-command-json" in refused["error"]
    assert not any(refused["effects"].values())


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("transaction_detail", [False, True])
def test_turn_cli_inspection_cannot_become_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    transaction_detail: bool,
) -> None:
    from loopx.cli_commands import turn

    _, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    original_plans: list[dict[str, Any]] = []
    real_plan = turn.build_loopx_turn_plan
    compose = turn.compose_turn_decision

    def with_future_observation(source, **kwargs):
        return compose({**source, "future_fixture_observation": {
            "text": 'Complete unknown data: 保留 "quoted" text\nand the final line.',
            "numbers": [1.0, -0.0, 2**60 + 1],
        }}, **kwargs)

    def retain_executor_plan(*args: Any, **kwargs: Any) -> dict[str, Any]:
        planned = real_plan(*args, **kwargs)
        # Preserve the actual executor input independently of CLI formatting.
        original_plans.append(json.loads(json.dumps(planned)))
        return planned

    monkeypatch.setattr(turn, "build_loopx_turn_plan", retain_executor_plan)
    monkeypatch.setattr(turn, "compose_turn_decision", with_future_observation)
    output = io.StringIO()
    args = ["--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "turn", "plan", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture"]
    if transaction_detail:
        args.append("--include-transaction-detail")
    with contextlib.redirect_stdout(output):
        code = cli_main(args)
    inspection = json.loads(output.getvalue())
    assert code == 0, inspection
    assert inspection["route"] == original_plans[0]["route"]
    assert inspection["schema_version"] == "loopx_turn_plan_v1" and "turn_envelope" not in inspection
    recovered = inspection["work_contract"]
    if not transaction_detail and recovered.get("schema_version") != "loopx_turn_envelope_v1":
        from tests.control_plane.cli_output_fixture import read_pinned_cli_body

        body, _, _ = read_pinned_cli_body(inspection["detail_ref"]["command"])
        recovered = json.loads(body)
        assert "future_fixture_observation" not in inspection["work_contract"]
    if not transaction_detail:
        assert "supported_capabilities" not in inspection["host"]
    assert json.dumps(recovered, sort_keys=True) == json.dumps(
        original_plans[0]["work_contract"], sort_keys=True)
    assert recovered["future_fixture_observation"]["numbers"][-1] == 2**60 + 1
    if transaction_detail:
        # Explicit detail retains transport metadata, never a second source.
        detailed = build_loopx_turn_host_request(inspection)
        assert detailed["work_contract"] == original_plans[0]["work_contract"]
    else:
        # Even restoring valid transaction detail cannot promote inspection.
        inspection["transaction"] = original_plans[0]["transaction"]
        inspection["session"] = original_plans[0]["session"]
        with pytest.raises(ValueError, match="CLI inspection"):
            build_loopx_turn_host_request(inspection)
        # Reading the exact complete source grants no execution authority.
        inspection["work_contract"] = recovered
        with pytest.raises(ValueError, match="CLI inspection"):
            build_loopx_turn_host_request(inspection)
    request = build_loopx_turn_host_request(original_plans[0])
    assert request["work_contract"]["schema_version"] == "loopx_turn_envelope_v1"
    assert request["work_contract"] == original_plans[0]["work_contract"]


def _run_fixture_turn_plan(registry, runtime):
    return cli_main(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
        ]
    )


def test_turn_cli_resolves_its_decision_through_the_shared_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``turn`` must not re-inline the chain it shares with the managed step.

    A private copy inside ``loopx/cli_commands/turn.py`` is not a formatting
    problem: adding one decision input to the shared owner would then move only
    one subcommand, and ``run-once`` and ``managed-step`` would disagree about
    what the current Turn should do. Reading the live status through the shared
    owner is the fact that identifies a private copy.
    """

    from loopx.cli_commands import turn_decision

    project, runtime, registry = _write_live_fixture(tmp_path)
    status_reads: list[dict[str, Any]] = []
    real_collect_status = turn_decision.collect_status

    def recording_collect_status(*args: Any, **kwargs: Any) -> dict[str, Any]:
        status_reads.append(dict(kwargs))
        return real_collect_status(*args, **kwargs)

    monkeypatch.setattr(turn_decision, "collect_status", recording_collect_status)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = _run_fixture_turn_plan(registry, runtime)

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    source = payload["work_contract"]
    if source.get("schema_version") != "loopx_turn_envelope_v1":
        from tests.control_plane.cli_output_fixture import read_pinned_cli_body

        body, _, _ = read_pinned_cli_body(payload["detail_ref"]["command"])
        source = json.loads(body)
    assert source["schema_version"] == "loopx_turn_envelope_v1"
    assert "turn_envelope" not in payload
    assert len(status_reads) == 1, (
        "`turn` must read its live status through the shared Turn decision "
        "owner so run-once and managed-step cannot drift; shared-owner status "
        f"reads: {len(status_reads)}"
    )


@pytest.mark.parametrize("provider", ("file", "sqlite"))
def test_turn_cli_projects_explicit_fresh_iteration_context(
    tmp_path: Path, provider: str,
) -> None:
    _, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    # Use the CLI entrypoint in a fresh process. In-process
    # callers and test collection may already have selected these providers.
    process = subprocess.run(
        [
            sys.executable, "-c", "\n".join((
                "import sys",
                "from loopx.entrypoint import main",
                "status = main(sys.argv[1:])",
                "unselected = {'loopx.capabilities.semantic_preference.contract',",
                "              'loopx.capabilities.semantic_preference.reward_memory'}",
                "assert not unselected & sys.modules.keys(), unselected & sys.modules.keys()",
                "raise SystemExit(status)",
            )),
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "--format", "json",
            "turn", "plan",
            "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture",
            "--iteration-context", "fresh",
            "--include-transaction-detail",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert process.returncode == 0, process.stdout + process.stderr
    payload = json.loads(process.stdout)
    assert payload["session"]["action"] == "start_new"
    assert payload["session"]["context_policy"] == {
        "schema_version": "loopx_iteration_context_policy_v0",
        "mode": "fresh",
        "scope": "iteration",
        "binding_scope": "agent",
    }


def test_turn_cli_binds_advisory_primary_without_hiding_portfolio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        turn_run_once_command,
        "execute_turn_run_once",
        lambda *_args, **_kwargs: pytest.fail(
            "turn plan must not call the run-once execution owner"
        ),
    )
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="successor_todo_ids=todo_fixture0002",
        extra_agent_todo_lines=(
            "- [ ] [P2] Continue the public fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task priority=P2 -->",
        ),
    )
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = _run_fixture_turn_plan(registry, runtime)

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["route"]["kind"] == LoopXTurnRoute.READY_FOR_HOST.value
    source = payload["work_contract"]
    assert source["interaction_contract"]["agent_channel"]["delivery_allowed"] is True
    assert source["selected_todo"]["selected_by"] == (
        "turn_controller_advisory_primary"
    )
    portfolio = source["action_portfolio"]
    assert portfolio["schema_version"] == "quota_action_portfolio_v2"
    assert portfolio["primary"]["todo_id"] == "todo_fixture0001"
    assert portfolio["selection_policy"]["requires_explicit_turn_binding"] is True
    assert source["interaction_contract"]["cli_channel"].get("selection_required") is None


@pytest.mark.parametrize("selection", [None, "todo_fixture0002", "todo_missing"])
def test_turn_cli_explicit_todo_keeps_default_and_never_falls_back(tmp_path, selection):
    project, runtime, registry = _write_live_fixture(tmp_path, extra_agent_todo_lines=(
        "- [ ] [P2] Check the second public fixture.",
        "  <!-- loopx:todo todo_id=todo_fixture0002 status=open task_class=advancement_task "
        "action_kind=fixture claimed_by=codex-fixture priority=P2 -->",
    ))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                         "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                          *(["--todo-id", selection] if selection else [])])
    result = json.loads(output.getvalue())
    if selection == "todo_missing":
        assert code == 1
        assert "no alternate task" in result["error"]
    else:
        assert code == 0, result
        selected = result["work_contract"]["selected_todo"]
        assert selected["todo_id"] == (selection or "todo_fixture0001")
        assert selected["selected_by"] == ("turn_explicit_todo" if selection else "turn_controller_advisory_primary")


@pytest.mark.parametrize("extra", [
    ["--resume-turn-key", "sha256:fixture"],
    ["--resume-goal-id", "loopx-turn-fixture", "--resume-agent-id", "codex-fixture",
     "--resume-todo-id", "todo_fixture0001"],
])
def test_turn_explicit_selection_cannot_retarget_resumption(tmp_path, extra):
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                         "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                         "--project", str(project),  "--todo-id", "todo_fixture0002", *extra])
    assert code == 1
    assert "cannot retarget" in json.loads(output.getvalue())["error"]


@pytest.mark.parametrize("status,claim", [("done", "codex-fixture"), ("open", "other-agent")])
def test_explicit_turn_todo_does_not_bypass_completion_or_actor_scope(tmp_path, status, claim):
    project, runtime, registry = _write_live_fixture(tmp_path, extra_agent_todo_lines=(
        f"- [{'x' if status == 'done' else ' '}] [P2] Scoped second fixture.",
        f"  <!-- loopx:todo todo_id=todo_fixture0002 status={status} task_class=advancement_task "
        f"action_kind=fixture claimed_by={claim} priority=P2 -->",
    ))
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                         "turn", "plan", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                          "--todo-id", "todo_fixture0002"])
    result = json.loads(output.getvalue())
    assert code == 1, result
    assert "no alternate task" in result["error"]


def test_turn_cli_omits_transaction_detail_by_default(tmp_path: Path) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = _run_fixture_turn_plan(registry, runtime)

    payload = json.loads(output.getvalue())
    assert exit_code == 0
    assert "session" not in payload
    assert "transaction" not in payload
    assert "opaque_session_handle_omitted" not in payload["boundary"]


def test_turn_cli_requires_complete_resume_identity(tmp_path: Path) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "plan",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--resume-goal-id",
                "loopx-turn-fixture",
            ]
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 1
    assert payload["ok"] is False
    assert "requires --resume-goal-id" in payload["error"]


@pytest.mark.parametrize("checkpoint_fault", [None, "writeback", "quota_spend"])
def test_turn_run_once_cli_commits_distinct_host_guidance_without_task_step_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checkpoint_fault: str | None,
) -> None:
    from loopx.control_plane.turn_driver import executor

    persist = executor._write_journal
    interrupted = False

    def interrupt_checkpoint(path, journal):
        nonlocal interrupted
        if checkpoint_fault and not interrupted and checkpoint_fault in journal:
            interrupted = True
            raise RuntimeError("injected interruption before provider checkpoint")
        persist(path, journal)

    monkeypatch.setattr(executor, "_write_journal", interrupt_checkpoint)
    project, runtime, registry = _write_live_fixture(tmp_path)
    policy_output = io.StringIO()
    with contextlib.redirect_stdout(policy_output):
        policy_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "automation-cadence",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--min-interval-minutes",
                "1440",
                "--expected-revision",
                "0",
                "--owner-reference",
                "fixture-owner",
                "--execute",
            ]
        )
    assert policy_code == 0, policy_output.getvalue()
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script = """
import json
import pathlib
import sys
request = json.load(sys.stdin)
pathlib.Path("fixture-artifact.txt").write_text("validated", encoding="utf-8")
json.dump({
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "fixture_progress",
    "recommended_action": "Continue the public fixture",
    "next_action": "Run the next public fixture check",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": "One public fixture advanced."
}, sys.stdout)
"""
    validation_script = """
import json
import pathlib
import sys
json.load(sys.stdin)
artifact = pathlib.Path("fixture-artifact.txt")
raise SystemExit(0 if artifact.read_text(encoding="utf-8") == "validated" else 7)
"""
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        args = [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "turn",
            "run-once",
            "--host",
            "generic-cli",
            "--goal-id",
            "loopx-turn-fixture",
            "--agent-id",
            "codex-fixture",
            "--project",
            str(host_project),
            "--host-adapter-request-schema", "loopx_turn_host_request_v1",
            "--host-adapter-command-json",
            json.dumps([sys.executable, "-c", host_script]),
            "--validation-command-json",
            json.dumps([sys.executable, "-c", validation_script]),
            "--no-global-sync",
            "--execute",
        ]
        exit_code = cli_main(args)

    payload = json.loads(output.getvalue())
    if checkpoint_fault:
        assert exit_code == 1, payload
        assert interrupted
        journal_paths = [
            path
            for path in (runtime / "goals" / "loopx-turn-fixture" / "turns").glob(
                "*.json"
            )
            if not path.name.endswith(".lock.holder.json")
        ]
        assert len(journal_paths) == 1
        stored = json.loads(journal_paths[0].read_text(encoding="utf-8"))
        assert checkpoint_fault not in stored
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = cli_main([*args, "--resume-turn-key", stored["turn_key"]])
        payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["status"] == "committed"
    assert payload["admission"]["reserved"] is True
    assert payload["admission"]["pre_model_admission"] == "managed_turn_only"
    assert payload["receipt"]["status"] == "committed"
    assert payload["receipt"]["next_phase"] is None
    assert payload["validation"]["status"] == "passed"
    assert payload["validation"]["validator_kind"] == "command"
    assert payload["resume_turn_key"].startswith("sha256:")
    assert payload["scheduler"] == {
        "schema_version": "scheduler_execution_phase_v0",
        "host_surface": "generic_cli",
        "scheduler_owner": "outer_controller",
        "disposition": "outer_controller_owned",
        "completed": True,
        "apply_needed": False,
        "ack_needed": False,
        "acknowledged": False,
        "completion_reason": "selected scheduler owner requires no Codex App apply or ACK",
    }
    assert payload["effects"] == {
        "host_invoked": checkpoint_fault is None,
        "state_written": checkpoint_fault != "quota_spend",
        "quota_spent": True,
        "scheduler_acknowledged": False,
    }
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    assert "Run the next public fixture check" not in state_path.read_text(encoding="utf-8")
    journal_path = runtime / "goals" / "loopx-turn-fixture" / "turns" / (
        payload["resume_turn_key"].removeprefix("sha256:") + ".json"
    )
    # The host texts have distinct meanings and survive replay without becoming
    # an implicit task-step write or replacing shared compatibility prose.
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["host_result"]["recommended_action"] == "Continue the public fixture"
    assert journal["host_result"]["next_action"] == "Run the next public fixture check"
    index_path = runtime / "goals" / "loopx-turn-fixture" / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index_path.read_text(encoding="utf-8").splitlines()]
    assert [row["classification"] for row in rows] == [
        "fixture_progress",
        "quota_slot_spent",
    ]
    assert rows[0]["recommended_action"] == "Continue the public fixture"
    assert not rows[0]["recommended_action_resolution"].get("step_revision")

    resumed_output = io.StringIO()
    with contextlib.redirect_stdout(resumed_output):
        resumed_exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "run-once",
                "--host",
                "generic-cli",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--project",
                str(host_project),
                "--host-adapter-request-schema", "loopx_turn_host_request_v1",
                "--host-command-json",
                json.dumps([sys.executable, "-c", host_script]),
                "--validation-command-json",
                json.dumps([sys.executable, "-c", validation_script]),
                "--no-global-sync",
                "--resume-turn-key",
                payload["resume_turn_key"],
                "--execute",
            ]
        )

    resumed = json.loads(resumed_output.getvalue())
    assert resumed_exit_code == 0, resumed
    assert resumed["status"] == "committed"
    assert resumed["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    replayed_rows = [
        json.loads(line)
        for line in index_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [row["classification"] for row in replayed_rows] == [
        "fixture_progress",
        "quota_slot_spent",
    ]

    next_output = io.StringIO()
    with contextlib.redirect_stdout(next_output):
        next_code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "generic-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--turn-instance-id", "next-cadence-fixture",
            "--project", str(host_project), "--host-adapter-request-schema", "loopx_turn_host_request_v1", "--host-command-json",
            json.dumps([sys.executable, "-c", host_script]), "--validation-command-json",
            json.dumps([sys.executable, "-c", validation_script]),
            "--no-global-sync", "--execute",
        ])
    waiting = json.loads(next_output.getvalue())
    assert next_code == 1, waiting
    assert waiting["status"] == "interval_wait"
    assert waiting["admission"]["next_eligible_at_ms"] > 0
    assert waiting["effects"]["host_invoked"] is False
    assert waiting["effects"]["quota_spent"] is False
    assert "- next_eligible_at: " in render_loopx_turn_execution_markdown(waiting)
    assert [json.loads(line)["classification"] for line in index_path.read_text(encoding="utf-8").splitlines()] == [
        "fixture_progress", "quota_slot_spent",
    ]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fault", [
    "initial_before", "initial_after", "attempt_before", "attempt_after",
    "confirm_before", "confirm_after",
])
def test_managed_start_interruption_preserves_reservation_and_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, fault: str,
) -> None:
    from loopx.cli_commands import turn_cadence
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.turn_driver import executor

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    scope = {"runtime_root": str(runtime), "goal_id": "loopx-turn-fixture",
             "agent_id": "codex-fixture", "automation_id": None}
    configured = effect_runtime_result("quota.automation_cadence.manage", {
        **scope, "operation": "configure", "min_interval_minutes": 3,
        "expected_revision": 0, "owner_reference": "fixture-owner", "execute": True,
    })
    assert configured["eligible_now"] is True
    now_ns = turn_cadence.time.time_ns()
    monkeypatch.setattr(turn_cadence.time, "time_ns", lambda: now_ns)
    marker = project / "host-starts.txt"
    host_script = (
        "from pathlib import Path; import sys; sys.stdin.read(); "
        f"p=Path({str(marker)!r}); p.write_text(p.read_text()+'x' if p.exists() else 'x'); "
        "raise SystemExit(7)"
    )
    args = ["--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "turn", "run-once", "--host", "generic-cli",
            "--goal-id", scope["goal_id"], "--agent-id", scope["agent_id"],
            "--turn-instance-id", "start-checkpoint-fixture", "--project", str(project),
            "--host-adapter-request-schema", "loopx_turn_host_request_v1",
            "--host-adapter-command-json", json.dumps([sys.executable, "-c", host_script]),
            "--no-global-sync", "--execute"]
    persist, make_cadence = executor._write_journal, turn_cadence.managed_cadence_start
    interrupted = False
    attempts, admissions, confirmations = [], [], []

    def interrupt() -> None:
        nonlocal interrupted
        interrupted = True
        raise RuntimeError("fixture start interruption")

    def checkpoint(path, journal):
        phase = "initial" if journal["host_attempt_count"] == 0 else "attempt"
        if not interrupted and fault == phase + "_before":
            interrupt()
        persist(path, journal)
        if not interrupted and fault == phase + "_after":
            interrupt()

    def fresh_cadence(**kwargs):
        cadence = make_cadence(**kwargs)

        def admit(identity):
            attempts.append(dict(identity))
            admission = cadence.admit(identity)
            admissions.append(dict(admission))
            return admission

        def confirm():
            # Confirmation must observe the independently durable attempt.
            assert _turn_journal(runtime)["host_attempt_count"] == 1
            if not interrupted and fault == "confirm_before":
                interrupt()
            cadence.confirm()
            confirmations.append(True)
            if not interrupted and fault == "confirm_after":
                interrupt()

        return turn_cadence.ManagedCadenceStart(admit, confirm)

    monkeypatch.setattr(executor, "_write_journal", checkpoint)
    monkeypatch.setattr(turn_run_once_command, "managed_cadence_start", fresh_cadence)

    def run(extra=()):
        invocation = list(args)
        if "--resume-turn-key" in extra:
            index = invocation.index("--turn-instance-id")
            del invocation[index:index + 2]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*invocation, *extra])
        return code, json.loads(output.getvalue())

    code, failure = run()
    assert code == 1 and interrupted, failure
    assert not marker.exists()
    first = effect_runtime_result("quota.automation_cadence.manage", {
        **scope, "operation": "read",
    })
    next_eligible = first["next_eligible_at_ms"]
    assert next_eligible is not None
    capture_path = runtime / "goals" / scope["goal_id"] / "turns" / "decisions" / (
        attempts[0]["turn_key"].removeprefix("sha256:") + ".json"
    )
    original_capture = capture_path.read_bytes()
    now_ns += 1_000_000_000
    if fault == "initial_before":
        resume = ()  # No journal was committed; the original Turn identity remains.
        state = project / ".codex/goals/loopx-turn-fixture/ACTIVE_GOAL_STATE.md"
        state.write_text(state.read_text() + "\n## Constraints\n\nPreserve the revised fixture requirement.\n")
    else:
        saved = _turn_journal(runtime)
        resume = ("--resume-turn-key", saved["turn_key"])
    code, resumed = run(resume)
    assert code == 1, resumed
    assert attempts[0]["attempt"] == 1
    durable_attempt = fault in {"attempt_after", "confirm_before", "confirm_after"}
    if fault == "initial_before":
        # No journal can pin the original plan. Regenerating a capture must
        # refuse changed observations rather than overwrite its commitment.
        if len(attempts) == 2:
            # A source-bound plan may give the revised work a different key.
            # Its fresh reservation must still respect the original interval.
            assert attempts[1]["turn_key"] != attempts[0]["turn_key"]
            assert admissions[-1]["admitted"] is False
            assert resumed["status"] == "interval_wait"
        else:
            assert len(attempts) == 1
            assert "capture does not match the original observation" in resumed["error"]
        assert not marker.exists()
        assert not list((runtime / "goals" / scope["goal_id"] / "turns").glob("*.json"))
        assert capture_path.read_bytes() == original_capture
    elif durable_attempt:
        # The recovery owner cannot infer non-execution from a missing reply.
        # It refuses before another reservation, confirmation or Host attempt.
        assert len(attempts) == 1
        assert resumed["recovery_decision"]["reason"] == "host_outcome_unknown"
        assert resumed["recovery_decision"]["reinvoke_host"] is False
        assert not marker.exists()
        assert len(confirmations) == (1 if fault == "confirm_after" else 0)
    else:
        assert len(attempts) == 2, resumed
        assert attempts[1]["turn_key"] == attempts[0]["turn_key"]
        assert attempts[1]["attempt"] == 1
        assert admissions[-1]["resumed"] is True
        assert resumed["effects"]["host_invoked"] is True
        assert marker.read_text() == "x"
        assert len(confirmations) == 1
        code, replay = run(("--resume-turn-key", resumed["resume_turn_key"]))
        assert code == 1 and replay["replayed"] is True, replay
        assert replay["effects"]["host_invoked"] is False
        assert marker.read_text() == "x"
    if fault != "initial_before":
        assert _turn_journal(runtime)["host_attempt_count"] == 1
    current = effect_runtime_result("quota.automation_cadence.manage", {
        **scope, "operation": "read",
    })
    assert current["next_eligible_at_ms"] == next_eligible
    # A CLI exception correctly leaves effect observation unknown. The fixture
    # separately observes no settlement record, rather than changing it to 0.
    index_path = runtime / "goals" / scope["goal_id"] / "runs" / "index.jsonl"
    assert not index_path.exists()


def test_turn_run_once_cli_dsh_fresh_sessions_and_iteration_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_builder = turn_run_once_command.build_dsh_host_runner
    builder_calls: list[Path] = []

    def patched_builder(*args: Any, **kwargs: Any) -> Any:
        builder_calls.append(kwargs["workspace"])
        return original_builder(*args, **kwargs)

    monkeypatch.setattr(turn_run_once_command, "build_dsh_host_runner", patched_builder)
    project, runtime, registry = _write_live_fixture(tmp_path)
    host_project = tmp_path / "isolated-dsh-workspace"
    host_project.mkdir()
    runner = tmp_path / "recording_dsh_runner.py"
    runner.write_text(
        """
import json
from pathlib import Path

def run_dsh_turn(**kwargs):
    output = Path(kwargs["workspace"]) / "dsh-session-ids.txt"
    with output.open("a", encoding="utf-8") as stream:
        stream.write(kwargs["session_id"] + "\\n")
    return json.dumps({
        "result_kind": "iteration_failed",
        "classification": "fixture_iteration_failed",
        "summary": "The bounded fixture iteration did not complete.",
        "next_action": "Await a new controller-authorized iteration.",
    })
""",
        encoding="utf-8",
    )
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    before_state = state_path.read_text(encoding="utf-8")

    def run(turn_instance_id: str, context: str) -> dict[str, object]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = cli_main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "turn",
                    "run-once",
                    "--goal-id",
                    "loopx-turn-fixture",
                    "--agent-id",
                    "codex-fixture",
                    "--host",
                    "dsh",
                    "--project",
                    str(host_project),
                    "--dsh-runner",
                    str(runner),
                    "--turn-instance-id",
                    turn_instance_id,
                    "--iteration-context",
                    context,
                    "--no-global-sync",
                    "--execute",
                ]
            )
        payload = json.loads(output.getvalue())
        assert exit_code == 0, json.dumps(payload, indent=2)
        assert payload["result_kind"] == "iteration_failed"
        assert payload["status"] == "stopped"
        assert payload["effects"]["state_written"] is False
        assert payload["effects"]["quota_spent"] is False
        return payload

    run("fresh-fixture-1", "fresh")
    run("fresh-fixture-2", "fresh")
    run("resume-fixture-1", "resume")
    run("resume-fixture-2", "resume")
    assert builder_calls == [host_project] * 4

    session_ids = (host_project / "dsh-session-ids.txt").read_text(
        encoding="utf-8"
    ).splitlines()
    assert session_ids[0].startswith("dsh-iteration-v1-")
    assert session_ids[0] != session_ids[1]
    assert session_ids[2].startswith("dsh-lineage-v1-")
    assert session_ids[2] == session_ids[3]
    assert state_path.read_text(encoding="utf-8") == before_state


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile", [None, "a" * 64], ids=["unbound", "restorable"])
def test_builtin_dsh_session_selection_after_failed_start(tmp_path, monkeypatch, capsys, provider, profile):
    from loopx.cli_commands import turn_dsh_host
    from loopx.control_plane.turn_driver import host_binding
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.hosts.dsh import turn_host_adapter

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda _: True)
    monkeypatch.setattr(turn_dsh_host, "dsh_session_profile_digest", lambda _: profile)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-only")
    session_options = []

    def start(**arguments):
        native_id = arguments["session_id"] or f"oar-dsh-native-{len(session_options) + 1}"
        session_options.append((arguments["session_id"], native_id, arguments.get("resume_existing", False)))
        if len(session_options) == 1:
            raise BuiltInHostError("fixture_capacity", failure_kind="provider_capacity")
        if confirm := arguments.get("confirm_resume"):
            confirm()
        if store := arguments.get("store_created_session"):
            store(native_id)
        return json.dumps({"result_kind": "iteration_failed", "classification": "fixture_stop",
                           "summary": "Fixture completed its observation.", "next_action": "Await next Turn."})

    monkeypatch.setattr(turn_host_adapter, "run_dsh_turn", start)
    def invoke(*identity):
        code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "dsh", *identity, "--no-global-sync", "--execute",
            "--project", str(project),
        ])
        return code, json.loads(capsys.readouterr().out)

    code, failed = invoke("--turn-instance-id", "first")
    assert code == 1 and failed["status"] == "failed"
    for identity in (("--resume-turn-key", failed["resume_turn_key"], "--retry-failed-turn"),
                     ("--turn-instance-id", "second")):
        code, result = invoke(*identity)
        assert code == 0 and result["status"] == "stopped", result
        assert not result["effects"]["quota_spent"]
    if profile is None:
        assert [(req_id, resume) for req_id, _native, resume in session_options] == [(None, False)] * 3
    else:
        first, retry, successor = session_options
        assert first[1] != retry[1]
        assert not first[2] and not retry[2]
        assert (successor[0], successor[2]) == (retry[1], True)


@pytest.mark.skipif(os.name != "posix", reason="native pages use a verified private POSIX capture")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["off", "active", "epoch", "stage_unavailable", "marker_reclaimed", "marker_replaced", "missing", "changed", "wrong_turn"])
def test_dsh_turn_context_pages_use_only_the_original_capture(tmp_path, monkeypatch, capsys, mode, provider):
    from hashlib import sha256
    from shlex import split
    from loopx.cli_commands import turn_dsh_host
    from loopx.control_plane.turn_driver import host_binding
    from loopx.hosts.dsh import context_pages, turn_host_adapter

    monkeypatch.setattr(host_binding, "dsh_runtime_importable", lambda _: True)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-dsh-context-pages")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "http://127.0.0.1:1")
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    state = project / ".codex/goals/loopx-turn-fixture/ACTIVE_GOAL_STATE.md"
    witness = "原始观察🙂" * 200
    state.write_text(state.read_text(encoding="utf-8") + "\n## Goal Notes\n" + witness + "\n",
                     encoding="utf-8")
    original_host = turn_dsh_host.run_dsh_host
    checked = {}
    if mode == "stage_unavailable":
        def refuse_staging(_capture_dir):
            raise OSError("fixture page staging unavailable")

        monkeypatch.setattr(context_pages, "_attempt_directory", refuse_staging)

    def intercept(request, *, config, prepare_session=None, before_prompt=None):
        capture = request["detail_ref"]["captured_decision"]
        source = Path(capture["path"])
        checked["source"] = source
        checked["original"] = source.read_bytes()
        checked["turn_key"] = capture["turn_key"]
        checked["goal_ref"] = request.get("goal_ref")
        if mode == "wrong_turn":
            request = {**request, "detail_ref": {**request["detail_ref"],
                "captured_decision": {**capture, "turn_key": "sha256:" + "0" * 64}}}
        elif mode == "missing":
            source.unlink()
        elif mode == "changed":
            source.write_bytes(checked["original"] + b" ")
        elif mode in {"marker_reclaimed", "marker_replaced"}:
            from loopx import file_lock

            original_open = file_lock._open_lock_descriptor

            def open_before_reclaim(path, *, flags):
                descriptor = original_open(path, flags=flags)
                if path.parent == source.parent / ".dsh-context" and flags & os.O_CREAT:
                    context_pages.reclaim_abandoned_context_pages(source.parent)
                    assert not path.exists()
                    checked["marker"] = path
                    if mode == "marker_replaced":
                        path.write_text("replacement")
                return descriptor

            monkeypatch.setattr(file_lock, "_open_lock_descriptor", open_before_reclaim)
        try:
            return original_host(
                request, config=config, prepare_session=prepare_session, before_prompt=before_prompt,
            )
        finally:
            if mode in {"missing", "changed"}:
                source.write_bytes(checked["original"])
                source.chmod(0o600)

    def runner(*, prompt, before_prompt, **_options):
        from loopx.control_plane.quota.heartbeat_receipt import find_heartbeat_receipt

        def read_dispatch_key():
            receipt = find_heartbeat_receipt(
                runtime, goal_id="loopx-turn-fixture", agent_id="codex-fixture",
                turn_instance_id="fixture-read-pages", goal_ref=checked["goal_ref"],
            )
            return (receipt or {}).get("details", {}).get("host_dispatch_turn_key")

        assert read_dispatch_key() is None
        before_prompt()
        assert read_dispatch_key() == checked["turn_key"]
        model_input, _ = json.JSONDecoder().raw_decode(prompt.split("\nTurn request:\n", 1)[1])
        detail = model_input["detail_ref"]
        assert model_input["task_context"]["selected_todo"]["todo_id"] == "todo_fixture0001"
        reader = split(detail["full_decision"])
        if mode == "off":
            assert reader == ["cat", "--", str(checked["source"])]
            assert "with --select '<pointer>'" not in prompt
        else:
            command = reader.index("quota")
            assert reader[command:command + 2] == ["quota", "context-read"]
            assert reader[reader.index("--capture-file") + 1] == str(checked["source"])
            assert reader[reader.index("--capture-sha256") + 1] == sha256(checked["original"]).hexdigest()
            assert reader[reader.index("--page-bytes") + 1] == "22000"
            assert reader[reader.index("--max-page-output-bytes") + 1] == "22000"
            assert "with --select '<pointer>'" in prompt
        if mode in {"marker_reclaimed", "marker_replaced"}:
            selected = subprocess.run(
                [*reader, "--select", "/goal_id"], check=True, capture_output=True, text=True,
            )
            page = json.loads(selected.stdout)
            assert page["eof"]
            assert json.loads(page["content"])["selections"] == [
                {"pointer": "/goal_id", "value": "loopx-turn-fixture"},
            ]
        if mode in {"active", "epoch"}:
            reference = detail["dsh_read"]
            path = checked["pages"] = Path(reference["file_path"])
            assert path.stat().st_mode & 0o077 == 0
            lines = path.read_text(encoding="utf-8").split("\n")
            for name in ("initial", "original"):
                bounds = reference[name]
                start = bounds["offset"] - 1
                raw = bytearray()
                for line in lines[start:start + bounds["line_count"]]:
                    assert len(line.encode("utf-8")) < 1800
                    page = json.loads(line.removesuffix(","))
                    assert page["offset"] == len(raw)
                    raw.extend(page["content"].encode("utf-8"))
                assert sha256(raw).hexdigest() == bounds["sha256"]
                if name == "initial":
                    entries = {entry["pointer"]: entry["value"] for entry in json.loads(raw)["selections"]}
                    assert entries["/goal_id"] == "loopx-turn-fixture"
                else:
                    assert raw == checked["original"]
                    assert witness.encode("utf-8") in raw
        else:
            assert "dsh_read" not in detail
        return json.dumps({"result_kind": "iteration_failed", "classification": "fixture_stop",
                           "next_action": "End this isolated read test."})

    monkeypatch.setattr(turn_dsh_host, "run_dsh_host", intercept)
    monkeypatch.setattr(turn_host_adapter, "run_dsh_turn", runner)
    args = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "dsh", "--project", str(project), "--turn-instance-id", "fixture-read-pages",
            "--iteration-context", "fresh", "--no-global-sync", "--execute"]
    if mode != "off":
        args.append("--dsh-context-pages")
    if mode == "epoch":
        raw = json.dumps({"summary": "ok", "history": ["long history row " * 5] * 120})
        baseline = tmp_path / "previous-context.json"
        baseline.write_text(raw, encoding="utf-8")
        digest = sha256(raw.encode("utf-8")).hexdigest()
        selected = '{"summary":"ok"}'
        page = tmp_path / "prefetch-page.json"
        page.write_text(json.dumps({
            "ok": True,
            "schema_version": "context_capture_selection_page_v1",
            "sha256": digest,
            "offset": 0,
            "next_offset": None,
            "total_bytes": len(selected),
            "eof": True,
            "content": selected,
        }), encoding="utf-8")
        args += ["--epoch-prefetch-json", json.dumps({
            "enabled": True,
            "context_epoch": "fixture-with-dsh-pages",
            "prefetch_command": ["cat", str(page)],
            "source_ref": {"path": str(baseline), "sha256": digest},
            "baseline_bytes": len(raw.encode("utf-8")),
            "timeout_ms": 2000,
            "max_output_bytes": 4096,
        })]
    code = cli_main(args)
    result = json.loads(capsys.readouterr().out)
    if mode == "wrong_turn":
        assert code == 1 and result["host_failure"]["kind"] == "contract_rejected"
        assert result["effects"]["quota_spent"] is False
        return
    assert code == 0 and result["status"] == "stopped", json.dumps(result, ensure_ascii=False)
    assert result["effects"]["quota_spent"] is False
    if mode in {"marker_reclaimed", "marker_replaced"}:
        marker = checked["marker"]
        assert checked["source"].read_bytes() == checked["original"]
        if mode == "marker_replaced":
            assert marker.read_text() == "replacement"
        assert list(marker.parent.iterdir()) == ([marker] if mode == "marker_replaced" else [])
    if mode in {"active", "epoch"}:
        assert not checked["pages"].exists()
    if mode == "epoch":
        epoch = result["epoch_prefetch"]
        assert epoch["operator"] == "KeepRaw"
        assert epoch["fallback_reason"] == "host_input_unmeasurable"
        assert "rendered_prompt_delivered_bytes" not in epoch
        assert "rendered_prompt_delivered_tokens" not in epoch
    if mode == "active":
        from loopx.file_lock import try_exclusive_file_lock

        staging = checked["pages"].parent.parent
        abandoned = staging / ("a" * 32)
        abandoned.mkdir(mode=0o700)
        abandoned.with_suffix(".lock").touch(mode=0o600)
        live = staging / ("b" * 32)
        with try_exclusive_file_lock(live) as lock:
            assert lock is not None
            live.mkdir(mode=0o700)
            live_page = live / "decision.json"
            live_page.write_text("fixture concurrent read", encoding="utf-8")
            resume = args[:args.index("--turn-instance-id")]
            resume += ["--no-global-sync", "--resume-turn-key", result["resume_turn_key"]]
            assert cli_main([*resume, "--execute"]) == 0
            replay = json.loads(capsys.readouterr().out)
            assert replay["replayed"] is True
            assert not any(replay["effects"].values())
            assert not abandoned.exists()
            assert not abandoned.with_suffix(".lock").exists()
            assert live_page.read_text(encoding="utf-8") == "fixture concurrent read"
            assert checked["source"].read_bytes() == checked["original"]


@pytest.mark.parametrize("malformed_packet", [False, True], ids=["material-replan", "invalid-json-array"])
def test_turn_run_once_cli_dsh_preserves_material_path_delta(
    tmp_path: Path, malformed_packet: bool,
) -> None:
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="no_followup=true",
    )
    state_path = project / ".codex/goals/loopx-turn-fixture/ACTIVE_GOAL_STATE.md"
    host_project = project / "isolated-dsh-workspace"
    host_project.mkdir()
    vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {
            "vision_summary": "Continue the next bounded fixture check.",
            "acceptance_summary": "Validate the next fixture outcome independently.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": "replan",
            "prior_assumption": "The prior fixture stage remained open.",
            "observed_reality": "The prior stage passed its local validation.",
            "evidence_refs": ["fixture:validated-closed-stage"],
            "changed": ["Advance the next bounded fixture check."],
        },
    }
    candidate = {
        "result_kind": "replan_required",
        "classification": "fixture_replan_successor",
        "summary": "The prior stage closed and an active successor was authored.",
        "recommended_action": "Continue the validated successor stage.",
        "next_action": "Validate the next bounded fixture check.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "work_evidence": ["artifact:validated-artifact"],
        "validation_evidence": ["check:material-replan-validation"],
        "path_delta_mode": "material_replan",
        "agent_vision_json": "[]" if malformed_packet else json.dumps(vision),
    }
    runner = tmp_path / "material_replan_dsh_runner.py"
    runner.write_text(
        "import json\nfrom pathlib import Path\n"
        f"candidate = {candidate!r}\n"
        "def run_dsh_turn(**kwargs):\n"
        "    counter = Path(kwargs['workspace']) / 'host-count.txt'\n"
        "    counter.write_text(str(int(counter.read_text()) + 1 if counter.exists() else 1))\n"
        "    Path(kwargs['workspace'], 'validated-artifact.txt').write_text('validated')\n"
        "    return json.dumps(candidate)\n",
        encoding="utf-8",
    )
    validator = (
        "import pathlib; raise SystemExit(0 if "
        "pathlib.Path('validated-artifact.txt').read_text() == 'validated' else 7)"
    )
    args = [
        "--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "run-once", "--goal-id",
        "loopx-turn-fixture", "--agent-id", "codex-fixture", "--host", "dsh",
        "--project", str(host_project), "--dsh-runner", str(runner),
        "--validation-command-json", json.dumps([sys.executable, "-c", validator]),
        "--execution-mode", "isolated-headless",
        "--no-global-sync", "--execute",
    ]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(args)
    payload = json.loads(output.getvalue())
    assert (host_project / "host-count.txt").read_text(encoding="utf-8") == "1"
    if malformed_packet:
        assert exit_code == 1, payload
        assert payload["effects"]["host_invoked"] is True
        assert payload["effects"]["state_written"] is False
        assert payload["effects"]["quota_spent"] is False
        assert "agent_vision_json" in json.dumps(payload)
        assert state_path.read_text(encoding="utf-8").find("successor") == -1
    else:
        assert exit_code == 0, payload
        assert payload["status"] == "committed"
        assert payload["result_kind"] == "replan_required"
        assert payload["effects"]["state_written"] is True
        assert payload["effects"]["quota_spent"] is True
        rows_path = runtime / "goals/loopx-turn-fixture/runs/index.jsonl"
        rows = [json.loads(line) for line in rows_path.read_text(encoding="utf-8").splitlines()]
        durable = next(row for row in rows if row.get("classification") == "fixture_replan_successor")
        recorded = json.loads(Path(durable["json_path"]).read_text(encoding="utf-8"))
        assert recorded["agent_vision"]["path_delta"]["outcome"] == "replan"


@pytest.mark.parametrize(
    "next_action",
    ["Select the next Todo from a fresh decision.", "Assess remaining work."],
)
def test_turn_run_once_cli_completes_selected_todo_after_validation(
    tmp_path: Path,
    next_action: str,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script = """
import json
import pathlib
import sys
request = json.load(sys.stdin)
pathlib.Path("completion-artifact.txt").write_text("completed", encoding="utf-8")
json.dump({
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": "validated_completion",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "fixture_completion",
    "recommended_action": "Refresh the active goal after completion.",
    "next_action": "Select the next Todo from a fresh decision.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The active goal may have further work.",
    "summary": "One public fixture completed."
}, sys.stdout)
"""
    host_script = host_script.replace(
        "Select the next Todo from a fresh decision.", next_action,
    )
    validation_script = """
import json
import pathlib
import sys
json.load(sys.stdin)
artifact = pathlib.Path("completion-artifact.txt")
raise SystemExit(0 if artifact.read_text(encoding="utf-8") == "completed" else 7)
"""
    output = io.StringIO()
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "run-once",
        "--host",
        "generic-cli",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--project",
        str(host_project),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, "-c", host_script]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", validation_script]),
        "--no-global-sync",
        "--execute",
    ]
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(argv)

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["status"] == "committed"
    assert payload["effects"]["state_written"] is True
    assert payload["effects"]["quota_spent"] is True
    journal_path = next(
        (runtime / "goals" / "loopx-turn-fixture" / "turns").glob("*.json")
    )
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "active_goal",
    }
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    state = state_path.read_text(encoding="utf-8")
    assert "todo_id=todo_fixture0001 status=done" in state
    assert "LoopX%20Turn%20validated%20completion" in state
    assert f"completion_turn_key={payload['resume_turn_key']}" in state
    guard_events = [
        event
        for event in (
            json.loads(line)
            for line in (
                runtime
                / "goals"
                / "loopx-turn-fixture"
                / "rollout-event-log.jsonl"
            )
            .read_text(encoding="utf-8")
            .splitlines()
        )
        if event.get("event_kind") == "quota_should_run"
        and event.get("run_id") == payload["resume_turn_key"]
    ]
    assert len(guard_events) == 1
    # Managed Turn uses the same explicit semantic-replan guard as ordinary
    # quota should-run.  Null means this admitted Turn selected no obligation;
    # an obligation opened while its host runs belongs to the next Turn.
    assert guard_events[0]["details"]["semantic_replan_obligation_id"] is None

    next_plan_output = io.StringIO()
    with contextlib.redirect_stdout(next_plan_output):
        next_plan_exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "plan",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--host",
                "generic-cli",
                "--scheduler-owner",
                "outer_controller",
                "--execution-mode",
                "isolated-headless",
            ]
        )
    next_plan = json.loads(next_plan_output.getvalue())
    assert next_plan_exit_code == 0, json.dumps(next_plan, indent=2)
    # The completion-created obligation is deferred only for the causal
    # closeout write.  It must be visible immediately at the next decision;
    # Turn itself stays blocked until that replan creates a runnable successor.
    assert next_plan["route"]["kind"] == "blocked"
    assert (
        next_plan["work_contract"]["effective_action"]
        == "autonomous_replan_required"
    )
    next_obligation = next_plan["work_contract"]["replan_action_packet"]
    assert next_obligation["decision"] == "replan_required"

    replayed_output = io.StringIO()
    with contextlib.redirect_stdout(replayed_output):
        replayed_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                payload["resume_turn_key"],
                "--execute",
            ]
        )
    replayed = json.loads(replayed_output.getvalue())
    assert replayed_exit_code == 0, replayed
    assert replayed["replayed"] is True
    assert not any(replayed["effects"].values())


def _isolated_completion_argv(project, runtime, registry):
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script, validation_script = _completion_host_and_validation_scripts()
    argv = _turn_run_once_completion_argv(
        host_project,
        runtime,
        registry,
        host_script,
        validation_script,
    )
    return argv


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_promoted_turn_completion_replays_after_commit_before_journal_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    argv = _isolated_completion_argv(project, runtime, registry)
    real_completion = turn_run_once_command.write_turn_validated_completion
    committed_results: list[dict[str, object]] = []

    def crash_after_canonical_completion(**kwargs: object) -> dict[str, object]:
        result = real_completion(**kwargs)
        committed_results.append(result)
        if len(committed_results) == 1:
            raise OSError("injected crash after canonical Todo commit")
        return result

    monkeypatch.setattr(
        turn_run_once_command,
        "write_turn_validated_completion",
        crash_after_canonical_completion,
    )
    first_output = io.StringIO()
    with contextlib.redirect_stdout(first_output):
        first_exit_code = cli_main(argv)
    first = json.loads(first_output.getvalue())

    assert first_exit_code == 1, first
    assert first["error"] == "injected crash after canonical Todo commit"
    assert first["effects"]["host_invoked"] is None
    observation = first["journal_observation"]
    assert observation["scope"] == "original_turn"
    assert observation["recorded_effects"]["host_invoked"] is True
    assert observation["recorded_effects"]["state_written"] is None
    assert observation["recorded_effects"]["quota_spent"] is False
    assert observation["recovery_decision"]["reinvoke_host"] is False
    assert committed_results[0]["status"] == "done"
    assert committed_results[0]["provider_status"] == "applied"
    assert committed_results[0]["idempotent_replay"] is False
    interrupted = _turn_journal(runtime)
    assert interrupted["effect_attempts"]["durable_writeback"]["status"] == "prepared"
    turn_key = str(interrupted["turn_key"])

    resumed_output = io.StringIO()
    with contextlib.redirect_stdout(resumed_output):
        resumed_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                turn_key,
                "--execute",
            ]
        )
    resumed = json.loads(resumed_output.getvalue())

    assert resumed_exit_code == 0, json.dumps(resumed, indent=2)
    assert resumed["status"] == "committed"
    assert resumed["effects"]["host_invoked"] is False
    # The exact canonical completion is read back after the lost response.
    # Reissuing completion would carry a lease already retired by its commit.
    assert len(committed_results) == 1
    assert _turn_journal(runtime)["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "active_goal",
    }
    event_path = (
        runtime
        / "goals"
        / "loopx-turn-fixture"
        / "rollout-event-log.jsonl"
    )
    events = [
        json.loads(line)
        for line in event_path.read_text(encoding="utf-8").splitlines()
    ]
    assert sum(
        event.get("event_kind") == "todo_complete"
        and event.get("run_id") == turn_key
        for event in events
    ) == 1


def _completion_host_and_validation_scripts() -> tuple[str, str]:
    host_script = """
import json
import pathlib
import sys
request = json.load(sys.stdin)
pathlib.Path("completion-artifact.txt").write_text("completed", encoding="utf-8")
json.dump({
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": "validated_completion",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "fixture_completion",
    "recommended_action": "Refresh the active goal after completion.",
    "next_action": "Select the next Todo from a fresh decision.",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The active goal may have further work.",
    "summary": "One public fixture completed."
}, sys.stdout)
"""
    validation_script = """
import json
import pathlib
import sys
json.load(sys.stdin)
artifact = pathlib.Path("completion-artifact.txt")
raise SystemExit(0 if artifact.read_text(encoding="utf-8") == "completed" else 7)
"""
    return host_script, validation_script


def _turn_run_once_completion_argv(
    project: Path,
    runtime: Path,
    registry: Path,
    host_script: str,
    validation_script: str,
) -> list[str]:
    return [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "run-once",
        "--host",
        "generic-cli",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--project",
        str(project),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-adapter-command-json",
        json.dumps([sys.executable, "-c", host_script]),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", validation_script]),
        "--no-global-sync",
        "--execute",
    ]


def _turn_journal(runtime: Path) -> dict[str, object]:
    journal_path = next(
        (runtime / "goals" / "loopx-turn-fixture" / "turns").glob("*.json")
    )
    return json.loads(journal_path.read_text(encoding="utf-8"))


def test_turn_run_once_cli_repairs_committed_quota_spend_after_receipt_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    argv = _isolated_completion_argv(project, runtime, registry)
    append_rollout_event = turn_run_once_command.append_cli_rollout_event

    def crash_before_quota_receipt(
        payload: dict[str, object],
        **kwargs: object,
    ) -> dict[str, object]:
        if kwargs.get("event_kind") == "quota_spend":
            raise OSError("injected crash before quota receipt")
        return append_rollout_event(payload, **kwargs)

    monkeypatch.setattr(
        turn_run_once_command,
        "append_cli_rollout_event",
        crash_before_quota_receipt,
    )
    first_output = io.StringIO()
    with contextlib.redirect_stdout(first_output):
        first_exit_code = cli_main(argv)
    first = json.loads(first_output.getvalue())

    assert first_exit_code == 1, first
    assert first["error"] == "injected crash before quota receipt"
    interrupted = _turn_journal(runtime)
    turn_key = interrupted["turn_key"]
    effect_id = interrupted["plan"]["transaction"]["settlement_plan"][
        "identity"
    ]["effect_id"]
    assert interrupted["effect_attempts"] == {
        "quota_spend": {
            "status": "prepared",
            "effect_ref": f"{effect_id}#quota_spend",
        }
    }
    index_path = runtime / "goals" / "loopx-turn-fixture" / "runs" / "index.jsonl"
    rows = [
        json.loads(line)
        for line in index_path.read_text(encoding="utf-8").splitlines()
    ]
    quota_rows = [row for row in rows if row.get("classification") == "quota_slot_spent"]
    assert len(quota_rows) == 1
    assert quota_rows[0]["effect_ref"] == f"{effect_id}#quota_spend"
    assert quota_rows[0]["agent_id"] == "codex-fixture"

    monkeypatch.setattr(
        turn_run_once_command,
        "append_cli_rollout_event",
        append_rollout_event,
    )
    resumed_output = io.StringIO()
    with contextlib.redirect_stdout(resumed_output):
        resumed_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                turn_key,
                "--execute",
            ]
        )
    resumed = json.loads(resumed_output.getvalue())

    assert resumed_exit_code == 0, resumed
    assert resumed["status"] == "committed"
    replayed_rows = [
        json.loads(line)
        for line in index_path.read_text(encoding="utf-8").splitlines()
    ]
    assert sum(
        row.get("classification") == "quota_slot_spent"
        for row in replayed_rows
    ) == 1
    events_path = (
        runtime / "goals" / "loopx-turn-fixture" / "rollout-event-log.jsonl"
    )
    events = [
        json.loads(line)
        for line in events_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event.get("event_kind") == "quota_spend"
        and event.get("run_id") == turn_key
        and event.get("status") == "receipt_repaired"
        for event in events
    )


def test_turn_run_once_cli_projects_declared_successor_continuation(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="successor_todo_ids=todo_fixture0002",
        extra_agent_todo_lines=(
            "- [ ] [P2] Continue the public fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task priority=P2 -->",
        ),
    )
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script, validation_script = _completion_host_and_validation_scripts()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            _turn_run_once_completion_argv(
                host_project,
                runtime,
                registry,
                host_script,
                validation_script,
            )
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["status"] == "committed"
    assert _turn_journal(runtime)["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "successor",
        "successor_todo_ids": ["todo_fixture0002"],
    }


def test_turn_run_once_cli_projects_durable_no_followup_continuation(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="no_followup=true",
    )
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script, validation_script = _completion_host_and_validation_scripts()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            _turn_run_once_completion_argv(
                host_project,
                runtime,
                registry,
                host_script,
                validation_script,
            )
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    assert payload["status"] == "committed"
    assert _turn_journal(runtime)["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "no_followup",
    }


@pytest.mark.parametrize(
    "display_completion_turn_key",
    [None, "sha256:different-turn"],
    ids=["missing-turn-key", "different-turn-key"],
)
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_turn_run_once_cli_terminal_recovery_ignores_stale_display_identity(
    tmp_path: Path,
    display_completion_turn_key: str | None,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="no_followup=true",
        provider=provider,
    )
    argv = _isolated_completion_argv(project, runtime, registry)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(argv)
    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload

    turn_key = payload["resume_turn_key"]
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    state = state_path.read_text(encoding="utf-8")
    current_turn_field = f" completion_turn_key={turn_key}"
    assert current_turn_field in state
    replacement = (
        ""
        if display_completion_turn_key is None
        else f" completion_turn_key={display_completion_turn_key}"
    )
    state_path.write_text(
        state.replace(current_turn_field, replacement),
        encoding="utf-8",
    )

    event_path = (
        runtime / "goals" / "loopx-turn-fixture" / "rollout-event-log.jsonl"
    )
    events = [
        json.loads(line)
        for line in event_path.read_text(encoding="utf-8").splitlines()
    ]
    events_without_terminal = [
        event
        for event in events
        if not (
            event.get("event_kind") == "todo_complete"
            and event.get("run_id") == turn_key
        )
    ]
    assert len(events_without_terminal) == len(events) - 1
    event_path.write_text(
        "".join(json.dumps(event) + "\n" for event in events_without_terminal),
        encoding="utf-8",
    )

    journal_path = next(
        (runtime / "goals" / "loopx-turn-fixture" / "turns").glob("*.json")
    )
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    identity = journal["plan"]["transaction"]["settlement_plan"]["identity"]
    journal["status"] = "in_progress"
    journal["completed_phases"] = [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
        "quota_spend",
    ]
    journal["effect_attempts"] = {
        "terminal_closeout": {
            "status": "prepared",
            "effect_ref": f"{identity['effect_id']}#terminal_closeout",
        }
    }
    for key in (
        "terminal_closeout",
        "settlement_result",
        "scheduler",
        "receipt",
        "reason",
    ):
        journal.pop(key, None)
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    resumed_output = io.StringIO()
    with contextlib.redirect_stdout(resumed_output):
        resumed_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                turn_key,
                "--execute",
            ]
        )
    resumed = json.loads(resumed_output.getvalue())

    assert resumed_exit_code == 0, resumed
    assert resumed["status"] == "committed"
    assert resumed["settlement_result"]["failure"] is None
    assert not any(resumed["effects"].values())
    assert resumed["todo_completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "no_followup",
    }
    recovered_events = [
        json.loads(line)
        for line in event_path.read_text(encoding="utf-8").splitlines()
    ]
    terminal_events = [
        event
        for event in recovered_events
        if (
            event.get("event_kind") == "todo_complete"
            and event.get("run_id") == turn_key
        )
    ]
    assert len(terminal_events) == 1
    assert terminal_events[0]["status"] == "terminal_no_followup"
    assert terminal_events[0]["details"]["command"] == "turn recovery probe"
    assert not any(
        event.get("event_kind") == "todo_complete"
        and event.get("run_id") != turn_key
        for event in recovered_events
    )


def test_turn_run_once_cli_fails_closed_on_dangling_declared_successor(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="successor_todo_ids=todo_missing999",
    )
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script, validation_script = _completion_host_and_validation_scripts()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            _turn_run_once_completion_argv(
                host_project,
                runtime,
                registry,
                host_script,
                validation_script,
            )
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 1, payload
    assert payload["result_kind"] == "writeback_failed"
    assert payload["receipt"]["failed_phase"] == "durable_writeback"
    failure = payload["settlement_result"]["failure"]
    assert failure["kind"] == "writeback_rejected"
    assert "missing successor Todo ids: todo_missing999" in failure["reason"]
    assert payload["effects"] == {
        "host_invoked": True,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }


def test_turn_run_once_cli_replays_declared_successor_after_interruption(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        todo_metadata_extra="successor_todo_ids=todo_fixture0002",
        extra_agent_todo_lines=(
            "- [ ] [P2] Continue the public fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task priority=P2 -->",
        ),
    )
    argv = _isolated_completion_argv(project, runtime, registry)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(argv)
    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload

    journal_path = next(
        (runtime / "goals" / "loopx-turn-fixture" / "turns").glob("*.json")
    )
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    # Simulate a process interruption after the durable writeback committed but
    # before quota spend settled: the retry must re-project the same durable
    # continuation from the persisted Todo lifecycle, not a normalized one.
    journal["status"] = "in_progress"
    journal["completed_phases"] = [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
    ]
    for key in ("receipt", "quota_spend", "settlement_result", "scheduler", "reason"):
        journal.pop(key, None)
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    resumed_output = io.StringIO()
    with contextlib.redirect_stdout(resumed_output):
        resumed_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                payload["resume_turn_key"],
                "--execute",
            ]
        )
    resumed = json.loads(resumed_output.getvalue())
    assert resumed_exit_code == 0, resumed
    assert resumed["status"] == "committed"
    assert _turn_journal(runtime)["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "successor",
        "successor_todo_ids": ["todo_fixture0002"],
    }


def _validated_progress(result):
    return {
        "status": "progress",
        "validator_kind": "fixture",
        "summary": "intermediate fixture progress is independently valid",
        "exit_code": 10,
        "reward_memory_reflection_validation": {
            "schema_version": "reward_memory_reflection_validation_v0",
            "status": "validated",
            "reflection_digest": reward_memory_reflection_digest(
                result["reward_memory_reflection_json"]
            ),
            "evidence_refs": ["artifact:fixture-validation"],
        },
    }


def test_turn_run_once_commits_independently_validated_progress(
    tmp_path: Path,
) -> None:
    plan = build_loopx_turn_plan(
        _envelope(),
        host="generic-cli",
        execution_mode="isolated-headless",
    )
    from tests.control_plane.reward_memory_host_fixture import enable_plan_memory
    enable_plan_memory(plan)

    def host_runner(request: dict[str, object]) -> dict[str, object]:
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "fixture_intermediate_progress",
            "recommended_action": "Continue the fixture",
            "next_action": "Run the next bounded fixture Turn",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "The fixture objective remains open.",
            "summary": "One intermediate fixture step passed validation.",
            "reward_memory_reflection_json": json.dumps(
                {
                    "schema_version": "turn_reward_memory_reflection_v1",
                    "status": "eligible",
                    "surface_id": "agent_workflow.turn_admission",
                    "outcome_kind": "engineering",
                    "content_summary": "Reuse the verified fixture sequence.",
                    "reasoning_summary": "The independent validator passed.",
                    "confidence": "high",
                    "evidence_refs": ["artifact:fixture-validation"],
                    "experience": {
                        "schema_version": "procedural_experience_contract_v0",
                        "applicability": ["Repeating the validated fixture sequence"],
                        "observed_outcome": (
                            "The independent validator accepted the fixture sequence."
                        ),
                        "attribution": (
                            "The result is bound to the exact fixture validation artifact."
                        ),
                        "future_behavior": {
                            "trigger": "The same fixture sequence must be repeated.",
                            "action": "Reuse the verified fixture sequence.",
                            "validation": "Run the independent fixture validator.",
                            "stop_condition": (
                                "Stop reuse when the fixture revision or validator changes."
                            ),
                        },
                        "limitations": [
                            "The sequence applies only to the validated fixture revision."
                        ],
                        "evidence_refs": ["artifact:fixture-validation"],
                    },
                }
            ),
        }

    observed_reflections: list[str] = []
    observed_settlement_evidence: list[Mapping[str, Any]] = []

    def post_settlement(
        _plan: Mapping[str, Any],
        result: Mapping[str, Any],
        settlement_evidence: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        observed_reflections.append(str(result["reward_memory_reflection_json"]))
        observed_settlement_evidence.append(settlement_evidence)
        return {
            "ok": True,
            "schema_version": "turn_reward_memory_ingest_v0",
            "status": "activated",
            "source_event_id": "fixture-event",
        }

    execution = run_loopx_turn_once(
        plan,
        host_runner=host_runner,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=10,
        execute=True,
        task_validator=lambda _plan, result: _validated_progress(result),
        writeback=lambda _result: {"ok": True, "appended": True},
        spend=lambda: {"ok": True, "appended": True, "slots": 1},
        scheduler=lambda _spend: {
            "disposition": "outer_controller_owned",
            "completed": True,
            "acknowledged": False,
            "apply_needed": False,
        },
        post_settlement=post_settlement,
    )

    assert execution["status"] == "committed"
    assert execution["validation"]["status"] == "progress"
    assert execution["validation"]["exit_code"] == 10
    assert execution["quota_slot_spend_count"] == 1
    assert execution["post_settlement"]["status"] == "activated"
    assert len(observed_reflections) == 1
    assert observed_settlement_evidence == [
        {
            "schema_version": "turn_post_settlement_evidence_v0",
            "task_validation": execution["validation"],
            "writeback": {"ok": True, "appended": True},
            "quota_spend": {"ok": True, "appended": True, "slots": 1},
            "previous_post_settlement": {},
        }
    ]
    assert loopx_turn_execution_committed(execution) is True

    replay = run_loopx_turn_once(
        plan,
        host_runner=host_runner,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=10,
        execute=True,
        task_validator=lambda _plan, result: _validated_progress(result),
        writeback=lambda _result: {"ok": True, "appended": True},
        spend=lambda: {"ok": True, "appended": True, "slots": 1},
        scheduler=lambda _spend: {
            "disposition": "outer_controller_owned",
            "completed": True,
            "acknowledged": False,
            "apply_needed": False,
        },
        post_settlement=post_settlement,
    )
    assert replay["replayed"] is True
    assert replay["post_settlement"]["status"] == "activated"
    assert len(observed_reflections) == 1
    assert len(observed_settlement_evidence) == 1


def test_turn_run_once_cli_rejects_unproven_host_claim_before_writeback(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    host_project = project / "isolated-host-workspace"
    host_project.mkdir()
    host_script = """
import json
import sys
request = json.load(sys.stdin)
json.dump({
    "schema_version": "loopx_turn_result_v0",
    "turn_key": request["turn_key"],
    "result_kind": "validated_progress",
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "unproven_fixture_progress",
    "recommended_action": "Continue the public fixture",
    "next_action": "Run the next public fixture check",
    "delivery_batch_scale": "implementation",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "The fixture objective remains unchanged.",
    "summary": "The host claims a missing artifact."
}, sys.stdout)
"""
    validation_script = """
import json
import pathlib
import sys
json.load(sys.stdin)
raise SystemExit(0 if pathlib.Path("claimed-artifact.txt").is_file() else 9)
"""
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    before_state = state_path.read_text(encoding="utf-8")
    output = io.StringIO()

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "run-once",
                "--host",
                "generic-cli",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--project",
                str(host_project),
                "--host-adapter-request-schema", "loopx_turn_host_request_v1",
                "--host-command-json",
                json.dumps([sys.executable, "-c", host_script]),
                "--validation-command-json",
                json.dumps([sys.executable, "-c", validation_script]),
                "--validation-failure-kind",
                "replan_required",
                "--no-global-sync",
                "--execute",
            ]
        )

    payload = json.loads(output.getvalue())
    assert exit_code == 1, payload
    assert payload["status"] == "failed"
    assert payload["result_kind"] == "validation_failed"
    assert payload["validation"]["status"] == "failed"
    assert payload["validation"]["recovery_kind"] == "replan_required"
    assert payload["validation"]["exit_code"] == 9
    assert payload["effects"]["host_invoked"] is True
    assert payload["effects"]["state_written"] is False
    assert payload["effects"]["quota_spent"] is False
    assert state_path.read_text(encoding="utf-8") == before_state
    assert not (runtime / "goals" / "loopx-turn-fixture" / "runs").exists()


@pytest.mark.parametrize(
    "result_kind", ["validated_progress", "repair_required", "replan_required"]
)
@pytest.mark.parametrize("verified_source", [False, True])
def test_turn_run_once_cli_uses_built_in_codex_host_and_typed_writeback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result_kind: str,
    verified_source: bool,
) -> None:
    from copy import deepcopy
    from loopx.cli_commands.turn import compose_turn_decision as real_compose_turn_decision
    from loopx.cli_commands.turn_run_once import (
        refresh_state_run as real_refresh_state_run,
        spend_quota_slot as real_spend_quota_slot,
    )

    project, runtime, registry = _write_live_fixture(tmp_path)
    state_path = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    )
    state_path.write_text(
        state_path.read_text(encoding="utf-8").replace(
            "priority=P0 -->",
            "task_repository=git:example.invalid/loopx/turn-fixture priority=P0 -->",
        ),
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "--initial-branch", "main", str(project)],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "remote",
            "add",
            "origin",
            "https://example.invalid/loopx/turn-fixture.git",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    refresh_workspace_paths: list[Path | None] = []
    spend_workspace_paths: list[Path | None] = []
    refresh_todo_ids: list[str] = []

    def adaptive_turn_decision(source: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
        # Build the stale-selection scenario before signing either projection.
        # The adaptive primary, not the provisional selection, owns writeback.
        decision = deepcopy(source)
        # This pre-orchestration selection is not a verified completion source.
        # Preserve the historical unverified-selection case; claiming verified
        # text for a different Todo must still reject in captured_todo_text_sha256.
        if not verified_source:
            decision["interaction_contract"]["agent_channel"]["work_context"].pop(
                "selected_todo_text_verified", None
            )
        decision["selected_todo"] = {
            "todo_id": "todo_stale_selection",
            "text": "A stale pre-orchestration selection",
        }
        decision["task_orchestration_contract"] = {
            "schema_version": "task_orchestration_contract_v2",
            "mode": "adaptive",
            "primary_todo_id": "todo_fixture0001",
            "eligible_child_lanes": [],
        }
        return real_compose_turn_decision(decision, **kwargs)

    def recording_refresh_state_run(*args: object, **kwargs: object) -> dict[str, object]:
        refresh_workspace_paths.append(kwargs.get("delivery_workspace_path"))
        refresh_todo_ids.append(str(kwargs.get("todo_id") or ""))
        return real_refresh_state_run(*args, **kwargs)

    def recording_spend_quota_slot(*args: object, **kwargs: object) -> dict[str, object]:
        spend_workspace_paths.append(kwargs.get("workspace_path"))
        return real_spend_quota_slot(*args, **kwargs)

    host_calls: list[str] = []

    def fake_codex_host(request: dict[str, object], **_kwargs: object) -> dict[str, object]:
        host_calls.append(str(request["turn_key"]))
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": result_kind,
            "completed_phases": ["host_execute", "typed_result"],
            "classification": f"fixture_{result_kind}",
            "recommended_action": "Apply the typed follow-up",
            "next_action": "Run one revised public fixture check",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "The fixture objective remains unchanged.",
            "summary": "One public fixture advanced.",
        }

    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.run_codex_cli_host",
        fake_codex_host,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.turn.compose_turn_decision",
        adaptive_turn_decision,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.refresh_state_run",
        recording_refresh_state_run,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.spend_quota_slot",
        recording_spend_quota_slot,
    )
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "turn",
                "run-once",
                "--goal-id",
                "loopx-turn-fixture",
                "--agent-id",
                "codex-fixture",
                "--host",
                "codex-cli",
                "--project",
                str(project),
                "--validation-command-json",
                json.dumps(
                    [
                        sys.executable,
                        "-c",
                        "import json, sys; json.load(sys.stdin)",
                    ]
                ),
                "--no-global-sync",
                "--execute",
            ]
        )

    payload = json.loads(output.getvalue())
    if verified_source:
        assert exit_code == 1, payload
        assert "Turn task source does not match" in payload["error"]
        assert not host_calls and not refresh_workspace_paths and not spend_workspace_paths
        return
    assert len(host_calls) == 1
    assert exit_code == 0, payload
    assert payload["host"] == {"executable": "built-in", "kind": "codex-cli"}
    assert payload["effects"]["state_written"] is True
    assert payload["effects"]["quota_spent"] is True
    assert refresh_workspace_paths == [project]
    assert spend_workspace_paths == [project]
    assert refresh_todo_ids == ["todo_fixture0001"]
    state = (
        project
        / ".codex"
        / "goals"
        / "loopx-turn-fixture"
        / "ACTIVE_GOAL_STATE.md"
    ).read_text(encoding="utf-8")
    journal_path = runtime / "goals" / "loopx-turn-fixture" / "turns" / (
        payload["resume_turn_key"].removeprefix("sha256:") + ".json"
    )
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert journal["host_result"]["next_action"] == "Run one revised public fixture check"
    assert journal["host_result"]["recommended_action"] != journal["host_result"]["next_action"]
    assert "Run one revised public fixture check" not in state
    assert journal["host_result"]["summary"] == "One public fixture advanced."
    assert "One%20public%20fixture%20advanced" not in state


@pytest.mark.parametrize("memory_path", ["callback", "owned", "owned_lost_reply", "ordinary_validator"])
@pytest.mark.parametrize("host_kind", ["codex-cli", "dsh", "generic-cli"])
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_turn_run_once_host_wires_validated_reflection_post_settlement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_kind: str,
    provider: str,
    memory_path: str,
) -> None:
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    from tests.control_plane.reward_memory_host_fixture import enable_live_memory
    enable_live_memory(registry, validated_ingest=memory_path != "callback")
    reflection = json.dumps(
        {
            "schema_version": "turn_reward_memory_reflection_v1",
            "status": "eligible",
            "surface_id": "agent_workflow.turn_admission",
            "outcome_kind": "engineering",
            "content_summary": "Reuse the validated Codex CLI sequence.",
            "reasoning_summary": "The independent validator passed.",
            "confidence": "high",
            "evidence_refs": ["receipt:codex-cli-validator"],
            "experience": {
                "schema_version": "procedural_experience_contract_v0",
                "applicability": ["Running the validated Codex CLI sequence"],
                "observed_outcome": (
                    "The independent validator accepted the Codex CLI sequence."
                ),
                "attribution": "The outcome is bound to the exact validator receipt.",
                "future_behavior": {
                    "trigger": "The same Codex CLI sequence is considered again.",
                    "action": "Reuse the validated Codex CLI sequence.",
                    "validation": "Require the exact Codex CLI validator receipt.",
                    "stop_condition": (
                        "Stop reuse when the sequence or validator revision changes."
                    ),
                },
                "limitations": [
                    "The result applies only to the validated CLI sequence."
                ],
                "evidence_refs": ["receipt:codex-cli-validator"],
            },
        },
        separators=(",", ":"),
    )
    validator = project / "validate_codex_cli_reflection.py"
    validator.write_text(
        "import hashlib, json, sys\n"
        "result = json.load(sys.stdin)\n"
        "reflection = json.loads(result['reward_memory_reflection_json'])\n"
        "canonical = json.dumps(reflection, sort_keys=True, separators=(',', ':'))\n"
        "json.dump({\n"
        "  'schema_version': 'reward_memory_reflection_validation_v0',\n"
        "  'status': 'validated',\n"
        "  'reflection_digest': 'sha256:' + hashlib.sha256(canonical.encode()).hexdigest(),\n"
        "  'evidence_refs': reflection['evidence_refs'],\n"
        "}, sys.stdout)\n",
        encoding="utf-8",
    )

    def fake_codex_host(
        request: Mapping[str, Any],
        **_kwargs: object,
    ) -> dict[str, object]:
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "validated_progress",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "codex_cli_reward_memory_progress",
            "recommended_action": "Continue the public fixture",
            "next_action": "Run the next bounded fixture Turn",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "The fixture objective remains open.",
            "summary": "One Codex CLI fixture step passed validation.",
            "work_evidence": ["artifact:fixture-host-result"],
            "validation_evidence": ["check:fixture-independent-validator"],
            "reward_memory_reflection_json": reflection,
        }

    from loopx.capabilities import reward_memory
    from tests.capabilities.test_reward_memory_ingestion import FakeProvider
    actual_ingest = reward_memory.run_configured_turn_outcome_ingest_fail_open
    memory_provider = FakeProvider()
    observed: list[dict[str, Any]] = []

    def fake_ingest(**kwargs: object) -> dict[str, object]:
        observed.append(dict(kwargs))
        if memory_path != "callback":
            receipt = actual_ingest(**kwargs, provider=memory_provider)
            if memory_path == "owned_lost_reply" and len(observed) == 1:
                # The memory owner committed, but its caller lost the response.
                raise OSError("provider owner response lost before Turn receipt")
            return receipt
        return {
            "ok": True,
            "schema_version": "turn_reward_memory_ingest_v0",
            "status": "activated",
            "host_wiring": "codex_cli_turn_post_settlement",
            "provider_sync_count": 1,
            "exact_readback_verified": True,
        }

    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.run_codex_cli_host",
        fake_codex_host,
    )
    monkeypatch.setattr(
        (
            "loopx.capabilities.reward_memory."
            "run_configured_turn_outcome_ingest_fail_open"
        ),
        fake_ingest,
    )
    host_args = ["--host", host_kind]
    if host_kind == "dsh":
        runner = tmp_path / "reflection_runner.py"
        candidate = fake_codex_host({"turn_key": "unused"})
        runner.write_text(
            "import json\n"
            "def run_dsh_turn(**kwargs):\n"
            f"    return {json.dumps(candidate)!r}\n",
            encoding="utf-8",
        )
        host_args += ["--dsh-runner", str(runner), "--dsh-home", str(tmp_path / "dsh-home")]
    elif host_kind == "generic-cli":
        runner = tmp_path / "generic_reflection_runner.py"
        candidate = fake_codex_host({"turn_key": "unused"})
        runner.write_text(
            "import json, sys\n"
            "request = json.load(sys.stdin)\n"
            f"result = json.loads({json.dumps(candidate)!r})\n"
            "result['turn_key'] = request['turn_key']\n"
            "json.dump(result, sys.stdout)\n",
            encoding="utf-8",
        )
        host_args += ["--host-adapter-request-schema", "loopx_turn_host_request_v1",
                      "--host-adapter-command-json", json.dumps([sys.executable, str(runner)])]
    args = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "run-once",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        *host_args,
        "--project",
        str(project),
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "pass"] if memory_path == "ordinary_validator" else [sys.executable, str(validator)]),
        "--no-global-sync",
        "--execute",
    ]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(args)

    payload = json.loads(output.getvalue())
    assert exit_code == 0, payload
    receipt = payload["post_settlement"]["results"]["reward-memory.outcome-ingest"]
    if memory_path == "owned_lost_reply":
        assert receipt["status"] == "runtime_unavailable", receipt
        assert receipt["external_writes_performed"] is None
        assert memory_provider.sync_calls == memory_provider.retrieve_calls == 1
    elif memory_path == "owned":
        assert receipt["status"] == "activated", receipt
        assert receipt["exact_readback_verified"] is True
        assert memory_provider.sync_calls == 1
        assert memory_provider.retrieve_calls == 1
    elif memory_path == "ordinary_validator":
        assert receipt["status"] == "evidence_validation_required", receipt
        assert receipt["external_writes_performed"] is False
        assert memory_provider.sync_calls == memory_provider.retrieve_calls == 0
    else:
        assert receipt == {
        "ok": True,
        "schema_version": "turn_reward_memory_ingest_v0",
        "status": "activated",
        "host_wiring": "codex_cli_turn_post_settlement",
        "provider_sync_count": 1,
        "exact_readback_verified": True,
    }
    assert len(observed) == 1
    assert observed[0]["host_result"]["reward_memory_reflection_json"] == reflection
    evidence = observed[0]["settlement_evidence"]
    if memory_path != "ordinary_validator":
        assert evidence["task_validation"]["reward_memory_reflection_validation"]["status"] == "validated"
    else:
        assert "reward_memory_reflection_validation" not in evidence["task_validation"]
    assert evidence["writeback"]["appended"] is True
    assert evidence["quota_spend"]["appended"] is True

    # The terminal Turn remains immutable. Each resume can read the capability
    # owner's durable receipt, without repeating provider IO or settlement.
    journal_path = runtime / "goals" / "loopx-turn-fixture" / "turns" / (
        payload["resume_turn_key"].removeprefix("sha256:") + ".json"
    )
    terminal_journal = journal_path.read_bytes()
    for _ in range(2):
        replay_output = io.StringIO()
        with contextlib.redirect_stdout(replay_output):
            replay_code = cli_main([*args, "--resume-turn-key", payload["resume_turn_key"]])
        replay = json.loads(replay_output.getvalue())
        assert replay_code == 0, replay
        assert replay["replayed"] is True
        assert not any(replay["effects"].values())
        assert journal_path.read_bytes() == terminal_journal
        assert replay["post_settlement"] == payload["post_settlement"]
        if memory_path == "owned_lost_reply":
            recovered = replay["post_settlement_recovery"]["results"]["reward-memory.outcome-ingest"]
            assert recovered["status"] == "activated", recovered
            assert recovered["deduplicated"] is True
            assert recovered["sidecar_receipt_reused"] is True
            assert recovered["external_writes_performed"] is False
        else:
            assert "post_settlement_recovery" not in replay
        assert memory_provider.sync_calls == memory_provider.retrieve_calls == (0 if memory_path in {"callback", "ordinary_validator"} else 1)
    assert len(observed) == (3 if memory_path == "owned_lost_reply" else 1)


def test_turn_run_once_cli_resumes_session_from_recoverable_failed_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path)
    session_available = False
    session_actions: list[str] = []
    session_binding_calls = 0
    session_sources: list[dict[str, object]] = []

    def fake_session_binding(
        _runtime_root: Path,
        **_kwargs: object,
    ) -> dict[str, str] | None:
        nonlocal session_binding_calls
        session_binding_calls += 1
        assert "turn_envelope" not in _kwargs
        source = _kwargs.get("work_contract")
        assert isinstance(source, dict)
        assert source.get("schema_version") == "loopx_turn_envelope_v1"
        assert source.get("goal_id") == "loopx-turn-fixture"
        session_sources.append(source)
        if not session_available:
            return None
        return {
            "schema_version": LOOPX_TURN_SESSION_BINDING_SCHEMA_VERSION,
            "goal_id": "loopx-turn-fixture",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        }

    def fake_codex_host(
        request: dict[str, object],
        **_kwargs: object,
    ) -> dict[str, object]:
        nonlocal session_available
        session = request["session"]
        assert isinstance(session, dict)
        session_actions.append(str(session["action"]))
        if len(session_actions) == 1:
            session_available = True
            raise BuiltInHostError(
                "codex_cli_timeout",
                recovery_kind="resume_session",
            )
        return {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": request["turn_key"],
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
        }

    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.codex_cli.codex_cli_session_binding",
        fake_session_binding,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.codex_cli_session_binding",
        fake_session_binding,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.run_codex_cli_host",
        fake_codex_host,
    )
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "run-once",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--host",
        "codex-cli",
        "--project",
        str(project),
        "--no-global-sync",
        "--execute",
    ]

    failed_output = io.StringIO()
    with contextlib.redirect_stdout(failed_output):
        failed_exit_code = cli_main(argv)
    failed = json.loads(failed_output.getvalue())

    recovered_output = io.StringIO()
    with contextlib.redirect_stdout(recovered_output):
        recovered_exit_code = cli_main(
            [
                *argv[:-1],
                "--resume-turn-key",
                failed["resume_turn_key"],
                "--retry-failed-turn",
                "--execute",
            ]
        )
    recovered = json.loads(recovered_output.getvalue())

    assert failed_exit_code == 1
    assert failed["reason"] == "codex_cli_timeout"
    assert recovered_exit_code == 0, recovered
    assert recovered["status"] == "stopped"
    assert recovered["quota_slot_spend_count"] == 0
    assert session_actions == ["start_new", "resume"]
    # A journal resume resolves the saved Turn before consulting Codex session
    # state.  Rebuilding a binding from the fresh decision can fail after the
    # selected Todo has already completed and disappeared from the live route.
    assert session_binding_calls == 2
    assert session_sources[0] == session_sources[1]


@pytest.mark.parametrize("replacement_stage", ["before_retry", "before_launch"])
def test_failed_codex_turn_cannot_resume_a_replacement_native_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replacement_stage: str,
) -> None:
    from loopx.control_plane.runtime.document_io import atomic_write_private_json
    from tests.test_loopx_turn_codex_cli import _fake_codex

    project, runtime, registry = _write_live_fixture(tmp_path)
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    monkeypatch.setenv("FAKE_CODEX_FAILURE_CATEGORY", "capacity-stderr")
    argv = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--codex-bin", str(executable), "--project", str(project),
        "--no-global-sync", "--execute",
    ]

    def invoke(extra: list[str]) -> tuple[int, dict[str, object]]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = cli_main([*argv, *extra])
        return exit_code, json.loads(output.getvalue())

    failed_code, failed = invoke([])
    assert failed_code == 1 and failed["reason"] == "codex_cli_provider_overloaded"
    journal = _turn_journal(runtime)
    witness = journal["host_recovery"]
    assert isinstance(witness, dict) and witness["native_session_sha256"]
    [binding_path] = (runtime / "goals" / "loopx-turn-fixture" / "turn-sessions").glob("*.json")
    original = json.loads(binding_path.read_text())

    def replace() -> None:
        atomic_write_private_json(binding_path, {**original, "session_id": "newer-session"})

    if replacement_stage == "before_retry":
        replace()
    else:
        native_host = turn_run_once_command.run_codex_cli_host

        def replace_and_launch(request, **options):
            replace()
            return native_host(request, **options)

        monkeypatch.setattr(turn_run_once_command, "run_codex_cli_host", replace_and_launch)

    retry = ["--resume-turn-key", str(failed["resume_turn_key"]), "--retry-failed-turn"]
    retry_code, _ = invoke(retry)
    assert retry_code != 0
    assert len(log.read_text().splitlines()) == 1
    assert _turn_journal(runtime)["host_recovery"] == witness
    second_code, _ = invoke(retry)
    assert second_code != 0
    assert len(log.read_text().splitlines()) == 1
    assert json.loads(binding_path.read_text())["session_id"] == "newer-session"
    assert _turn_journal(runtime)["host_attempt_count"] == (1 if replacement_stage == "before_retry" else 2)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("refusal", ["invalid_json", "invalid_argv", "interval_wait"])
def test_builtin_claim_preflight_refusal_preserves_lease_receipts_and_journal(
    tmp_path, monkeypatch, provider, refusal,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from loopx.rollout_event_log import rollout_event_log_path

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra_agent_todo_lines=(
            "- [ ] [P1] Advance the next independent fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ),
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*route, *arguments])
        return code, json.loads(output.getvalue())

    command = ["turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
               "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
               "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
               "--codex-sandbox", "read-only", "--no-global-sync", "--execute"]
    validator = json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"])
    if refusal == "interval_wait":
        code, policy = invoke(["automation-cadence", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--min-interval-minutes", "1440", "--expected-revision", "0",
            "--owner-reference", "fixture-owner", "--execute"])
        assert code == 0, policy
        code, first = invoke([*command, "--todo-id", "todo_fixture0001", "--turn-instance-id", "first-start",
                              "--validation-command-json", validator])
        assert code == 0 and first["status"] == "committed", first
        rejected_validator = validator
    else:
        rejected_validator = "{" if refusal == "invalid_json" else json.dumps([1])
    lease_command = ["task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0002"]
    _, before_lease = invoke(lease_command)
    assert before_lease["lease"] is None and before_lease["active"] is False
    event_path = rollout_event_log_path(runtime, "loopx-turn-fixture")
    before_events = event_path.read_bytes() if event_path.exists() else b""
    before_host = log.read_bytes() if log.exists() else b""
    journal_root = runtime / "goals" / "loopx-turn-fixture" / "turns"
    before_journals = {p.name: p.read_bytes() for p in journal_root.glob("*.json")}
    code, result = invoke([*command, "--todo-id", "todo_fixture0002", "--turn-instance-id", "refused-start",
                          "--validation-command-json", rejected_validator])
    assert code == 1, result
    if refusal == "interval_wait":
        assert result["status"] == "interval_wait", result
        assert result["admission"]["next_eligible_at_ms"] > 0
    assert all(value is False for value in result["effects"].values()), result
    _, after_lease = invoke(lease_command)
    assert after_lease["lease"] is None and after_lease["active"] is False
    assert (event_path.read_bytes() if event_path.exists() else b"") == before_events
    assert (log.read_bytes() if log.exists() else b"") == before_host
    assert {p.name: p.read_bytes() for p in journal_root.glob("*.json")} == before_journals


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("resume_when", [None, "resume_at:2000-01-01T00:00:00Z"], ids=["no-wait", "due-timer"])
def test_claim_ack_loss_before_journal_resumes_the_original_cadence_reservation(
    tmp_path, monkeypatch, provider, resume_when,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from loopx.control_plane.turn_driver import codex_execution_preparation
    from loopx.rollout_event_log import rollout_event_log_path

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        todo_metadata_extra=f"resume_when={resume_when}" if resume_when else "",
    )
    binary, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*route, *arguments])
        return code, json.loads(output.getvalue())

    code, policy = invoke(["automation-cadence", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--min-interval-minutes", "1440", "--expected-revision", "0", "--owner-reference", "fixture-owner", "--execute"])
    assert code == 0, policy
    command = ["turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--project", str(project), "--codex-bin", str(binary),
        "--codex-model", "fixture-model", "--codex-reasoning-effort", "high", "--codex-sandbox", "read-only",
        "--no-global-sync", "--execute", "--turn-instance-id", "interrupted-preparation",
        "--validation-command-json", json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"])]
    claim = codex_execution_preparation._run_json
    claims = 0

    def lose_claim_ack(*args, **kwargs):
        nonlocal claims
        claim(*args, **kwargs)
        claims += 1
        raise RuntimeError("injected lost acknowledgement after the ordinary claim")

    monkeypatch.setattr(codex_execution_preparation, "_run_json", lose_claim_ack)
    code, interrupted = invoke(command)
    assert code == 1 and interrupted["error_code"] == "turn_execution_preparation_claim_failed", interrupted
    assert interrupted["effects"] == {
        "host_invoked": False, "state_written": None, "quota_spent": False, "scheduler_acknowledged": False,
    }
    assert not log.exists()
    assert not list((runtime / "goals/loopx-turn-fixture/turns").glob("*.json"))
    lease_command = ["task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    _, lease = invoke(lease_command)
    assert lease["active"] is True
    monkeypatch.setattr(codex_execution_preparation, "_run_json", claim)
    code, recovered = invoke(command)
    assert code == 0 and recovered["status"] == "committed", recovered
    assert claims == 1 and len(log.read_text().splitlines()) == 1
    _, recovered_lease = invoke(lease_command)
    assert recovered_lease["lease"] == lease["lease"]
    rows = [json.loads(line) for line in rollout_event_log_path(runtime, "loopx-turn-fixture").read_text().splitlines()]
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1
    # Fresh planning is not journal recovery. It may refuse the settled Turn,
    # but cannot repeat its confirmed Host; resume uses the recorded key.
    invoke(command)
    assert len(log.read_text().splitlines()) == 1
    resume_command = [item for index, item in enumerate(command)
                      if item != "--turn-instance-id" and (index == 0 or command[index - 1] != "--turn-instance-id")]
    code, replay = invoke([*resume_command, "--resume-turn-key", recovered["resume_turn_key"]])
    assert code == 0 and replay["replayed"] is True, replay
    assert all(value is False for value in replay["effects"].values()), replay
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("handoff_mode", ["soft_claim", "hard_lease"])
def test_first_bound_receipt_freezes_due_timer_after_identityless_discovery(
    tmp_path, monkeypatch, provider, handoff_mode,
):
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    due = "resume_at:2000-01-01T00:00:00Z"
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode=handoff_mode, todo_metadata_extra=f"resume_when={due}",
        extra_agent_todo_lines=(
            "- [ ] [P0] Advance another public fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P0 -->",
        ),
    )
    binary, host_log = _fake_codex(tmp_path)
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CODEX_THREAD_ID", "multi-candidate-fixture")
    monkeypatch.setenv("FAKE_CODEX_LOG", str(host_log))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    location = {"registry_path": registry, "runtime_root": runtime, "cwd": project}
    goal, agent, todo = "loopx-turn-fixture", "codex-fixture", "todo_fixture0001"
    scope = ("--goal-id", goal, "--agent-id", agent)
    turn = "after-multi-candidate-discovery"
    log = rollout_event_log_path(runtime, goal)

    code, discovered = run_json_cli_result(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        *scope, "--turn-instance-id", turn, **location,
    )
    assert code == 0 and discovered["should_run"] is True, discovered
    before = [row for row in load_rollout_events(log) if row.get("run_id") == turn]
    assert len(before) == 1 and before[0]["event_kind"] == "quota_should_run"
    assert not before[0]["details"].get("todo_id") and not before[0]["details"].get("settlement_effect_id")
    assert not host_log.exists()

    execute = ("turn", "run-once", *scope, "--host", "codex-cli", "--project", str(project),
               "--codex-bin", str(binary), "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
               "--codex-sandbox", "read-only", "--no-global-sync", "--execute",
               "--validation-command-json", json.dumps([sys.executable, "-c", "import sys; sys.stdin.read()"]))
    code, completed = run_json_cli_result(
        *execute, "--todo-id", todo, "--turn-instance-id", turn, **location,
    )
    assert code == 0 and completed["status"] == "committed", completed
    code, replayed = run_json_cli_result(*execute, "--resume-turn-key", completed["resume_turn_key"], **location)
    assert code == 0 and replayed["replayed"] is True, replayed
    assert all(value is False for value in replayed["effects"].values()), replayed
    assert len(host_log.read_text().splitlines()) == 1
    rows = load_rollout_events(log)
    bound = next(
        row["details"] for row in rows if row["event_kind"] == "quota_should_run"
        and row.get("run_id") == turn and row["details"].get("todo_id") == todo
    )
    assert bound["admission_resume_when"] == due and bound["admission_resume_ready"] is True
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("guard_entry", ["loopx.entrypoint", "loopx.cli"])
def test_concurrent_guard_cannot_reserve_the_other_todos_start(
    tmp_path, monkeypatch, provider, guard_entry,
):
    import subprocess
    import time
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from loopx.cli_commands import turn_cadence

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, handoff_mode="hard_lease",
        extra_agent_todo_lines=(
            "- [ ] [P1] Complete the concurrent second fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open task_class=advancement_task "
            "action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ))
    binary, log = _fake_codex(tmp_path)
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*prefix, *arguments])
        return code, json.loads(output.getvalue())

    code, policy = invoke(["automation-cadence", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--min-interval-minutes", "1440", "--expected-revision", "0", "--owner-reference", "fixture-owner", "--execute"])
    assert code == 0, policy
    make = turn_cadence.managed_cadence_start
    guard = None
    guard_reply = None
    ready = tmp_path / "guard-ready"

    def with_competing_guard(**kwargs):
        cadence = make(**kwargs)

        def admit(identity):
            nonlocal guard, guard_reply
            admission = cadence.admit(identity)
            if guard is None and admission.get("admitted") is True:
                arguments = [*prefix, "quota", "should-run", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                    "--todo-id", "todo_fixture0001", "--turn-instance-id", "competing-start", "--context-delivery", "off"]
                script = (f"import json,sys;from pathlib import Path;from {guard_entry} import main;"
                          "Path(sys.argv[1]).write_text('ready');raise SystemExit(main(json.loads(sys.argv[2])))")
                guard = subprocess.Popen([sys.executable, "-c", script, str(ready), json.dumps(arguments)],
                    cwd=project, env=os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                deadline = time.monotonic() + 10
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert ready.exists(), "the competing CLI did not reach its entrypoint"
                try:
                    # The old unlocked ordering lets A commit here. The binding
                    # lock holds A until B has reserved its matching identity.
                    guard_reply = guard.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            return admission

        return turn_cadence.ManagedCadenceStart(admit, cadence.confirm)

    monkeypatch.setattr(turn_cadence, "managed_cadence_start", with_competing_guard)
    command = ["turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture", "--host", "codex-cli",
        "--project", str(project), "--codex-bin", str(binary), "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
        "--codex-sandbox", "read-only", "--no-global-sync", "--execute", "--turn-instance-id", "competing-start",
        "--validation-command-json", json.dumps([sys.executable, "-c", "import sys;sys.stdin.read()"])]
    try:
        code_b, result_b = invoke([*command, "--todo-id", "todo_fixture0002"])
        assert guard is not None
        if guard_reply is None:
            guard_reply = guard.communicate(timeout=20)
        if code_b == 0:
            assert result_b["status"] == "committed", result_b
            # Guard readback is not execution authority. A conflicting start
            # must still refuse, including a guard's existing-receipt replay.
            code_a, result_a = invoke([*command, "--todo-id", "todo_fixture0001"])
            assert code_a == 1, result_a
            unclaimed_todo = "todo_fixture0001"
        else:
            assert guard.returncode == 0, guard_reply
            code_a, result_a = invoke([*command, "--todo-id", "todo_fixture0001"])
            assert code_a == 0 and result_a["status"] == "committed", {
                "loser": result_b, "winner_status": result_a.get("status"), "winner_admission": result_a.get("admission")}
            unclaimed_todo = "todo_fixture0002"
        _, unclaimed = invoke(["task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", unclaimed_todo])
        assert unclaimed["active"] is False and unclaimed["lease"] is None
        assert len(log.read_text().splitlines()) == 1
    finally:
        if guard is not None and guard.poll() is None:
            guard.kill()
            guard.communicate(timeout=5)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_settled_turn_does_not_reclaim_a_released_todo(tmp_path, monkeypatch, provider):
    from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
    from tests.test_loopx_turn_codex_cli import _fake_codex

    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, handoff_mode="hard_lease")
    binary, log = _fake_codex(tmp_path)
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(arguments, *, location=prefix):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*location, *arguments])
        return code, json.loads(output.getvalue())

    command = ["turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture", "--host", "codex-cli",
        "--project", str(project), "--codex-bin", str(binary), "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
        "--codex-sandbox", "read-only", "--no-global-sync", "--execute", "--turn-instance-id", "settled-preparation",
        "--validation-command-json", json.dumps([sys.executable, "-c", "import sys;sys.stdin.read()"])]
    code, first = invoke(command)
    assert code == 0 and first["status"] == "committed", first
    inspection = ["task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    _, lease = invoke(inspection)
    code, released = invoke(["task-lease", "release", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001",
        "--owner", "codex-fixture", "--idempotency-key", lease["lease"]["idempotency_key"],
        "--expected-version", str(lease["lease"]["version"])])
    assert code == 0, released
    _, before = invoke(inspection)
    code, guard = invoke(["quota", "should-run", "--codex-app", "--context-delivery", "off",
                          "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
                          "--turn-instance-id", "settled-preparation"])
    assert code == 0 and guard["effective_action"] == "unsettled_host_turn_recovery", guard
    for channel in (guard, guard["interaction_contract"]["agent_channel"], guard["interaction_contract"]["cli_channel"]):
        assert "execution_preparation" not in channel
    code, refused = invoke(command)
    assert code == 1 and f"--resume-turn-key {first['resume_turn_key']}" in refused["error"], refused
    assert "--resume-turn-instance-id" not in render_loopx_turn_execution_markdown(refused)
    assert refused["resume_turn_instance_id"] == "settled-preparation"
    assert refused["resume_turn_key"] == first["resume_turn_key"]
    assert refused["unsettled_host_turn_recovery"]["repair"] == "durable_writeback"
    assert any("checkpoint-context" in action for action in refused["next_cli_actions"])
    assert "claim_command" not in refused and all(value is False for value in refused["effects"].values())
    _, after = invoke(inspection)
    assert after["active"] is False and after["lease"] == before["lease"]
    assert len(log.read_text().splitlines()) == 1
    resume = [item for index, item in enumerate(command)
              if item != "--turn-instance-id" and (index == 0 or command[index - 1] != "--turn-instance-id")]
    code, replay = invoke([*resume, "--resume-turn-instance-id", refused["resume_turn_instance_id"]])
    assert code == 0 and replay["replayed"] is True, replay
    assert replay["resume_turn_key"] == first["resume_turn_key"]
    assert all(value is False for value in replay["effects"].values())
    _, replayed_lease = invoke(inspection)
    assert replayed_lease["active"] is False and replayed_lease["lease"] == before["lease"]
    # An unavailable or ambiguous journal must not displace the authoritative
    # checkpoint action with a guessed locator or an error from the lookup.
    with monkeypatch.context() as patch:
        from loopx.control_plane.turn_driver import journal_store

        def conflicting_history(*args, **kwargs):
            raise ValueError("ambiguous original journal")

        patch.setattr(journal_store, "find_loopx_turn_key_by_instance", conflicting_history)
        code, held = invoke(command)
        assert code == 1 and held["next_cli_actions"] == refused["next_cli_actions"]
        assert "resume_turn_key" not in held and "resume_turn_instance_id" not in held
        assert "--resume-turn-instance-id" not in render_loopx_turn_execution_markdown(held)
        assert all(value is False for value in held["effects"].values())
    # A restored archive can contain one valid journal for another Todo at
    # this same wake while the original quota receipt survives.
    other_project, other_runtime, other_registry = _write_live_fixture(
        tmp_path / "other", provider=provider, todo_id="todo_fixture0002", handoff_mode="hard_lease",
    )
    other_command = [str(other_project) if value == str(project) else value for value in command]
    with monkeypatch.context() as patch:
        patch.setenv("FAKE_CODEX_LOG", str(tmp_path / "other-host.log"))
        code, other = invoke(other_command, location=["--registry", str(other_registry),
                            "--runtime-root", str(other_runtime), "--format", "json"])
    assert code == 0 and other["status"] == "committed", other
    journal_dir = Path("goals/loopx-turn-fixture/turns")
    original_journal, = (runtime / journal_dir).glob("*.json")
    other_journal, = (other_runtime / journal_dir).glob("*.json")
    alternate = json.loads(other_journal.read_bytes())
    assert alternate["plan"]["transaction"]["settlement_plan"]["identity"]["todo_id"] == "todo_fixture0002"
    original_bytes = original_journal.read_bytes()
    original_journal.unlink()
    restored = original_journal.with_name(other_journal.name)
    restored.write_bytes(other_journal.read_bytes())
    # The command printed before the archive changed must never resolve to B.
    code, stale = invoke([*resume, "--resume-turn-key", refused["resume_turn_key"]])
    assert code == 1 and not stale.get("replayed"), stale
    code, mismatched = invoke(command)
    assert code == 1 and mismatched["unsettled_host_turn_recovery"]["binding_id"] == "todo_fixture0001"
    assert "resume_turn_key" not in mismatched and "resume_turn_instance_id" not in mismatched
    assert "--resume-turn-instance-id" not in render_loopx_turn_execution_markdown(mismatched)
    assert mismatched["next_cli_actions"] == refused["next_cli_actions"]
    assert all(value is False for value in mismatched["effects"].values())
    restored.unlink()
    original_journal.write_bytes(original_bytes)
    code, recovered = invoke([*resume, "--resume-turn-key", refused["resume_turn_key"]])
    assert code == 0 and recovered["resume_turn_key"] == first["resume_turn_key"] and recovered["replayed"]
    assert all(value is False for value in recovered["effects"].values())
    _, final_lease = invoke(inspection)
    assert final_lease["active"] is False and final_lease["lease"] == before["lease"]
    rows = load_rollout_events(rollout_event_log_path(runtime, "loopx-turn-fixture"))
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1
    assert len(log.read_text().splitlines()) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_claim_effect_remains_visible_when_codex_is_unavailable(tmp_path, monkeypatch, provider):
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, handoff_mode="hard_lease")
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([*prefix, "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
            "--host", "codex-cli", "--project", str(project), "--codex-bin", str(tmp_path / "missing-codex"),
            "--codex-model", "fixture-model", "--no-global-sync", "--execute", "--turn-instance-id", "missing-host",
            "--validation-command-json", json.dumps([sys.executable, "-c", "import sys;sys.stdin.read()"])])
    result = json.loads(output.getvalue())
    assert code == 1 and result["effects"]["state_written"] is True, result
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = cli_main([*prefix, "task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"])
    assert code == 0 and json.loads(output.getvalue())["active"] is True
    assert result["effects"]["quota_spent"] is False


def test_uses_effect_bound_start_identity_requires_validator_for_generic_cli() -> None:
    from loopx.cli_commands.turn_cadence import uses_effect_bound_start_identity
    from loopx.control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA

    assert uses_effect_bound_start_identity("codex-cli", None) is True
    assert uses_effect_bound_start_identity("generic-cli", COMPLETE_TURN_HOST_REQUEST_SCHEMA, None) is False
    assert uses_effect_bound_start_identity("generic-cli", COMPLETE_TURN_HOST_REQUEST_SCHEMA, "") is False
    assert uses_effect_bound_start_identity(
        "generic-cli", COMPLETE_TURN_HOST_REQUEST_SCHEMA, '["python3", "-c", "pass"]',
    ) is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_ordinary_dsh_plan_rejects_operation_transport_in_sdk_file(tmp_path, monkeypatch, provider):
    import hashlib

    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    monkeypatch.chdir(project)
    lineage = {"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": "todo_fixture0001"}
    basename = hashlib.sha256(json.dumps(
        lineage, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    path = runtime / "goals" / lineage["goal_id"] / "turn-sessions" / f"{basename}.dsh-sdk.json"
    path.parent.mkdir(parents=True)
    legacy_sdk = {
        **lineage,
        "schema_version": "loopx_managed_cli_session_v1",
        "host": "dsh",
        "session_id": "saved-sdk-session",
        "session_profile_digest": "a" * 64,
    }

    def plan_action(document):
        path.write_text(json.dumps(document), encoding="utf-8")
        before = path.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            assert cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "turn", "plan", "--goal-id", lineage["goal_id"], "--agent-id", lineage["agent_id"],
                "--host", "dsh", "--execution-mode", "isolated-headless", "--include-transaction-detail",
            ]) == 0
        result = json.loads(output.getvalue())
        assert result["effects"]["host_invoked"] is False
        assert path.read_bytes() == before
        return result["session"]["action"]

    assert plan_action(legacy_sdk) == "resume"
    assert plan_action({**legacy_sdk, "operation_transport": "dsh-native-operation-tools-v0"}) == "start_new"

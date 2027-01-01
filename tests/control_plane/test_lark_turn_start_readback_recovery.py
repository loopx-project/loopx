"""Regression tests for lark.turn_start_inbox_sync readback and report selection recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from loopx.capabilities.turn_start import attach_turn_start_effects
from loopx.cli_commands import lark_inbox as lark_inbox_cli
from loopx.control_plane.capability_hooks import dispatch_turn_start_hooks
from loopx.control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from loopx.control_plane.turn_driver.loop_controller import turn_start_hook_facts

_EXPECTED_READBACK = {"ok": True, "state_written": True, "todo_write_performed": False}


def _sync_result(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "ok": True,
        "status": "observed",
        "observation_count": 1,
        "agent_read_required": True,
        "external_reads_performed": True,
        "external_writes_performed": False,
        "local_private_state_mutated": True,
        "error_code": None,
    }
    base.update(overrides)
    return base


def _admit_report_selection_recovery(tmp_path: Path, execution: dict[str, object]) -> dict[str, object]:
    binding_id, source_ref, session_id = "a" * 24, "b" * 24, "c" * 32
    goal_id = f"steward-agent-{binding_id}"
    creation = f"steward-managed:{binding_id}:{source_ref}"
    actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": goal_id,
        "goal_instance_id": None,
        "agent_id": "steward",
        "session_id": session_id,
        "source_ref": source_ref,
        "creation_operation_id": creation,
    }
    request = {
        "operation": "native_turn",
        "host": "codex-app-server",
        "actor": actor,
        "turn_instance_id": "report.cadence_lark",
        "todo_id": "todo_report",
        "validation_command": ["python", "validate.py"],
        "work_kind": "report",
        "report_window_id": "cadence_lark",
        "report_subscription_revision": "sha256:rev1",
    }
    common_refs = {"provider_ref": "lark:provider", "operator_ref": "lark:operator", "project_ref": "project:1"}
    return effect_runtime_result(
        "collaboration.steward.managed_turn.admit",
        {
            "binding": {
                "binding_id": binding_id, "context_kind": "steward", "grant": "portfolio_read",
                "enabled": True, "audience": "private", "executor_endpoint_id": "codex",
                "transport_ref": "lark:app", "managed_actor": actor, **common_refs,
            },
            "session": {
                "session_id": session_id, "goal_id": "loopx-manager", "agent_id": "codex",
                "session_mode": "managed_runtime", "status": "idle", "active_turn_id": None,
                "channel_id": f"manager.external.native.{binding_id}.{source_ref}",
                "steward_context": {"binding_id": binding_id, "source_ref": source_ref, **common_refs},
            },
            "observation": {"verified": True, "transport_ref": "lark:app",
                            "provider_ref": "lark:provider", "operator_ref": "lark:operator"},
            "workspace_path": str(tmp_path),
            "goal": {"goal_id": goal_id, "goal_instance_id": None, "workspace_path": str(tmp_path),
                     "creation_operation_id": creation, "registered_agents": ["steward"]},
            "goal_active": True,
            "queued_turn_count": 0,
            "request": request,
            "report_window": {"window_id": "cadence_lark", "subscription_revision": "sha256:rev1",
                              "goal_id": goal_id, "agent_id": "steward"},
            "report_subscription": {"enabled": True, "profile_preset": "portfolio-progress",
                                    "route_ref": f"steward-private:{binding_id}:{source_ref}",
                                    "effective_revision": "sha256:rev1"},
            "report_todo": {"todo_id": "todo_report", "target_key": "cadence_lark",
                            "claimed_by": "steward", "action_kind": "generate_periodic_report", "status": "open"},
            "report_selection_recovery": {
                "original": {
                    "session_id": session_id, "status": "completed", "origin": "native_loopx",
                    "loopx_execution": True, "delta_count": 0, "upstream_turn_id": None,
                    "loopx_request": request, "response": {"native_loopx": execution},
                },
                "generation_present": False,
            },
        },
    )


def _selection_deferral() -> dict[str, object]:
    return {
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "ok": False,
        "error_code": "turn_todo_selection_deferred",
        "effects_scope": "current_invocation",
        "effects": {"host_invoked": False, "state_written": False,
                    "quota_spent": False, "scheduler_acknowledged": False},
        "selection_rejection": {
            "schema_version": "loopx_turn_selection_rejection_v0",
            "source": "quota.should-run",
            "requested_todo_id": "todo_report",
            "state": "deferred",
            "reason_code": "autonomous_replan",
            "recovery_action": "reenter_guard_without_selection",
            "delivery_preemptions": ["autonomous_replan"],
            "status_health_ok": True,
            "contract_error_count": 0,
        },
    }


def _dispatch_lark_hook(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sync_result: dict[str, object],
) -> dict[str, object]:
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})

    def _fake_export(name: str):
        if name == "lark_inbox_config_kind":
            return lambda **_kw: "collector"
        if name == "sync_lark_turn_start_inbox":
            return lambda **_kw: dict(sync_result)
        if name == "project_routed_lark_event_inbox_urgency":
            return lambda **_kw: {"enabled": True, "pending_count": 0, "joined_pending_count": 0}
        raise AssertionError(f"unexpected export: {name}")

    monkeypatch.setattr(lark_inbox_cli, "_host_export", _fake_export)
    hook = lark_inbox_cli.build_lark_turn_start_inbox_hook(
        project=tmp_path,
        config_path=".loopx/config/collector.json",
        runtime_root_arg=None,
        required_read_command="loopx lark-inbox drain --goal-id g-lark --agent-id steward",
    )
    return dispatch_turn_start_hooks([hook])


@pytest.mark.parametrize(
    "sync_result",
    [
        _sync_result(status="observed", observation_count=2, agent_read_required=True),
        _sync_result(status="empty", observation_count=0, agent_read_required=False),
    ],
)
def test_lark_turn_start_local_mutation_emits_readback_and_admits_report_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sync_result: dict[str, object],
) -> None:
    dispatched = _dispatch_lark_hook(tmp_path, monkeypatch, sync_result)
    assert dispatched["failures"] == []
    assert not dispatched.get("uncertain_local_effects")
    assert dispatched["results"][0]["readback"] == _EXPECTED_READBACK

    execution = _selection_deferral()
    attach_turn_start_effects(execution, dispatched)
    assert execution["effects"]["state_written"] is True
    retry_facts = turn_start_hook_facts(execution, retry=True)
    assert retry_facts["turn_start_capability_hook_dispatch"]["results"][0]["readback"] == _EXPECTED_READBACK
    assert _admit_report_selection_recovery(tmp_path, execution)["observation_only"] is False
    assert _admit_report_selection_recovery(tmp_path, {**execution, **retry_facts})["observation_only"] is False


@pytest.mark.parametrize(
    ("sync_result", "expect_admitted"),
    [
        (_sync_result(status="empty", observation_count=0, agent_read_required=False,
                      local_private_state_mutated=False), True),
        (_sync_result(status="not_applicable", observation_count=0, agent_read_required=False,
                      external_reads_performed=False, local_private_state_mutated=False), True),
        (_sync_result(external_writes_performed=True), False),
        (_sync_result(ok=False, status="partial", observation_count=0, agent_read_required=False,
                      error_code="route_sync_partial"), False),
        (_sync_result(ok=False, status="unavailable", observation_count=0, agent_read_required=False,
                      error_code="cursor_readback_failed"), False),
        (_sync_result(ok=False), False),
        (_sync_result(ok=False, status="empty", observation_count=0, agent_read_required=False), False),
        (_sync_result(external_writes_performed=None), False),
    ],
)
def test_lark_turn_start_omits_readback_for_non_mutating_external_or_failed_syncs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sync_result: dict[str, object],
    expect_admitted: bool,
) -> None:
    dispatched = _dispatch_lark_hook(tmp_path, monkeypatch, sync_result)
    assert dispatched["failures"] == []
    assert "readback" not in dispatched["results"][0]

    execution = _selection_deferral()
    attach_turn_start_effects(execution, dispatched)
    if expect_admitted:
        assert execution["effects"]["state_written"] is False
        assert _admit_report_selection_recovery(tmp_path, execution)["observation_only"] is False
    else:
        assert execution["effects"]["state_written"] is True
        with pytest.raises(EffectRuntimeRejected):
            _admit_report_selection_recovery(tmp_path, execution)

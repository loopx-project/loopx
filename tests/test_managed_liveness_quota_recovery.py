"""Regression tests for managed continuation liveness after quota exhaustion and writeback lock timeout."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from loopx.capabilities.native_chat import managed_retry as mr
from loopx.capabilities.native_chat.steward_monitor_turns import _is_precommit_retryable_advancement_turn
from loopx.cli_commands.turn_rendering import build_turn_error_payload
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.turn_driver.executor import _run_host_runner
from loopx.hosts.errors import CodexChatAgentError


@pytest.mark.parametrize(("seconds", "delay"), [(120, 600), (7200, 7200), (99999, 18000)])
@pytest.mark.parametrize("code", ["quota_exhausted", "usage_limit_exceeded"])
def test_selector_and_worker_share_the_hint_and_typed_cooldown(code: str, seconds: int, delay: int) -> None:
    error = CodexChatAgentError("Limit reached", gate=None, error_code=code)
    error.__cause__ = RuntimeError(f"private details. Retry after {seconds}s")

    def fail(_request: Any) -> dict[str, Any]:
        raise error

    worker = _run_host_runner({}, runner=fail)
    assert worker["failure_kind"] == "quota_exhausted"
    assert worker["reason"] == "CodexChatAgentError:quota_exhausted"
    completed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for result in (worker, build_turn_error_payload({}, error, turn_command="run-once")):
        assert result["ok"] is False and result["error_code"] == "quota_exhausted"
        assert result["quota_reset_seconds"] == seconds
        assert "private details" not in str(result)
        turn = {"status": "completed", "completed_at": completed.isoformat(), "response": {"native_loopx": result}}
        assert mr.quota_cooldown_due_ms(turn) == int((completed.timestamp() + delay) * 1000)
    assert error.error_code == code  # Chat keeps its original transport identity.


@pytest.mark.parametrize("code", ["rate_limit_exceeded", "host_gate", "unknown"])
def test_non_quota_errors_cannot_trigger_quota_recovery(code: str) -> None:
    error = CodexChatAgentError("usage_limit_exceeded. Retry after 10m", gate=None, error_code=code)

    def fail(_request: Any) -> dict[str, Any]:
        raise error

    for result in (_run_host_runner({}, runner=fail), build_turn_error_payload({}, error, turn_command="run-once")):
        assert result.get("error_code") != "quota_exhausted"
        assert result.get("failure_kind") != "quota_exhausted"
        assert "quota_reset_seconds" not in result


def test_quota_cooldown_respects_reset_window_and_blocks_early_precommit_retry() -> None:
    now = datetime(2026, 12, 18, 14, 15, 0, tzinfo=timezone.utc)
    completed = (now - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")
    turn: dict[str, Any] = {
        "status": "completed",
        "completed_at": completed,
        "response": {
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "result_kind": "host_failure",
                "error_code": "quota_exhausted",
                "error": "Individual quota reached. Resets in 2h30m0s.",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
            }
        },
    }
    due_ms = mr.quota_cooldown_due_ms(turn)
    assert due_ms is not None
    expected_ms = int((datetime.fromisoformat(completed.replace("Z", "+00:00")).timestamp() + 9000) * 1000)
    assert due_ms == expected_ms
    # 3 minutes after completion is past the 60s normal cooldown, but MUST wait for quota reset.
    assert _is_precommit_retryable_advancement_turn(turn, now=now.timestamp()) is False
    # Once the 2h30m reset window has elapsed, retry becomes eligible.
    assert _is_precommit_retryable_advancement_turn(turn, now=now.timestamp() + 9000) is True
    turn.update(_automatic_continuation=True, loopx_request={"todo_id": "todo_one"})
    assert not _is_precommit_retryable_advancement_turn(turn, now=now.timestamp() + 9000)


def test_quota_failure_after_worker_activity_is_not_an_initial_refusal():
    result = {"error_code": "quota_exhausted"}
    response = {"native_loopx": result}
    prior = {"upstream_turn_id": "one", "response": response, "status": "completed", "delta_count": 0}
    for host, phases in (
        ("oar", [{"label": "connecting"}]),
        ("codex-app-server", [{"method": m} for m in ("turn/started", "item/started", "item/completed", "error")]),
    ):
        prior["loopx_request"] = {"host": host}
        rows = [("turn.queued", {}), ("agent.phase", {"phase": "native_loopx_preparation"}),
                ("turn.started", {"upstream_turn_id": "one"}), *(("agent.phase", p) for p in phases),
                ("native_loopx.result", result), ("turn.completed", {"response": response})]
        events = [dict(sequence=i, event_id=str(i), kind=k, payload=p) for i, (k, p) in enumerate(rows, 1)]
        assert mr._quota_worker_trace(prior, events, result)
        assert not mr._quota_worker_trace({**prior, "upstream_turn_id": "two"}, events, result)
        assert not mr._quota_worker_trace(prior, events[1:], result)
        events[3]["payload"]["step"] = {"type": "command"}
        assert not mr._quota_worker_trace(prior, events, result)


def _selection_admission() -> dict[str, Any]:
    session_id = "00000000000000000000000000000001"
    worktree = "/tmp/loopx-wt-fixture"
    workspace = "/tmp/loopx-repo-fixture"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-a",
        "workspace_path": worktree,
    }
    rev1 = "advancement." + "a" * 40
    rev2 = "advancement." + "b" * 40
    choices = {"todo_one": rev1, "todo_two": rev2}
    base_op = mr.choice_operation(choices)
    retry_op = base_op + ".precommit-retry"
    base_req = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session." + base_op,
        "todo_id": None,
        "work_kind": "native_turn",
        "validation_command": None,
        "advancement_choices": choices,
    }
    retry_req = {**base_req, "turn_instance_id": "managed-session." + retry_op}
    selection_event = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "scheduler_acknowledged": False,
            "quota_spent": False,
        },
        "effects_scope": "current_invocation",
        "agent_selection": {"host_invoked": True, "todo_id": None},
        "error_code": "quota_exhausted",
    }
    prior = {
        "session_id": session_id,
        "client_turn_id": "managed." + retry_op,
        "origin": "native_loopx",
        "loopx_execution": True,
        "status": "completed",
        "loopx_request": retry_req,
        "delta_count": 0,
        "upstream_turn_id": None,
        "started_at": "2026-01-15T10:05:00Z",
        "first_event_at": "2026-01-15T10:05:00Z",
        "error_code": None,
        "completed_at": "2026-01-15T10:05:20Z",
        "has_error": False,
        "automatic_advancement": True,
        "response": {"native_loopx": selection_event},
    }
    source = {
        "session_id": session_id,
        "client_turn_id": "managed." + base_op,
        "origin": "native_loopx",
        "loopx_request": base_req,
        "completed_at": "2026-01-15T10:00:00Z",
    }
    session = {
        "session_id": session_id,
        "status": "ready",
        "active_turn_id": None,
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "managed_agent_id": "worker-a",
        "channel_id": "agent.worker-a",
        "agent_id": "agy-cli",
        "executor_endpoint_id": "agy-cli",
        "adapter_kind": "oar_runtime",
        "session_mode": "managed_runtime",
        "upstream_mode": "default",
        "continue_goal": True,
        "managed_workspace_path": workspace,
        "managed_worktree": worktree,
        "managed_worktree_registration": "c" * 64,
    }
    goal = {
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "workspace_path": workspace,
        "registered_agents": ["worker-a", "worker-b"],
    }
    admit_params = {
        "session": session,
        "goal": goal,
        "goal_active": True,
        "observed_worktree": worktree,
        "queued_turn_count": 0,
        "request": retry_req,
        "continuation_retry": {
            "prior": prior,
            "cooled": True,
            "before_start": True,
            "journal": "absent",
            "inspection": None,
            "obligation": None,
            "idle_thread": None,
            "selection_event": selection_event,
            "selection_source": source,
            "selection_quota_recovery": True,
        },
    }
    return admit_params


def test_only_first_verified_stale_proposal_can_skip_cooldown():
    params = _selection_admission()
    retry = params["continuation_retry"]
    retry["cooled"] = False
    native = retry["selection_event"]
    native["agent_selection"]["todo_id"] = "todo_one"
    native["error_code"] = "quota_canonical_source_changed"

    def allowed():
        return effect_runtime_result("collaboration.session.managed_turn.admit", params)["retry_allowed"]

    assert not allowed()  # Already on the second attempt.
    source = retry.pop("selection_source")
    retry.pop("selection_quota_recovery")
    params["request"] = source["loopx_request"]
    retry["prior"].update(source)
    assert allowed()
    native["effects"]["state_written"] = True
    assert not allowed()
    native["effects"]["state_written"] = False
    retry["journal"] = "unknown"
    assert not allowed()
    retry["journal"] = "absent"
    native["agent_selection"]["todo_id"] = None
    native["error_code"] = "quota_exhausted"
    assert not allowed()


def _local_observation(native: dict[str, Any]) -> dict[str, Any]:
    native["effects"]["state_written"] = True
    row = {"schema_version": "loopx_turn_start_capability_hook_result_v0", "phase": "turn_start",
           "status": "observed", "local_private_state_mutated": True, "external_writes_performed": False,
           "readback": {"ok": True, "state_written": True, "todo_write_performed": False}}
    native["turn_start_capability_hook_dispatch"] = {
        "schema_version": "loopx_turn_start_capability_hook_dispatch_v1", "phase": "turn_start",
        "invoked_count": 1, "registered_count": 1, "failures": [], "results": [row],
    }
    return row


@pytest.mark.parametrize("code", ["quota_canonical_source_changed", "goal_authority_unavailable"])
def test_unbound_selection_before_dispatch_rechecks_original_offer(tmp_path, monkeypatch, code):
    params = _selection_admission()
    retry = params.pop("continuation_retry")
    prior = retry["prior"]
    request = retry["selection_source"]["loopx_request"]
    actor, choices = request["actor"], request["advancement_choices"]
    operation = mr.choice_operation(choices)
    prior.update(turn_id="first", _automatic_continuation=True, loopx_request=request,
                 client_turn_id="managed." + operation)
    native = prior["response"]["native_loopx"]
    native["effects"].update(host_invoked=False, state_written=True)
    native["agent_selection"]["host_invoked"] = False
    native["error_code"] = code
    row = _local_observation(native)
    events = [{"kind": "turn.queued"}, {"kind": "agent.phase", "payload": {"phase": "manager_context"}},
              {"kind": "manager.context"}, {"kind": "native_loopx.result", "payload": native},
              {"kind": "turn.completed", "payload": {"response": prior["response"]}}]
    service = Mock()
    service.store.recovery_events.return_value = [
        dict(e, sequence=i, event_id=str(i)) for i, e in enumerate(events, 1)
    ]
    service.store.turn_for_client.return_value = None
    service._request.side_effect = lambda *_: dict(request)
    service.admit.side_effect = lambda req, **kw: effect_runtime_result(
        "collaboration.session.managed_turn.admit", {**params, "request": req, **kw})
    monkeypatch.setattr(mr, "native_goal_source", lambda *_: (None, tmp_path))
    inspect = Mock(return_value="absent")
    monkeypatch.setattr(mr, "_inspect_turn_native_journals", inspect)
    probe = mr.recovery_probe(service, actor, choices=choices)
    assert mr.retry_candidate(service.store, actor, operation, prior, probe)[0] == operation + ".precommit-retry"
    for obj, changed in (
        (native, {"error_code": "unknown"}), (native["effects"], {"host_invoked": True}),
        (native["effects"], {"quota_spent": True}), (native["agent_selection"], {"todo_id": "todo_one"}),
        (native["turn_start_capability_hook_dispatch"], {"uncertain_local_effects": True}),
        (row, {"error_code": "unavailable"}), (row, {"external_writes_performed": True}),
        (row["readback"], {"todo_write_performed": True}),
        (row, {"readback": {}}), (prior, {"delta_count": 1}), (prior, {"upstream_turn_id": "started"}),
    ):
        with patch.dict(obj, changed):
            assert not probe(operation, prior), changed
    inspect.return_value = "unknown"
    assert not probe(operation, prior)


def test_steward_managed_mode_admits_quota_unbound_selection_admission_retry() -> None:
    admit_params = _selection_admission()
    allowed = effect_runtime_result("collaboration.session.managed_turn.admit", admit_params)
    assert allowed["retry_allowed"] is True

    # Missing selection_quota_recovery without handoff must fail closed.
    without_flag = {
        **admit_params,
        "continuation_retry": {
            k: v for k, v in admit_params["continuation_retry"].items() if k != "selection_quota_recovery"
        },
    }
    denied = effect_runtime_result("collaboration.session.managed_turn.admit", without_flag)
    assert denied["retry_allowed"] is False


def test_retry_candidate_advances_quota_unbound_selection_to_admission_retry() -> None:
    session_id = "00000000000000000000000000000001"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-a",
        "workspace_path": "/tmp/wt",
    }
    choices = {"todo_one": "advancement." + "1" * 40, "todo_two": "advancement." + "2" * 40}
    base_op = mr.choice_operation(choices)
    retry_op = base_op + ".precommit-retry"
    base_req = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session." + base_op,
        "todo_id": None,
        "work_kind": "native_turn",
        "validation_command": None,
        "advancement_choices": choices,
    }
    retry_req = {**base_req, "turn_instance_id": "managed-session." + retry_op}
    def make_turn(op: str, req: dict[str, Any], err: str) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "origin": "native_loopx",
            "client_turn_id": "managed." + op,
            "status": "completed",
            "_automatic_continuation": True,
            "loopx_request": req,
            "response": {
                "native_loopx": {
                    "ok": False,
                    "error_code": None,
                    "error": err,
                    "agent_selection": {"host_invoked": True, "todo_id": None},
                }
            },
        }
    first = make_turn(base_op, base_req, "Individual quota reached. Resets in 2h32m21s.")
    second = make_turn(retry_op, retry_req, "Individual quota reached. Resets in 2h28m15s.")

    class _FakeStore:
        def load_session(self, _sid: str) -> dict[str, Any]:
            return {"session_id": session_id}

        def turn_for_client(self, _sid: str, cid: str, **_kw: Any) -> dict[str, Any] | None:
            return {"managed." + base_op: first, "managed." + retry_op: second}.get(cid)

    probed: list[str] = []
    candidate, _prev = mr.retry_candidate(
        _FakeStore(),
        actor,
        base_op,
        first,
        lambda op, _turn: (probed.append(op) or True),
    )
    assert candidate == retry_op + ".admission-retry"
    assert probed == [base_op, retry_op]


def test_progress_after_failed_choice_bridges_open_lock_timeout_with_direct_progress(tmp_path: Path) -> None:
    session_id = "00000000000000000000000000000003"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-b",
        "workspace_path": str(tmp_path),
    }
    choices = {"todo_a": "advancement." + "a" * 40, "todo_b": "advancement." + "b" * 40}
    op = mr.choice_operation(choices)
    req = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session." + op,
        "todo_id": None,
        "work_kind": "native_turn",
        "validation_command": None,
        "advancement_choices": choices,
    }
    failed_turn = {
        "turn_id": "turn_failed_1",
        "session_id": session_id,
        "origin": "native_loopx",
        "loopx_execution": True,
        "_automatic_continuation": True,
        "status": "completed",
        "client_turn_id": "managed." + op,
        "upstream_turn_id": "upstream-oar-turn-1",
        "delta_count": 0,
        "loopx_request": req,
        "response": {
            "native_loopx": {
                "ok": False,
                "schema_version": "loopx_turn_execution_v0",
                "mode": "run_once",
                "error_code": "lock_acquire_timeout",
                "effects": {
                    "host_invoked": True,
                    "state_written": True,
                    "quota_spent": None,
                    "scheduler_acknowledged": None,
                },
                "effects_scope": "current_invocation",
                "agent_selection": {"host_invoked": True, "todo_id": "todo_a"},
                "resume_turn_key": "sha256:" + "d" * 64,
                "journal_observation": {
                    "scope": "original_turn",
                    "status": "observed",
                    "journal_consistent": True,
                    "journal_status": "in_progress",
                    "recorded_effects": {
                        "host_invoked": True,
                        "state_written": None,
                        "quota_spent": False,
                        "scheduler_acknowledged": False,
                    },
                    "recovery_decision": {"resume_from": "durable_writeback"},
                },
            }
        },
    }
    direct_progress = {
        "ok": True,
        "status": "committed",
        "result_kind": "validated_progress",
        "resume_turn_key": "sha256:" + "e" * 64,
    }

    class _FakeStore:
        def load_session(self, _sid: str) -> dict[str, Any]:
            return {"session_id": session_id}

    with (
        patch.object(mr, "native_goal_source", return_value=(tmp_path / "reg.json", tmp_path)),
        patch.object(mr, "direct_progress_in_gap", return_value=direct_progress),
        patch.object(mr, "_open_writeback_lock_timeout_unsettled", return_value=True) as mock_unsettled,
    ):
        bridged = mr.progress_after_failed_choice(object(), _FakeStore(), actor, choices, op, failed_turn, None)
        assert bridged == direct_progress
        mock_unsettled.assert_called_once()

    with (
        patch.object(mr, "native_goal_source", return_value=(tmp_path / "reg.json", tmp_path)),
        patch.object(mr, "direct_progress_in_gap", return_value=direct_progress),
        patch.object(mr, "_open_writeback_lock_timeout_unsettled", return_value=False),
    ):
        assert mr.progress_after_failed_choice(object(), _FakeStore(), actor, choices, op, failed_turn, None) is None


def test_executor_and_rendering_propagate_numeric_quota_reset_seconds_without_prose() -> None:
    def _raise_quota(_request: Any) -> dict[str, Any]:
        raise CodexChatAgentError(
            "Individual quota reached. Resets in 4h32m15s.",
            gate=None,
            error_code="quota_exhausted",
        )

    result = _run_host_runner({"prompt": "hi"}, runner=_raise_quota)
    assert result["ok"] is False
    assert result["error_code"] == "quota_exhausted"
    assert result["failure_kind"] == "quota_exhausted"
    assert result["reason"] == "CodexChatAgentError:quota_exhausted"
    assert result["quota_reset_seconds"] == 4 * 3600 + 32 * 60 + 15
    assert "Resets in" not in str(result["reason"])

    exc = CodexChatAgentError("Quota will reset after 2h 15m.", gate=None, error_code="quota_exhausted")
    payload = build_turn_error_payload({}, exc, turn_command="run-once")
    assert payload["error_code"] == "quota_exhausted"
    assert payload["quota_reset_seconds"] == 2 * 3600 + 15 * 60


def test_ts_admits_multi_wave_bound_quota_recovery_and_fails_closed_on_non_quota() -> None:
    session_id = "00000000000000000000000000000004"
    worktree = "/tmp/loopx-wt-fixture-bound"
    workspace = "/tmp/loopx-repo-fixture-bound"
    todo_id = "todo_fixture_bound_01"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-a",
        "workspace_path": worktree,
    }
    base_op = "advancement." + "a" * 40 + ".progress.4"
    prior_op = base_op + ".precommit-retry"
    turn_key = "sha256:" + "f" * 64
    req = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session." + prior_op,
        "todo_id": todo_id,
        "work_kind": "native_turn",
        "validation_command": None,
    }
    completed_at = "2026-01-15T10:00:00Z"
    completed_ms = int(datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

    def make_params(
        *,
        now_ms: int,
        quota_attempt: int = 2,
        error_code: str = "quota_exhausted",
        failure_kind: str = "quota_exhausted",
        quota_reset_seconds: int | None = None,
        state_written: bool = False,
        journal: str = "zero_write",
        completed_phases: list[str] | None = None,
    ) -> dict[str, Any]:
        phases = [] if completed_phases is None else completed_phases
        native = {
            "ok": False,
            "schema_version": "loopx_turn_execution_v0",
            "mode": "run_once",
            "status": "failed",
            "result_kind": "host_failure",
            "replayed": False,
            "error_code": error_code,
            "host_failure": {
                "schema_version": "loopx_turn_host_failure_v0",
                "kind": failure_kind,
                "attempt": 1,
                "retryable": False,
            },
            "effects": {
                "host_invoked": True,
                "state_written": state_written,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
            "quota_slot_spend_count": 0,
            "resume_turn_key": turn_key,
            "receipt": {
                "ok": True,
                "schema_version": "loopx_turn_receipt_validation_v0",
                "turn_key": turn_key,
                "lineage": {"goal_id": "goal-alpha", "agent_id": "worker-a", "todo_id": todo_id},
                "result_kind": "host_failure",
                "completed_phases": phases,
                "failed_phase": "host_execute",
                "status": "failed",
                "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
            },
            **({"quota_reset_seconds": quota_reset_seconds} if quota_reset_seconds is not None else {}),
        }
        return {
            "session": {
                "session_id": session_id,
                "status": "ready",
                "active_turn_id": None,
                "goal_id": "goal-alpha",
                "goal_instance_id": None,
                "managed_agent_id": "worker-a",
                "channel_id": "agent.worker-a",
                "agent_id": "agy-cli",
                "executor_endpoint_id": "agy-cli",
                "adapter_kind": "oar_runtime",
                "session_mode": "managed_runtime",
                "upstream_mode": "default",
                "continue_goal": True,
                "managed_workspace_path": workspace,
                "managed_worktree": worktree,
                "managed_worktree_registration": "c" * 64,
            },
            "goal": {
                "goal_id": "goal-alpha",
                "goal_instance_id": None,
                "workspace_path": workspace,
                "registered_agents": ["worker-a", "worker-b"],
            },
            "goal_active": True,
            "observed_worktree": worktree,
            "queued_turn_count": 0,
            "request": req,
            "continuation_retry": {
                "quota_recovery": True,
                "quota_attempt": quota_attempt,
                "worker_trace_clear": True,
                "now_ms": now_ms,
                "prior": {
                    "session_id": session_id,
                    "client_turn_id": "managed." + prior_op,
                    "origin": "native_loopx",
                    "loopx_execution": True,
                    "status": "completed",
                    "loopx_request": req,
                    "delta_count": 0,
                    "upstream_turn_id": "upstream-oar-turn-1",
                    "started_at": "2026-01-15T09:59:20Z",
                    "first_event_at": "2026-01-15T09:59:21Z",
                    "error_code": None,
                    "completed_at": completed_at,
                    "has_error": False,
                    "automatic_advancement": True,
                    "response": {"native_loopx": native},
                },
                "journal": journal,
                "inspection": {
                    "schema_version": "loopx_turn_journal_inspection_v1",
                    "ok": True,
                    "journal_consistent": True,
                    "journal_status": "failed",
                    "goal_matches": True,
                    "owner_matches": True,
                    "turn_key_matches": True,
                    "completed_phases": phases,
                    "recorded_effects": {
                        "host_invoked": None,
                        "state_written": state_written,
                        "quota_spent": False,
                        "scheduler_acknowledged": False,
                    },
                },
            },
        }

    # Attempt 2 fallback backoff is 1200s: blocked at +600s with next_eligible_at_ms, admitted at +1200s.
    early = effect_runtime_result("collaboration.session.managed_turn.admit", make_params(now_ms=completed_ms + 600_000))
    assert early["retry_allowed"] is False
    assert early["next_eligible_at_ms"] == completed_ms + 1_200_000

    ready = effect_runtime_result("collaboration.session.managed_turn.admit", make_params(now_ms=completed_ms + 1_200_000))
    assert ready["retry_allowed"] is True

    assert ready["retry_operation"] == base_op + ".quota-retry.1"

    # Only the executor changes. A timestamped handoff preserves both the
    # original task's retry sequence and its outstanding cooldown.
    def received(**options: Any) -> dict[str, Any]:
        params = make_params(now_ms=completed_ms + 1_200_000, **options)
        params["request"] = {**req, "host": "codex-app-server"}
        params["session"].update(
            agent_id="codex", executor_endpoint_id="codex", adapter_kind="codex_app_server",
            upstream_thread_id="receiver",
            upstream_context_history=[
                {"agent_id": "codex", "thread_id": "first", "handoff_at": "2026-01-15T09:00:00Z"},
                {"agent_id": "agy-cli", "thread_id": "source", "handoff_at": "2026-01-15T10:10:00Z"},
            ],
        )
        return params

    admit = "collaboration.session.managed_turn.admit"
    assert effect_runtime_result(admit, received()) == ready
    for change in ({"uncertain_local_effects": True}, {"failures": [{}]}, {"invoked_count": 0},
                   {"results": [{"external_writes_performed": True, "local_private_state_mutated": False}]}):
        invalid = received()
        invalid["continuation_retry"]["prior"]["response"]["native_loopx"]["turn_start_capability_hook_dispatch"] = {
            "schema_version": "loopx_turn_start_capability_hook_dispatch_v1", "phase": "turn_start",
            "invoked_count": 1, "registered_count": 1, "failures": [],
            "results": [{"external_writes_performed": False, "local_private_state_mutated": False}], **change,
        }
        assert effect_runtime_result(admit, invalid) == {"retry_allowed": False}
    assert effect_runtime_result(admit, received(failure_kind="unknown")) == ready
    delayed = received(quota_reset_seconds=7200)
    assert effect_runtime_result(admit, delayed) == {
        "retry_allowed": False, "reason": "quota_exhausted", "next_eligible_at_ms": completed_ms + 7_200_000,
    }
    for invalid in (received(state_written=True), received(journal="absent"), received(failure_kind="timeout")):
        assert effect_runtime_result(admit, invalid)["retry_allowed"] is False
    for change in ({"handoff_at": None}, {"handoff_at": "2026-01-15T09:59:59Z"},
                   {"handoff_at": "2026-01-15T10:21:00Z"}, {"thread_id": "receiver"}, {"agent_id": "codex"}):
        invalid = received()
        invalid["session"]["upstream_context_history"][-1].update(change)
        assert effect_runtime_result(admit, invalid)["retry_allowed"] is False
    invalid = received()
    invalid["session"]["upstream_context_history"][0]["handoff_at"] = "2026-01-15T10:01:00Z"
    assert effect_runtime_result(admit, invalid)["retry_allowed"] is False
    invalid = received()
    invalid["request"]["todo_id"] = "todo_sibling"
    assert effect_runtime_result(admit, invalid)["retry_allowed"] is False

    # The recorded operation fixes both the delay and successor. No caller-supplied count is needed.
    for suffix, seconds, next_number in (
        (".precommit-retry.admission-retry", 2400, 1),
        (".admission-retry", 1200, 1),
        (".quota-retry.1", 2400, 2),
        (".quota-retry.2", 3600, 3),
        (".quota-retry.12", 3600, 13),
    ):
        due = completed_ms + seconds * 1000
        params = make_params(now_ms=due - 1)
        retry = params["continuation_retry"]
        del retry["quota_attempt"]
        params["request"] = {**req, "turn_instance_id": "managed-session." + base_op + suffix}
        retry["prior"]["loopx_request"] = params["request"]
        retry["prior"]["client_turn_id"] = "managed." + base_op + suffix
        assert effect_runtime_result("collaboration.session.managed_turn.admit", params) == {
            "retry_allowed": False, "reason": "quota_exhausted", "next_eligible_at_ms": due,
        }
        retry["now_ms"] = due
        assert effect_runtime_result("collaboration.session.managed_turn.admit", params) == {
            "retry_allowed": True, "retry_operation": base_op + f".quota-retry.{next_number}",
        }

    # A local PR observation can coincide with the original refusal or a later wave.
    # The task journal stays empty. Both the due time and the successor must survive.
    for suffix, delay, successor in (("", 600, ".precommit-retry"), (".quota-retry.1", 2400, ".quota-retry.2")):
        due = completed_ms + delay * 1000
        params = make_params(now_ms=due - 1)
        retry = params["continuation_retry"]
        del retry["quota_attempt"]
        prior = retry["prior"]
        prior["loopx_request"] = params["request"] = {**req, "turn_instance_id": "managed-session." + base_op + suffix}
        prior["client_turn_id"] = "managed." + base_op + suffix
        native = prior["response"]["native_loopx"]
        assert effect_runtime_result(admit, params) == {"retry_allowed": False, "reason": "quota_exhausted", "next_eligible_at_ms": due}
        retry["now_ms"] = due
        assert effect_runtime_result(admit, params) == {"retry_allowed": True, "retry_operation": base_op + successor}
        del retry["worker_trace_clear"]
        assert effect_runtime_result(admit, params) == {"retry_allowed": False}
        row = _local_observation(native)
        retry["worker_trace_clear"] = False
        assert effect_runtime_result(admit, params) == {"retry_allowed": False}
        retry.update(worker_trace_clear=True, now_ms=due - 1)
        assert effect_runtime_result(admit, params) == {"retry_allowed": False, "reason": "quota_exhausted", "next_eligible_at_ms": due}
        retry["now_ms"] = due
        assert effect_runtime_result(admit, params) == {"retry_allowed": True, "retry_operation": base_op + successor}
        for source, field in ((row["readback"], "todo_write_performed"), (row, "external_writes_performed"),
                              (retry["inspection"]["recorded_effects"], "state_written"),
                              (native["effects"], "quota_spent"), (native["effects"], "scheduler_acknowledged")):
            source[field] = True
            assert effect_runtime_result(admit, params) == {"retry_allowed": False}
            source[field] = False
        del row["readback"]
        assert effect_runtime_result(admit, params) == {"retry_allowed": False}
        del native["turn_start_capability_hook_dispatch"]
        assert effect_runtime_result(admit, params) == {"retry_allowed": False}

    # Explicit quota_reset_seconds (4h) overrides fallback backoff.
    reset_early = effect_runtime_result(
        "collaboration.session.managed_turn.admit",
        make_params(now_ms=completed_ms + 3_600_000, quota_reset_seconds=14_400),
    )
    assert reset_early["retry_allowed"] is False
    assert reset_early["next_eligible_at_ms"] == completed_ms + 14_400_000

    # Legacy pre-#11595 quota turn (error_code=quota_exhausted, host_failure.kind=unknown) is also recovered.
    legacy = effect_runtime_result(
        "collaboration.session.managed_turn.admit",
        make_params(now_ms=completed_ms + 1_200_000, failure_kind="unknown"),
    )
    assert legacy["retry_allowed"] is True

    # Strict fail-closed negative cases must NEVER schedule or allow retry.
    for bad in [
        make_params(now_ms=completed_ms + 10_000_000, quota_attempt=1),
        make_params(now_ms=completed_ms + 10_000_000, error_code="runtime_error", failure_kind="unknown"),
        make_params(now_ms=completed_ms + 10_000_000, error_code="quota_exhausted", failure_kind="contract_rejected"),
        make_params(now_ms=completed_ms + 10_000_000, state_written=True),
        make_params(now_ms=completed_ms + 10_000_000, journal="unknown"),
        make_params(now_ms=completed_ms + 10_000_000, completed_phases=["host_execute"]),
    ]:
        denied = effect_runtime_result("collaboration.session.managed_turn.admit", bad)
        assert denied["retry_allowed"] is False
        assert "next_eligible_at_ms" not in denied


def test_quota_retry_chain_and_history_progress_across_multiple_waves() -> None:
    from loopx.capabilities.native_chat.managed_history import ManagedHistory
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        is_advancement_attempt_suffix,
        latest_advancement_attempt,
    )

    session_id = "00000000000000000000000000000005"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-a",
        "workspace_path": "/tmp/wt-chain",
    }
    slot_op = "advancement." + "b" * 40 + ".progress.4"

    def make_quota_turn(op: str) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "client_turn_id": "managed." + op,
            "status": "completed",
            "completed_at": "2026-01-15T10:00:00Z",
            "response": {
                "native_loopx": {
                    "ok": False,
                    "status": "failed",
                    "result_kind": "host_failure",
                    "error_code": "quota_exhausted",
                    "host_failure": {"kind": "quota_exhausted", "attempt": 1, "retryable": False},
                }
            },
        }

    turns = {
        "managed." + slot_op: make_quota_turn(slot_op),
        "managed." + slot_op + ".precommit-retry": make_quota_turn(slot_op + ".precommit-retry"),
    }

    class _Store:
        def turn_for_client(self, _sid: str, cid: str) -> dict[str, Any] | None:
            return turns.get(cid)

    store = _Store()
    cand1, cand2 = slot_op + ".quota-retry.1", slot_op + ".quota-retry.2"
    turns["managed." + cand1] = make_quota_turn(cand1)
    cache = {slot_op: turns["managed." + slot_op], slot_op + ".precommit-retry": turns["managed." + slot_op + ".precommit-retry"]}
    latest = latest_advancement_attempt(store, actor, slot_op, cache)
    assert latest is not None and latest[0] == cand1

    # Suffix validation and ManagedHistory gap detection
    assert is_advancement_attempt_suffix(".quota-retry.1") is True
    assert is_advancement_attempt_suffix(".quota-retry.12") is True
    assert is_advancement_attempt_suffix(".quota-retry.0") is False
    assert is_advancement_attempt_suffix(".quota-retry.abc") is False
    assert mr.advancement_operation("managed." + cand2, "advancement." + "b" * 40) == slot_op

    history = ManagedHistory()
    history.observe_attempt("managed." + cand2, None)
    assert history.missing_attempt_is_gap("advancement." + "b" * 40, 4, cand1) is True
    assert history.missing_attempt_is_gap("advancement." + "b" * 40, 4, slot_op + ".quota-retry.3") is False


def test_ts_recovers_zero_effect_pre_dispatch_resume_failed_on_quota_retry_slot() -> None:
    session_id = "00000000000000000000000000000006"
    worktree = "/tmp/loopx-wt-fixture-predispatch"
    workspace = "/tmp/loopx-repo-fixture-predispatch"
    todo_id = "todo_fixture_bound_02"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha",
        "goal_instance_id": None,
        "session_id": session_id,
        "agent_id": "worker-a",
        "workspace_path": worktree,
    }
    quota_op = "advancement." + "c" * 40 + ".quota-retry.1"
    req = {
        "operation": "native_turn",
        "host": "oar",
        "actor": actor,
        "turn_instance_id": "managed-session." + quota_op,
        "todo_id": todo_id,
        "work_kind": "native_turn",
        "validation_command": None,
    }
    completed_at = "2026-01-15T10:00:00Z"
    completed_ms = int(datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

    def make_params(
        *,
        now_ms: int,
        op: str = quota_op,
        error_code: str = "resume_failed",
        journal: str = "absent",
        upstream_turn_id: str | None = None,
    ) -> dict[str, Any]:
        cur_req = {**req, "turn_instance_id": "managed-session." + op}
        return {
            "session": {
                "session_id": session_id,
                "status": "ready",
                "active_turn_id": None,
                "goal_id": "goal-alpha",
                "goal_instance_id": None,
                "managed_agent_id": "worker-a",
                "channel_id": "agent.worker-a",
                "agent_id": "agy-cli",
                "executor_endpoint_id": "agy-cli",
                "adapter_kind": "oar_runtime",
                "session_mode": "managed_runtime",
                "upstream_mode": "default",
                "continue_goal": True,
                "managed_workspace_path": workspace,
                "managed_worktree": worktree,
                "managed_worktree_registration": "d" * 64,
            },
            "goal": {
                "goal_id": "goal-alpha",
                "goal_instance_id": None,
                "workspace_path": workspace,
                "registered_agents": ["worker-a", "worker-b"],
            },
            "goal_active": True,
            "observed_worktree": worktree,
            "queued_turn_count": 0,
            "request": cur_req,
            "continuation_retry": {
                "quota_recovery": True,
                "pre_dispatch_recovery": True,
                "quota_attempt": 3,
                "now_ms": now_ms,
                "prior": {
                    "session_id": session_id,
                    "client_turn_id": "managed." + op,
                    "origin": "native_loopx",
                    "loopx_execution": True,
                    "status": "failed",
                    "loopx_request": cur_req,
                    "delta_count": 0,
                    "upstream_turn_id": upstream_turn_id,
                    "started_at": None,
                    "first_event_at": None,
                    "error_code": error_code,
                    "completed_at": completed_at,
                    "has_error": True,
                    "automatic_advancement": True,
                    "response": None,
                },
                "journal": journal,
                "inspection": None,
            },
        }

    # Attempt 3 backoff = 60 * 2^2 = 240s
    early = effect_runtime_result("collaboration.session.managed_turn.admit", make_params(now_ms=completed_ms + 60_000))
    assert early["retry_allowed"] is False
    assert early["next_eligible_at_ms"] == completed_ms + 240_000

    ready = effect_runtime_result("collaboration.session.managed_turn.admit", make_params(now_ms=completed_ms + 240_000))
    assert ready["retry_allowed"] is True

    assert ready["retry_operation"] == "advancement." + "c" * 40 + ".quota-retry.2"

    # An automatic review has no task. Its live obligation owns the entire retry series.
    method = "collaboration.session.managed_turn.admit"
    for review in ("", ".review.2"):
        slot = mr.replan_operation("current") + review
        for index in (0, 1, 7):
            op = slot + (f".quota-retry.{index}" if index else "")
            due = completed_ms + min(3600, 60 * 2**index) * 1000
            case = make_params(now_ms=due, op=op)
            case["request"]["todo_id"] = None
            proof = case["continuation_retry"]
            proof.pop("quota_attempt")
            proof["obligation"] = "current"
            assert effect_runtime_result(method, case)["retry_operation"] == f"{slot}.quota-retry.{index + 1}"
            early = {**proof, "now_ms": due - 1}
            assert effect_runtime_result(method, {**case, "continuation_retry": early})["next_eligible_at_ms"] == due
            for change in ({"obligation": "stale"}, {"obligation": None}, {"journal": "unknown"},
                           {"pre_dispatch_recovery": False},
                           *({"prior": {**proof["prior"], **delta}} for delta in (
                               {"automatic_advancement": False}, {"started_at": completed_at},
                               {"upstream_turn_id": "started"}, {"error_code": "server_restarted"},
                           ))):
                assert not effect_runtime_result(method, {**case, "continuation_retry": {**proof, **change}})["retry_allowed"]
            case["request"]["todo_id"] = todo_id
            assert not effect_runtime_result(method, case)["retry_allowed"]

    for suffix in (".review.0", ".review.01", ".quota-retry.0", ".precommit-retry.quota-retry.1"):
        case = make_params(now_ms=completed_ms + 3600_000, op=mr.replan_operation("current") + suffix)
        case["request"]["todo_id"] = None
        case["continuation_retry"].pop("quota_attempt")
        case["continuation_retry"]["obligation"] = "current"
        assert not effect_runtime_result(method, case)["retry_allowed"]

    # Enter the same sequence from a verified pair, never from a suffix alone.
    slot = quota_op.removesuffix(".quota-retry.1")
    pair = make_params(now_ms=completed_ms + 120_000, op=slot + ".precommit-retry")
    basis = pair["continuation_retry"]
    basis.pop("quota_attempt")
    basis["prior"]["created_at"] = "2026-01-15T09:59:45Z"
    source = basis["preparation_source"] = {
        **basis["prior"], "client_turn_id": "managed." + slot,
        "loopx_request": {**req, "turn_instance_id": "managed-session." + slot},
        "created_at": "2026-01-15T09:58:00Z", "completed_at": "2026-01-15T09:58:15Z",
    }
    method = "collaboration.session.managed_turn.admit"
    assert effect_runtime_result(method, pair)["retry_operation"] == quota_op
    for field in ("prior", "preparation_source"):
        for delta in (
            {"started_at": completed_at}, {"automatic_advancement": False}, {"delta_count": 1},
            {"error_code": "runtime_unavailable"}, {"error_code": "model_auth_unavailable"},
            {"upstream_turn_id": "started"},
            {"first_event_at": completed_at}, {"response": {}}, {"loopx_request": req},
        ):
            changed = {**basis, field: {**basis[field], **delta}}
            assert effect_runtime_result(method, {**pair, "continuation_retry": changed}) == {"retry_allowed": False}
    for delta in ({"journal": "unknown"}, {"preparation_source": {**source, "completed_at": completed_at}}):
        assert effect_runtime_result(method, {**pair, "continuation_retry": {**basis, **delta}}) == {"retry_allowed": False}

    # A review can reach the short retry through a native refusal, not through a pair of resume failures.
    slot = mr.replan_operation("current") + ".review.2"
    review_pair = make_params(now_ms=completed_ms + 60_000, op=slot + ".precommit-retry")
    review_pair["request"]["todo_id"] = None
    proof = review_pair["continuation_retry"]
    proof.pop("quota_attempt")
    proof["obligation"] = "current"
    proof["prior"]["created_at"] = "2026-01-15T09:59:45Z"
    assert not effect_runtime_result(method, review_pair)["retry_allowed"]
    parent = proof["preparation_source"] = {
        **source, "client_turn_id": "managed." + slot, "status": "completed", "error_code": None, "has_error": False,
        "loopx_request": {**review_pair["request"], "turn_instance_id": "managed-session." + slot},
    }
    effects = dict(host_invoked=False, state_written=False, quota_spent=False, scheduler_acknowledged=False)
    native = dict(schema_version="loopx_turn_execution_v0", mode="run_once", ok=False, effects=effects,
                  effects_scope="current_invocation", error_code="lock_acquire_timeout")
    parent["response"] = {"native_loopx": native}
    assert effect_runtime_result(method, review_pair)["retry_operation"] == slot + ".quota-retry.1"

    # Moving between two OAR endpoints preserves the host and request.
    # The refusal, not just the failed resume, must belong to the receiver.
    handoff = {"agent_id": "pi", "thread_id": "outgoing", "handoff_at": parent["created_at"]}
    receiver = {**review_pair["session"], "upstream_thread_id": "incoming"}

    def after_move(move, original=parent):
        return effect_runtime_result(method, {
            **review_pair, "session": {**receiver, "upstream_context_history": [move]},
            "continuation_retry": {**proof, "preparation_source": original},
        })

    assert after_move(handoff)["retry_operation"] == slot + ".quota-retry.1"
    for cutover in (None, "invalid", "2026-01-15T09:58:01Z", "2026-01-15T09:59:00Z", "2026-01-15T10:00:30Z"):
        assert after_move({**handoff, "handoff_at": cutover}) == {"retry_allowed": False}
    for invalid in ({"thread_id": "incoming"}, {"agent_id": "unknown"}):
        assert after_move({**handoff, **invalid}) == {"retry_allowed": False}
    for created in (None, "2026-01-15T09:58:16Z"):
        assert after_move(handoff, {**parent, "created_at": created}) == {"retry_allowed": False}

    numbered = make_params(now_ms=completed_ms + 120_000, op=slot + ".quota-retry.1")
    numbered["request"]["todo_id"] = None
    retry = numbered["continuation_retry"]
    retry.update(obligation="current", quota_attempt=2)
    refused = retry["prior"]
    refused.update(status="completed", error_code=None, has_error=False, started_at=completed_at,
                   response={"native_loopx": {**native, "error_code": "quota_canonical_source_changed"}})
    assert effect_runtime_result(method, numbered)["retry_operation"] == slot + ".quota-retry.2"
    for change in ({"obligation": "another"}, {"journal": "unknown"}, {"quota_attempt": 1},
                   {"prior": {**refused, "upstream_turn_id": "ran"}}):
        assert not effect_runtime_result(method, {**numbered, "continuation_retry": {**retry, **change}})["retry_allowed"]

    for delta in ({"client_turn_id": "managed.other"}, {"completed_at": completed_at}, {"upstream_turn_id": "ran"},
                  {"automatic_advancement": False}, {"loopx_request": req},
                  *({"response": {"native_loopx": {**native, **change}}} for change in (
                      {"error_code": "input_too_large"}, {"replayed": True}, {"receipt": {}},
                      *({"effects": {**effects, key: True}} for key in effects),
                  ))):
        if "completed_at" not in delta:
            attempt = {**numbered, "continuation_retry": {**retry, "prior": {**refused, **delta}}}
            assert not effect_runtime_result(method, attempt)["retry_allowed"]
        changed = {**proof, "preparation_source": {**parent, **delta}}
        assert not effect_runtime_result(method, {**review_pair, "continuation_retry": changed})["retry_allowed"]

    # Non-quota-retry slot, non-absent journal, upstream started, or protocol_error MUST fail closed.
    for bad in [
        make_params(now_ms=completed_ms + 10_000_000, op="advancement." + "c" * 40 + ".precommit-retry"),
        make_params(now_ms=completed_ms + 10_000_000, error_code="protocol_error"),
        make_params(now_ms=completed_ms + 10_000_000, op="advancement." + "c" * 40 + ".quota-retry.01"),
        make_params(now_ms=completed_ms + 10_000_000, op="advancement.choice." + "c" * 40 + ".quota-retry.1"),
        make_params(now_ms=completed_ms + 10_000_000, journal="zero_write"),
        make_params(now_ms=completed_ms + 10_000_000, upstream_turn_id="upstream-1"),
    ]:
        denied = effect_runtime_result("collaboration.session.managed_turn.admit", bad)
        assert denied["retry_allowed"] is False
        assert "next_eligible_at_ms" not in denied


def test_phase5c_live_recovery_invariants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify all 5 Phase 5C Core recovery invariants (positive + negative boundaries)."""
    from loopx.chat.store import ChatSessionStore
    from loopx.cli_commands.turn_action_selection import NativeTaskSelector, resolve_fresh_turn
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.turn_driver.loop_controller import _interrupted_facts
    import argparse
    from contextlib import nullcontext

    # 1. Bloated-thread rotation persists via real ChatSessionStore.update_session without latest_context_usage.
    store = ChatSessionStore(tmp_path)
    created = store.create_session(
        goal_id="goal-alpha", agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_thread_id="old-thread", executor_endpoint_id="agy-cli",
    )
    sid = created["session_id"]
    from loopx.chat.session_open import rotated_thread_history_changes
    rotated = rotated_thread_history_changes(store.load_session(sid), "new-thread")
    assert rotated
    updated = store.update_session(sid, **rotated, last_error_code=None)
    assert updated["upstream_thread_id"] == "new-thread"

    # 2. TS quotaRecoveryAttempt recovers standalone runtime_unavailable on .precommit-retry & zero-output interrupted turns.
    worktree = str(tmp_path / "wt")
    workspace = str(tmp_path / "repo")
    todo_id = "todo_fixture_phase5c"
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-alpha", "goal_instance_id": None, "session_id": sid,
        "agent_id": "worker-a", "workspace_path": worktree,
    }
    slot = "advancement." + "e" * 40
    completed_at = "2026-01-15T10:00:00Z"
    completed_ms = int(datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

    def admit_retry(op: str, prior_patch: dict[str, Any], retry_patch: dict[str, Any]) -> dict[str, Any]:
        req = {
            "operation": "native_turn", "host": "oar", "actor": actor,
            "turn_instance_id": "managed-session." + op, "todo_id": todo_id,
            "work_kind": "native_turn", "validation_command": None,
        }
        return effect_runtime_result("collaboration.session.managed_turn.admit", {
            "session": {
                "session_id": sid, "status": "ready", "active_turn_id": None,
                "goal_id": "goal-alpha", "goal_instance_id": None, "managed_agent_id": "worker-a",
                "channel_id": "agent.worker-a", "agent_id": "agy-cli", "executor_endpoint_id": "agy-cli",
                "adapter_kind": "oar_runtime", "session_mode": "managed_runtime", "upstream_mode": "default",
                "continue_goal": True, "managed_workspace_path": workspace, "managed_worktree": worktree,
                "managed_worktree_registration": "d" * 64,
            },
            "goal": {
                "goal_id": "goal-alpha", "goal_instance_id": None,
                "workspace_path": workspace, "registered_agents": ["worker-a", "worker-b"],
            },
            "goal_active": True, "observed_worktree": worktree, "queued_turn_count": 0, "request": req,
            "continuation_retry": {
                "quota_recovery": True, "now_ms": completed_ms + 300_000, "journal": "absent", "inspection": None,
                "prior": {
                    "session_id": sid, "client_turn_id": "managed." + op, "origin": "native_loopx",
                    "loopx_execution": True, "status": "failed", "loopx_request": req, "delta_count": 0,
                    "upstream_turn_id": None, "started_at": None, "first_event_at": None,
                    "error_code": "runtime_unavailable", "completed_at": completed_at,
                    "has_error": True, "automatic_advancement": True, "response": None, **prior_patch,
                },
                **retry_patch,
            },
        })

    # 2a. Standalone runtime_unavailable on .precommit-retry transitions to .quota-retry.1; non-absent journal fails closed.
    assert admit_retry(slot + ".precommit-retry", {}, {"pre_dispatch_recovery": True})["retry_operation"] == slot + ".quota-retry.1"
    assert admit_retry(slot + ".precommit-retry", {}, {"pre_dispatch_recovery": True, "journal": "zero_write"})["retry_allowed"] is False

    # 2b. Missing evidence or an explicit Stop cannot become restart authority.
    silent = {"status": "interrupted", "error_code": None, "upstream_turn_id": None}
    assert admit_retry(slot, silent, {})["retry_allowed"] is False
    for intent in (True, None, 0, "false"):
        assert admit_retry(slot, {**silent, "interrupt_requested": intent}, {})["retry_allowed"] is False
    silent["interrupt_requested"] = False
    assert admit_retry(slot, silent, {})["retry_operation"] == slot + ".precommit-retry"
    assert admit_retry(slot, {**silent, "upstream_turn_id": "u-1"}, {})["retry_allowed"] is False
    assert admit_retry(slot, {**silent, "delta_count": 1}, {})["retry_allowed"] is False

    # 2c. lock_acquire_timeout with null effects and absent journal recovers; state_written=True fails closed.
    lock_nl = {
        "schema_version": "loopx_turn_execution_v0", "mode": "run_once", "ok": False,
        "error_code": "lock_acquire_timeout",
        "effects": {"host_invoked": None, "state_written": None, "quota_spent": None, "scheduler_acknowledged": None},
    }
    assert admit_retry(
        slot, {"status": "completed", "error_code": None, "has_error": False, "upstream_turn_id": "u-2", "response": {"native_loopx": lock_nl}},
        {},
    )["retry_operation"] == slot + ".precommit-retry"
    assert admit_retry(
        slot, {"status": "completed", "error_code": None, "has_error": False, "response": {"native_loopx": {**lock_nl, "effects": {**lock_nl["effects"], "state_written": True}}}},
        {},
    )["retry_allowed"] is False

    # 3. resolve_fresh_turn preserves pre-reservation cadence for native_selector.allows when reserve() flipped to minimum_interval_wait.
    pre_cad = {"eligibility": {"state": "eligible", "reason": "owner_minimum_interval", "eligible_now": True, "next_eligible_at_ms": None}}
    wait_cad = {"eligibility": {"state": "waiting", "reason": "minimum_interval_wait", "eligible_now": False, "next_eligible_at_ms": 9999999999999}}
    initial_dec = {
        "ok": True, "should_run": True, "normal_delivery_allowed": True, "effective_action": "normal_run",
        "automation_cadence_readback": pre_cad,
        "action_portfolio": {
            "schema_version": "quota_action_portfolio_v2",
            "selection_policy": {"mode": "agent_choice", "requires_explicit_turn_binding": True, "recommendation_role": "none"},
            "candidates": [{"todo_id": todo_id}, {"todo_id": "todo_fixture_other"}],
        },
    }
    selected_dec = {
        "ok": True, "should_run": True, "normal_delivery_allowed": True, "effective_action": "normal_run",
        "selected_todo": {"todo_id": todo_id}, "automation_cadence_readback": wait_cad,
    }
    seen_allows: list[dict[str, Any]] = []
    calls = {"n": 0}
    from loopx.cli_commands import turn_action_selection as tas
    from loopx.cli_commands.turn_decision import TurnChoiceRequired

    def fake_read(_owner: Any) -> tuple[Any, dict[str, Any]]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise TurnChoiceRequired(initial_dec, "managed-session." + slot)
        return type("Owner", (), {"receipt_bound_todo_id": None, "turn_instance_id": "managed-session." + slot})(), selected_dec

    monkeypatch.setattr(tas, "resolve_turn_read", fake_read)
    monkeypatch.setattr(tas, "agent_lane_lock", lambda **_kw: nullcontext((None, True)))
    monkeypatch.setattr(tas, "managed_cadence_start", lambda **_kw: type("Cad", (), {
        "admit": staticmethod(lambda _i: {"admitted": True, "reserved": True}),
        "confirm": staticmethod(lambda: None),
    })())
    monkeypatch.setattr(tas, "_selection_admission", lambda *_a, **_kw: type("Adm", (), {"launch_lifetime": staticmethod(lambda **_k: nullcontext())})())
    monkeypatch.setattr(tas, "_choice_prompt", lambda *_a, **_kw: "choose")
    args = argparse.Namespace(
        turn_command="run-once", execute=True, host="oar", agent_id="worker-a", goal_id="goal-alpha",
        session_scope="agent", codex_controller_worker_preview=False, codex_operation_tools=False,
        resume_turn_key=None, resume_goal_id=None, resume_agent_id=None, resume_todo_id=None,
        codex_mcp_server_json=None, turn_instance_id="managed-session." + slot,
        automation_id=None, manual_interval_bypass_reason=None, timeout_seconds=None,
        iteration_context="resume", todo_id=None,
    )
    selector = NativeTaskSelector(
        observe=lambda _p, launch, _u: (launch().__enter__() or f'{{"todo_id":"{todo_id}"}}'),
        automatic_ids=(todo_id,),
        still_eligible=lambda _tid, dec: (seen_allows.append(dict(dec)), (dec["automation_cadence_readback"]["eligibility"]["eligible_now"] is True))[1],
    )
    _, returned = resolve_fresh_turn(
        args, read_owner=lambda: None, registry_path=tmp_path / "reg.json",
        runtime_root=tmp_path, goal_ref=None, native_selector=selector,
    )
    assert seen_allows and seen_allows[0]["automation_cadence_readback"] == pre_cad
    assert returned["automation_cadence_readback"] == wait_cad
    assert _interrupted_facts(lock_nl)["interrupted"]["error_code"] == "lock_acquire_timeout"


def test_only_a_known_journal_can_rule_out_absence_without_discovery(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver import journal_store

    actor = {"session_id": "session", "goal_id": "goal", "agent_id": "worker"}
    service = Mock()
    service._request.return_value = {"actor": actor, "turn_instance_id": "slot"}
    probe = mr.quota_recovery_probe(service, actor, todo_id="task")
    key = "sha256:" + "a" * 64
    native = {"ok": False, "error_code": "lock_acquire_timeout", "resume_turn_key": key}
    prior = {"turn_id": "prior", "status": "completed", "completed_at": "2026-01-01T00:00:00Z",
             "response": {"native_loopx": native}}
    path = journal_store.turn_journal_path(tmp_path, goal_id="goal", turn_key=key)
    path.parent.mkdir(parents=True)
    path.write_text("{}", encoding="utf-8")  # Even an unreadable result cannot establish absence.
    with patch.object(mr, "native_goal_source", return_value=(None, tmp_path)), patch.object(
        journal_store, "find_loopx_turn_keys_by_instance", return_value={"slot": None, "slot.replan": key},
    ) as discover:
        assert probe("slot", "slot", prior) is None
        discover.assert_not_called()
        # A missing terminal event cannot prove an initial refusal.
        # A clean opening still requires discovery of competing replans.
        native["error_code"] = "quota_exhausted"
        prior["upstream_turn_id"] = None
        rows = [("turn.queued", {}), ("agent.phase", {"phase": "native_loopx_preparation"}),
                ("native_loopx.result", native), ("turn.completed", {"response": prior["response"]})]
        events = [dict(sequence=i, event_id=str(i), kind=k, payload=p) for i, (k, p) in enumerate(rows, 1)]
        service.store.recovery_events.return_value = events[:-1]
        assert probe("slot", "slot", prior) is None
        discover.assert_not_called()
        service.store.recovery_events.return_value = events
        assert probe("slot", "slot", prior) is None
        discover.assert_called_once()
        discover.reset_mock()
        native["error_code"] = "lock_acquire_timeout"
        path.unlink()
        assert probe("slot", "slot", prior) is None
        discover.assert_called_once_with(tmp_path, goal_id="goal", agent_id="worker",
                                         turn_instance_ids=["slot", "slot.replan"])
        service.admit.assert_not_called()
        discover.return_value = {"slot": None, "slot.replan": None}
        service.admit.return_value = {"retry_allowed": False}
        assert probe("slot", "slot", prior) is None
        service.admit.assert_called_once()
        assert service.admit.call_args.kwargs["continuation_retry"]["journal"] == "absent"

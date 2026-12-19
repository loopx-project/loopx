"""Regression tests for managed continuation liveness after quota exhaustion and writeback lock timeout."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from loopx.capabilities.native_chat import managed_retry as mr
from loopx.capabilities.native_chat.steward_monitor_turns import _is_precommit_retryable_advancement_turn
from loopx.cli_commands.turn_rendering import build_turn_error_payload
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.turn_driver.executor import _run_host_runner
from loopx.hosts.errors import CodexChatAgentError


def test_executor_preserves_host_failure_kind_for_codex_chat_agent_error() -> None:
    def _raise_quota(_request: Any) -> dict[str, Any]:
        raise CodexChatAgentError("Individual quota reached.", gate=None, error_code="quota_exhausted")

    result = _run_host_runner({"prompt": "hi"}, runner=_raise_quota)
    assert result["ok"] is False
    assert result["error_code"] == "quota_exhausted"
    assert result["reason"] == "CodexChatAgentError:quota_exhausted"
    assert result["failure_kind"] == "quota_exhausted"


def test_build_turn_error_payload_preserves_codex_chat_agent_error_code() -> None:
    exc = CodexChatAgentError("Individual quota reached. Resets in 2h32m21s.", gate=None, error_code="quota_exhausted")
    payload = build_turn_error_payload({}, exc, turn_command="run-once")
    assert payload["ok"] is False
    assert payload["error_code"] == "quota_exhausted"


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


def test_steward_managed_mode_admits_quota_unbound_selection_admission_retry() -> None:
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

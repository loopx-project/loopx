"""Error readback preserves uncertainty without inventing execution facts."""
from __future__ import annotations

import pytest

from loopx.cli_commands.turn_decision import FreshTurnDecisionOwner, TurnTodoSelectionError
from loopx.cli_commands.turn_rendering import (
    build_turn_error_payload,
    render_loopx_turn_execution_markdown,
    render_loopx_turn_plan_markdown,
)


@pytest.mark.parametrize("command", ["plan", "run-once"])
@pytest.mark.parametrize("matching_id", [False, True])
def test_selection_refusal_keeps_quota_reason_in_json_and_markdown(command, matching_id):
    calls = []

    def current_decision(**kwargs):
        calls.append(kwargs)
        return {
            "status_health_ok": False,
            "selected_todo": {"todo_id": "todo_fixture"} if matching_id else None,
            "interaction_contract": {"agent_channel": {"delivery_allowed": False}},
            "action_selection_qualification": {
                "requested_todo_id": "todo_fixture", "state": "deferred",
                "reason": "control_repair", "recovery_action": "reenter_guard_without_selection",
            },
        }

    owner = FreshTurnDecisionOwner(
        status_payload={"contract_summary": {"errors": 3}},
        scheduler_execution_context={}, operator_inbox_urgency_projector=lambda **_: {},
        build_turn_decision=current_decision, requested_todo_id="todo_fixture",
    )
    with pytest.raises(TurnTodoSelectionError) as caught:
        owner.resolve()
    assert calls == [{"requested_action_todo_id": "todo_fixture"}]
    result = build_turn_error_payload({}, caught.value, turn_command=command)
    assert result["error_code"] == "turn_todo_selection_deferred"
    assert result["selection_rejection"]["requested_todo_id"] == "todo_fixture"
    assert result["selection_rejection"]["reason_code"] == "control_repair"
    assert result["selection_rejection"]["contract_error_count"] == 3
    assert not any(result["effects"].values())
    assert "journal_observation" not in result
    renderer = render_loopx_turn_plan_markdown if command == "plan" else render_loopx_turn_execution_markdown
    assert "reason=control_repair" in renderer(result)


def test_pre_execution_error_preserves_hook_effects_without_claiming_a_host() -> None:
    result = build_turn_error_payload(
        {"effects": {"state_written": True}}, ValueError("invalid adapter"),
        turn_command="run-once",
    )
    assert result["effects"] == {
        "host_invoked": False, "state_written": True,
        "quota_spent": False, "scheduler_acknowledged": False,
    }
    assert "journal_observation" not in result


def test_interrupted_executor_retains_original_turn_observation_not_a_new_launch() -> None:
    inspection = {
        "journal_consistent": True, "journal_status": "in_progress",
        "completed_phases": ["host_execute", "typed_result", "validation"],
        "recorded_effects": {"host_invoked": True, "state_written": None,
                             "quota_spent": False, "scheduler_acknowledged": False},
        "recovery_decision": {"resume_from": "durable_writeback", "reinvoke_host": False},
        "private_body": "never expose this",
    }
    result = build_turn_error_payload(
        {"transaction": {"turn_key": "sha256:" + "a" * 64}},
        OSError("lost writeback reply"), turn_command="run-once",
        execution_started=True, journal_readback=inspection,
    )
    assert result["effects_scope"] == "current_invocation"
    assert all(value is None for value in result["effects"].values())
    assert result["journal_observation"]["recorded_effects"] == inspection["recorded_effects"]
    assert result["resume_turn_key"] == "sha256:" + "a" * 64
    assert "never expose" not in str(result)
    rendered = render_loopx_turn_execution_markdown(result)
    assert "lost writeback reply" in rendered
    assert "recovery_from: durable_writeback" in rendered
    assert "recovery_reinvoke_host: False" in rendered


def test_unreadable_journal_does_not_replace_original_error_with_false_effects() -> None:
    result = build_turn_error_payload(
        {}, ValueError("completion validation required"), turn_command="run-once",
        execution_started=True,
    )
    assert result["error"] == "completion validation required"
    assert result["effects"]["host_invoked"] is None
    assert result["effects"]["quota_spent"] is None
    assert result["journal_observation"] == {"scope": "original_turn", "status": "unavailable"}


@pytest.mark.parametrize("command", ["plan", "run-once"])
def test_runtime_conflict_preserves_machine_diagnostic_without_parsing_message(command):
    from loopx.control_plane.effect_runtime import EffectRuntimeConflict

    result = build_turn_error_payload(
        {"transaction": {"turn_key": "sha256:" + "b" * 64}},
        EffectRuntimeConflict("The operation was refused", diagnostic_code="goal_stopped"),
        turn_command=command, execution_started=True,
    )
    assert result["error_code"] == "goal_stopped"
    assert result["error"] == "The operation was refused"
    assert all(value is None for value in result["effects"].values())
    if command == "run-once":
        assert result["resume_turn_key"] == "sha256:" + "b" * 64


@pytest.mark.parametrize("command", ["plan", "run-once"])
def test_missing_node_preserves_probe_diagnostic_before_execution(command):
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeNodeProbeError

    refusal = EffectRuntimeNodeProbeError("Runtime prerequisite unavailable", diagnostic_code="node_unavailable")
    result = build_turn_error_payload({}, refusal, turn_command=command)

    assert result["ok"] is False
    assert result["error"] == "Runtime prerequisite unavailable"
    assert result["diagnostic_code"] == "node_unavailable"
    assert "loopx doctor --deep" in result["recommended_action"]
    assert result["effects"] == {
        "host_invoked": False, "state_written": False,
        "scheduler_acknowledged": False, "quota_spent": False,
    }


def test_generic_error_does_not_invent_a_machine_diagnostic():
    result = build_turn_error_payload({}, ValueError("goal_stopped"), turn_command="run-once")
    assert "error_code" not in result


def test_ordinary_turn_cli_keeps_runtime_conflict_after_host_result(tmp_path, monkeypatch, capsys):
    import json
    import sys

    from loopx.cli import main
    from loopx.control_plane.effect_runtime import EffectRuntimeConflict
    from loopx.control_plane.turn_driver import executor
    from tests.test_loopx_turn_codex_cli import _fake_codex
    from tests.test_loopx_turn_driver import _write_live_fixture

    project, runtime, registry = _write_live_fixture(tmp_path)
    executable, log = _fake_codex(tmp_path)
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    original_write = executor._write_journal
    rejected = []

    def reject_result(path, journal, **kwargs):
        if "host_result" in journal:
            rejected.append(journal["turn_key"])
            raise EffectRuntimeConflict("Result no longer accepted", diagnostic_code="goal_stopped")
        return original_write(path, journal, **kwargs)

    monkeypatch.setattr(executor, "_write_journal", reject_result)
    code = main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--host", "codex-cli", "--project", str(project), "--codex-bin", str(executable),
        "--codex-sandbox", "read-only", "--no-global-sync", "--iteration-context", "fresh",
        "--turn-instance-id", "runtime-conflict-after-host-result",
        "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]), "--execute",
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1 and rejected and log.exists(), payload
    assert payload["error_code"] == "goal_stopped"
    assert payload["resume_turn_key"] == rejected[0]
    assert payload["effects"]["quota_spent"] is None
    observation = payload["journal_observation"]
    assert observation["status"] == "observed"
    assert observation["completed_phases"] == []
    assert observation["recorded_effects"]["quota_spent"] is False


def test_existing_exception_code_and_payload_keep_precedence():
    from loopx.control_plane.effect_runtime import EffectRuntimeConflict

    class CodedConflict(EffectRuntimeConflict):
        code = "existing_boundary_code"
        payload = {"reason": "existing_reason"}

    result = build_turn_error_payload(
        {}, CodedConflict("refused", diagnostic_code="goal_stopped"), turn_command="run-once",
    )
    assert result["error_code"] == "existing_boundary_code"
    assert result["reason"] == "existing_reason"


def test_turn_decision_resolve_and_advisory_primary_share_single_effect_runtime_request_scope(monkeypatch) -> None:
    import loopx.cli_commands.turn_decision as turn_decision
    import loopx.control_plane.effect_runtime as effect_runtime

    advisory_scopes = []

    def build_advisory(*, requested_action_todo_id=None):
        advisory_scopes.append((requested_action_todo_id, effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        if requested_action_todo_id is None:
            return {"selected_todo": {"todo_id": "todo_primary"}}
        return {
            "ok": True, "should_run": True, "normal_delivery_allowed": True,
            "selected_todo": {"todo_id": requested_action_todo_id, "selection_binding": "pending_action_selection"},
            "interaction_contract": {"agent_channel": {"must_attempt": True, "delivery_allowed": True}},
        }

    monkeypatch.setattr(
        turn_decision,
        "turn_controller_advisory_primary",
        lambda _decision: ("todo_primary", {"candidate_count": 1}),
    )

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    advisory_result = turn_decision.apply_controller_advisory_primary(build_advisory)
    assert advisory_result["selected_todo"]["selected_by"] == "turn_controller_advisory_primary"
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert [todo for todo, _ in advisory_scopes] == [None, "todo_primary"]
    assert all(scope is not None for _, scope in advisory_scopes)
    assert len({id(scope) for _, scope in advisory_scopes}) == 1

    resolve_scopes = []

    def build_rejected(*, requested_action_todo_id=None):
        resolve_scopes.append(("build_turn_decision", effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        return {"selected_todo": None, "action_selection_qualification": {"requested_todo_id": requested_action_todo_id}}

    def spy_rejection(method, payload):
        resolve_scopes.append((method, effect_runtime._REQUEST_RUNTIME_REVISION.get()))
        return {
            "error_code": "turn_todo_selection_deferred",
            "selection_rejection": {"requested_todo_id": payload["requested_todo_id"], "reason_code": "control_repair"},
        }

    monkeypatch.setattr(turn_decision, "effect_runtime_result", spy_rejection)
    owner = FreshTurnDecisionOwner(
        status_payload={"contract_summary": {"errors": 1}},
        scheduler_execution_context={},
        operator_inbox_urgency_projector=lambda **_: {},
        build_turn_decision=build_rejected,
        requested_todo_id="todo-missing",
    )

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    with pytest.raises(TurnTodoSelectionError):
        owner.resolve()
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert [step for step, _ in resolve_scopes] == ["build_turn_decision", "turn.selection.rejection"]
    assert all(scope is not None for _, scope in resolve_scopes)
    assert len({id(scope) for _, scope in resolve_scopes}) == 1

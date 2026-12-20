from __future__ import annotations

import json
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from loopx.cli_commands.turn_run_once_host_wiring import resolve_turn_host_execution_binding
from loopx.control_plane.turn_driver.decision_capture import LocalChatHostRunner
from loopx.control_plane.turn_driver.executor import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    _host_result_stage,
)
from loopx.control_plane.turn_driver.recovery import host_result_contract_retry_remediation


def _sample_plan() -> dict[str, Any]:
    return {
        "schema_version": "loopx_turn_plan_v0",
        "executable": True,
        "execution_mode": "isolated-headless",
        "transaction": {
            "turn_key": "sha256:test-contract-remediation-turn-key",
            "lineage": {
                "goal_id": "goal-alpha",
                "agent_id": "agent-alpha",
                "todo_id": "todo_alpha",
            },
            "settlement_identity": {
                "effect_id": "goal-alpha:agent-alpha:todo_alpha:turn-1",
                "goal_id": "goal-alpha",
                "agent_id": "agent-alpha",
                "todo_id": "todo_alpha",
                "turn_instance_id": "turn-1",
            },
        },
        "host": {
            "kind": "codex-app-server",
            "executable": "built-in",
        },
        "execution_profile": {
            "minimum_scale": "implementation",
        },
    }


def _valid_result(turn_key: str) -> dict[str, Any]:
    return {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": "validated_progress",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "validated_progress",
        "summary": "Implemented bounded fix and verified tests.",
        "recommended_action": "Continue next verification slice.",
        "next_action": "Run follow-up integration check.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Goal remains active with open acceptance criteria.",
        "work_evidence": ["artifact:src/service.py"],
        "validation_evidence": ["check:pytest-service"],
        "progress_observation_json": json.dumps(
            {
                "schema_version": "typed_progress_observation_v0",
                "work_item_id": "todo_alpha",
                "result_class": "advanced",
                "surface_id": "surface-service",
                "hypothesis_id": "hypothesis-fix",
                "probe_kind": "unit-test",
                "evidence_ids": ["check:pytest-service"],
            },
            separators=(",", ":"),
        ),
    }


def _invalid_enum_result(turn_key: str) -> dict[str, Any]:
    bad = _valid_result(turn_key)
    bad["delivery_batch_scale"] = "large"
    bad["delivery_outcome"] = "verified"
    return bad


def _run_stage(
    tmp_path: Path,
    host_runner: LocalChatHostRunner,
) -> tuple[dict[str, Any] | None, list[str], dict[str, Any] | None]:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    journal: dict[str, Any] = {
        "schema_version": "loopx_turn_journal_v0",
        "turn_key": turn_key,
        "status": "running",
        "completed_phases": [],
        "plan": plan,
    }
    effects = {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    return _host_result_stage(
        plan,
        {
            "turn_key": turn_key,
            "session": {},
            "turn_envelope": {"contract_capsule": {"execution_profile": plan["execution_profile"]}},
        },
        project=tmp_path,
        argv=None,
        host_runner=host_runner,
        timeout_seconds=30,
        host_launch_guard=None,
        confirm_start=None,
        journal=journal,
        persist_journal=lambda _j: None,
        effects=effects,
        completion_lifecycle_configured=False,
        usage_runtime_root=tmp_path,
        usage_goal_id="goal-alpha",
    )


def test_local_chat_host_runner_remediates_host_result_contract_once(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls: list[str] = []

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    def remediate(
        _req: dict[str, Any],
        rejected: dict[str, Any],
        remediation: str,
    ) -> dict[str, Any]:
        calls.append(remediation)
        assert rejected["delivery_batch_scale"] == "large"
        assert "delivery_batch_scale" in remediation
        assert "delivery_outcome" in remediation
        return _valid_result(turn_key)

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["delivery_batch_scale"] == "implementation"
    assert normalized["delivery_outcome"] == "outcome_progress"
    assert phases == ["host_execute", "typed_result"]
    assert len(calls) == 1


def test_local_chat_host_runner_remediation_fails_closed_when_still_invalid(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls = 0

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return _invalid_enum_result(turn_key)

    normalized, _phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert normalized is None
    assert terminal is not None
    assert terminal["result_kind"] == "validation_failed"
    assert terminal["validation_stage"] == "host_result_contract"
    assert calls == 1


def test_local_chat_host_runner_remediation_rejects_mismatched_turn_key(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        return _valid_result("sha256:tampered-different-turn-key")

    normalized, _phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert normalized is None
    assert terminal is not None
    assert terminal["result_kind"] == "validation_failed"
    assert terminal["validation_stage"] == "host_result_contract"


def test_local_chat_host_runner_remediation_exception_fails_closed(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        raise RuntimeError("transient transport failure")

    normalized, _phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert normalized is None
    assert terminal is not None
    assert terminal["result_kind"] == "validation_failed"
    assert terminal["validation_stage"] == "host_result_contract"


def test_host_result_contract_retry_remediation_preserves_multi_field_errors() -> None:
    reason = (
        "invalid progress observation: result_class must be one of: advanced, unchanged, blocked; "
        "delivery_batch_scale must be one of: test_only, single_surface, multi_surface, implementation; "
        "delivery_outcome must be one of: surface_only, outcome_gap, outcome_progress, primary_goal_outcome; "
        "work_evidence must contain at most 8 items; "
        "validation_evidence items must contain at most 240 characters; "
        "path_delta_mode must be unchanged or material_replan"
    )
    guidance = host_result_contract_retry_remediation(
        {
            "plan": _sample_plan(),
            "validation_stage": "host_result_contract",
            "reason": reason,
        }
    )
    assert guidance is not None
    assert "work_evidence must contain at most 8 items" in guidance
    assert "path_delta_mode must be unchanged or material_replan" in guidance


def test_resolve_turn_host_execution_binding_wires_remediate_contract(tmp_path: Path) -> None:
    seen: list[tuple[str, bool]] = []

    class _FakeAdmission:
        def with_launch_decision(self, _fn: Any) -> "_FakeAdmission":
            return self

        def launch_lifetime(self, *, operation: str) -> Any:
            seen.append((f"launch:{operation}", True))
            return nullcontext()

        def running_lifetime(self, *, operation: str) -> Any:
            seen.append((f"running:{operation}", True))
            return nullcontext()
    def native_runner(request: dict[str, Any], _launch: Any) -> dict[str, Any]:
        return {"ok": True, "turn_key": request["turn_key"]}

    def native_remediate(
        request: dict[str, Any],
        _rejected: dict[str, Any],
        remediation: str,
        launch: Any,
    ) -> dict[str, Any]:
        with launch():
            return {"remediated": True, "turn_key": request["turn_key"], "hint": remediation}

    setattr(native_runner, "remediate_contract", native_remediate)

    runner, _resolver, _op = resolve_turn_host_execution_binding(
        args=Namespace(host="codex-app-server", goal_id="goal-alpha", agent_id="agent-alpha"),
        payload={},
        transaction={},
        settlement_identity=None,  # type: ignore[arg-type]
        role_preview=None,
        strategy_config={},
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        project=tmp_path,
        goal_ref=None,
        goal_admission=_FakeAdmission(),  # type: ignore[arg-type]
        operator_environ={},
        current_launch_decision=lambda _p: {},
        bind_heartbeat_settlement_receipt=lambda *_a, **_kw: None,
        native_host_runner=native_runner,
        native_session_binding_resolver=lambda _req: {},
        on_candidate_session_stored=None,
        observe_usage=lambda _u: None,
        observe_codex_usage=False,
        run_once_module=object(),
    )
    assert isinstance(runner, LocalChatHostRunner)
    assert runner.remediate_contract is not None
    repaired = runner.remediate_contract({"turn_key": "tk-1"}, {"bad": True}, "fix fields")
    assert repaired == {"remediated": True, "turn_key": "tk-1", "hint": "fix fields"}
    assert seen == [("running:native_conversation_turn_launch", True)]


def test_autonomous_replan_remediation_includes_private_evidence_scrubbing_guidance() -> None:
    replan_plan = {
        "goal_id": "goal-alpha",
        "agent_id": "agent-alpha",
        "transaction": {
            "settlement_plan": {
                "identity": {
                    "binding_kind": "autonomous_replan",
                    "goal_id": "goal-alpha",
                    "agent_id": "agent-alpha",
                    "replan_obligation_id": "replan-test-1",
                }
            }
        },
        "route": {"selected_todo": None},
        "work_contract": {"selected_todo": None},
    }
    guidance = host_result_contract_retry_remediation(
        {
            "plan": replan_plan,
            "validation_stage": "host_result_contract",
            "reason": "host_result.validation_evidence[1] contains a private-looking value; keep raw evidence in private payloads",
        }
    )
    assert guidance is not None
    assert "Todo-less autonomous_replan Turn" in guidance
    assert "Do not replay the rejected JSON unchanged" in guidance
    assert "Replace absolute local paths or private identifiers in evidence" in guidance


def _unsupported_kind_result(turn_key: str) -> dict[str, Any]:
    return {
        "schema_version": "loopx_turn_result_v0",
        "turn_key": turn_key,
        "result_kind": "wait",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "unsupported_host_result_kind",
        "next_action": "Host returned unsupported result_kind ''.",
        "vision_unchanged_reason": "host adapter could not accept the returned result kind",
    }


def test_local_chat_host_runner_remediates_unsupported_host_result_kind_once(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls: list[str] = []

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _unsupported_kind_result(turn_key)

    def remediate(
        _req: dict[str, Any],
        rejected: dict[str, Any],
        remediation: str,
    ) -> dict[str, Any]:
        calls.append(remediation)
        assert rejected["classification"] == "unsupported_host_result_kind"
        assert "result_kind" in remediation
        assert "not 'status'" in remediation
        return _valid_result(turn_key)

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == "validated_progress"
    assert phases == ["host_execute", "typed_result"]
    assert len(calls) == 1


def test_local_chat_host_runner_unsupported_result_kind_fails_closed_when_remediation_rejected(
    tmp_path: Path,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    bad_replies: list[dict[str, Any] | None] = [
        None,
        _unsupported_kind_result(turn_key),
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "no_typed_host_result",
            "next_action": "Host returned no typed JSON result.",
            "vision_unchanged_reason": "host adapter could not confirm a material change",
        },
        _valid_result("sha256:tampered-different-turn-key"),
        _invalid_enum_result(turn_key),
    ]

    for index, reply in enumerate(bad_replies):
        calls = 0

        def run_host(_req: dict[str, Any]) -> dict[str, Any]:
            return _unsupported_kind_result(turn_key)

        def remediate(
            _req: dict[str, Any],
            _rejected: dict[str, Any],
            _rem: str,
            *,
            _reply: dict[str, Any] | None = reply,
        ) -> dict[str, Any] | None:
            nonlocal calls
            calls += 1
            return _reply

        normalized, phases, terminal = _run_stage(
            tmp_path / f"case-{index}",
            LocalChatHostRunner(run_host, remediate_contract=remediate),
        )
        assert terminal is None
        assert normalized is not None
        assert normalized["result_kind"] == "wait"
        assert normalized["classification"] == "unsupported_host_result_kind"
        assert phases == ["host_execute", "typed_result"]
        assert calls == 1


def test_local_chat_host_runner_does_not_remediate_intentional_wait_or_no_typed_host_result(
    tmp_path: Path,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    non_remediable = (
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "wait",
            "next_action": "Waiting for external review.",
            "vision_unchanged_reason": "waiting on external dependency",
        },
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "no_typed_host_result",
            "next_action": "Host returned plain markdown.",
            "vision_unchanged_reason": "host adapter could not confirm a material change",
        },
    )

    for index, wait_result in enumerate(non_remediable):
        calls = 0

        def run_host(_req: dict[str, Any], *, _wait: dict[str, Any] = wait_result) -> dict[str, Any]:
            return dict(_wait)

        def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            return _valid_result(turn_key)

        normalized, _phases, terminal = _run_stage(
            tmp_path / f"no-rem-{index}",
            LocalChatHostRunner(run_host, remediate_contract=remediate),
        )
        assert terminal is None
        assert normalized is not None
        assert normalized["result_kind"] == "wait"
        assert normalized["classification"] == wait_result["classification"]
        assert calls == 0

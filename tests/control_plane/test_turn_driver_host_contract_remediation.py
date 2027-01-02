from __future__ import annotations

import json
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands.turn_run_once_host_wiring import resolve_turn_host_execution_binding
from loopx.control_plane.turn_driver.decision_capture import InvalidCorrectionFormat, LocalChatHostRunner
from loopx.control_plane.turn_driver.executor import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    _host_result_stage,
)
from loopx.control_plane.turn_driver.host_candidate import HostResultWithSyntheticWait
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
    *, completion_lifecycle_configured: bool = False,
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
        completion_lifecycle_configured=completion_lifecycle_configured,
        usage_runtime_root=tmp_path,
        usage_goal_id="goal-alpha",
    )


@pytest.mark.parametrize("classification", [
    "validated_progress",
    "unsupported_host_result_kind",
    "no_typed_host_result",
    "missing_host_execution_evidence",
])
def test_local_chat_host_runner_remediates_host_result_contract_once(
    tmp_path: Path, classification: str,
) -> None:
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
        return {**_valid_result(turn_key), "classification": classification}

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == "validated_progress"
    assert normalized["classification"] == classification
    assert normalized["delivery_batch_scale"] == "implementation"
    assert normalized["delivery_outcome"] == "outcome_progress"
    assert phases == ["host_execute", "typed_result"]
    assert len(calls) == 1


def test_contract_corrections_follow_latest_errors_without_replaying_work(tmp_path: Path) -> None:
    key = _sample_plan()["transaction"]["turn_key"]
    replies = [
        _invalid_enum_result(key),
        {**_valid_result(key), "delivery_outcome": "verified"},
        {**_valid_result(key), "delivery_batch_scale": "large"},
        _valid_result(key),
    ]
    launches = []
    rejected = []
    prompts = []

    def run_host(request):
        launches.append(request["turn_key"])
        return replies[0]

    def correct(_request, candidate, prompt):
        rejected.append(candidate)
        prompts.append(prompt)
        return replies[len(prompts)]

    normalized, phases, terminal = _run_stage(tmp_path, LocalChatHostRunner(run_host, correct))
    assert launches == [key]
    assert rejected == replies[:3]
    assert all(f"{i}/3" in prompt for i, prompt in enumerate(prompts, 1))
    assert "delivery_outcome" in prompts[1] and "delivery_batch_scale" not in prompts[1]
    assert "delivery_batch_scale" in prompts[2] and "delivery_outcome" not in prompts[2]
    assert terminal is None and normalized is not None
    assert normalized["delivery_batch_scale"] == "implementation"
    assert phases == ["host_execute", "typed_result"]


def test_second_correction_redacts_new_private_evidence_and_stops_on_success(tmp_path: Path) -> None:
    key = _sample_plan()["transaction"]["turn_key"]
    prompts = []
    private_path = "/tmp/fixture-private/initial/solution-validated.py"

    def correct(_request, _candidate, prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {**_valid_result(key), "work_evidence": [private_path]}
        return _valid_result(key)

    normalized, _, terminal = _run_stage(
        tmp_path, LocalChatHostRunner(lambda _: _invalid_enum_result(key), correct)
    )
    assert terminal is None and normalized is not None
    assert len(prompts) == 2
    assert "work_evidence" in prompts[1] and "fixture-private" not in prompts[1]
    assert "delivery_batch_scale" not in prompts[1]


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
    assert calls == 3


@pytest.mark.parametrize("forbidden", [
    {"turn_key": "sha256:tampered-different-turn-key"},
    {"result_kind": "validated_completion"},
])
@pytest.mark.parametrize("initial", [True, False])
def test_correction_stops_on_wrong_turn_or_forbidden_completion(
    tmp_path: Path, forbidden: dict[str, str], initial: bool,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return {**_invalid_enum_result(turn_key), **(forbidden if initial else {})}

    calls = 0

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {**_valid_result(turn_key), **forbidden}

    normalized, _phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert normalized is None
    assert terminal is not None
    assert terminal["result_kind"] == "validation_failed"
    assert terminal["validation_stage"] == "host_result_contract"
    assert calls == (0 if initial else 1)


def test_local_chat_host_runner_remediation_exception_fails_closed(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    calls = 0

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise RuntimeError("transient transport failure")

    normalized, _phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert normalized is None
    assert terminal is not None
    assert terminal["result_kind"] == "validation_failed"
    assert terminal["validation_stage"] == "host_result_contract"
    assert calls == 1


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
        assert calls == (1 if reply is None or reply["turn_key"] != turn_key else 3)


def _missing_evidence_result(turn_key: str) -> dict[str, Any]:
    return HostResultWithSyntheticWait(
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "missing_host_execution_evidence",
            "next_action": (
                "Codex app-server returned a material result without required work_evidence; "
                "rerun with typed public-safe work evidence."
            ),
            "vision_unchanged_reason": "host adapter could not accept material work without typed evidence",
        },
        fallback_classification="missing_host_execution_evidence",
    )


@pytest.mark.parametrize(
    ("expected_kind", "completion_lifecycle_configured"),
    [
        ("validated_progress", False),
        ("validated_completion", True),
    ],
)
def test_local_chat_host_runner_remediates_missing_host_execution_evidence(
    tmp_path: Path,
    expected_kind: str,
    completion_lifecycle_configured: bool,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls: list[str] = []

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _missing_evidence_result(turn_key)

    def remediate(
        _req: dict[str, Any],
        rejected: dict[str, Any],
        remediation: str,
    ) -> dict[str, Any]:
        calls.append(remediation)
        assert rejected["classification"] == "missing_host_execution_evidence"
        assert "work_evidence" in remediation
        assert "validation_evidence" in remediation
        return {**_valid_result(turn_key), "result_kind": expected_kind}

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
        completion_lifecycle_configured=completion_lifecycle_configured,
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == expected_kind
    assert normalized["work_evidence"] == ["artifact:src/service.py"]
    assert normalized["validation_evidence"] == ["check:pytest-service"]
    assert phases == ["host_execute", "typed_result"]
    assert len(calls) == 1


def test_local_chat_host_runner_missing_evidence_fails_closed_when_remediation_rejected(
    tmp_path: Path,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    bad_replies: list[tuple[dict[str, Any] | None, int]] = [
        (_missing_evidence_result(turn_key), 3),
        (None, 1),
        (_unsupported_kind_result(turn_key), 3),
        (_valid_result("sha256:tampered-different-turn-key"), 1),
        ({**_valid_result(turn_key), "result_kind": "validated_completion"}, 1),
        (_invalid_enum_result(turn_key), 3),
    ]

    for index, (reply, expected_calls) in enumerate(bad_replies):
        calls = 0

        def run_host(_req: dict[str, Any]) -> dict[str, Any]:
            return _missing_evidence_result(turn_key)

        def remediate(
            _req: dict[str, Any],
            _rejected: dict[str, Any],
            remediation: str,
            *,
            _reply: dict[str, Any] | None = reply,
        ) -> dict[str, Any] | None:
            nonlocal calls
            calls += 1
            if _reply is not None and _reply.get("classification") == "missing_host_execution_evidence":
                assert "work_evidence" in remediation
            return _reply

        normalized, phases, terminal = _run_stage(
            tmp_path / f"missing-ev-case-{index}",
            LocalChatHostRunner(run_host, remediate_contract=remediate),
        )
        assert terminal is None
        assert normalized is not None
        assert normalized["result_kind"] == "wait"
        assert normalized["classification"] == "missing_host_execution_evidence"
        assert phases == ["host_execute", "typed_result"]
        assert calls == expected_calls


def test_local_chat_host_runner_missing_evidence_exception_fails_closed(tmp_path: Path) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls = 0

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _missing_evidence_result(turn_key)

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _rem: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise RuntimeError("transient transport failure")

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == "wait"
    assert normalized["classification"] == "missing_host_execution_evidence"
    assert phases == ["host_execute", "typed_result"]
    assert calls == 1


def test_local_chat_host_runner_rejects_missing_evidence_wait_during_other_remediation(
    tmp_path: Path,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    prompts: list[str] = []

    def run_host(_req: dict[str, Any]) -> dict[str, Any]:
        return _invalid_enum_result(turn_key)

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], prompt: str) -> dict[str, Any]:
        prompts.append(prompt)
        if len(prompts) == 1:
            return _missing_evidence_result(turn_key)
        return _valid_result(turn_key)

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(run_host, remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == "validated_progress"
    assert phases == ["host_execute", "typed_result"]
    assert len(prompts) == 2
    assert "delivery_batch_scale" in prompts[0]
    assert "work_evidence" in prompts[1]


def test_local_chat_host_runner_preserves_intentional_missing_evidence_wait_during_remediation(
    tmp_path: Path,
) -> None:
    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    calls = 0

    def remediate(_req: dict[str, Any], _rejected: dict[str, Any], _prompt: str) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "schema_version": "loopx_turn_result_v0",
                "turn_key": turn_key,
                "result_kind": "wait",
                "completed_phases": ["host_execute", "typed_result"],
                "classification": "missing_host_execution_evidence",
                "summary": "Work is not complete yet; awaiting receipt.",
                "next_action": "Wait for the prior execution receipt.",
                "vision_unchanged_reason": "waiting on prior receipt",
            }
        return _valid_result(turn_key)

    normalized, phases, terminal = _run_stage(
        tmp_path,
        LocalChatHostRunner(lambda _req: _invalid_enum_result(turn_key), remediate_contract=remediate),
    )
    assert terminal is None
    assert normalized is not None
    assert normalized["result_kind"] == "wait"
    assert normalized["classification"] == "missing_host_execution_evidence"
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
            "classification": "waiting_for_external_input",
            "next_action": "Waiting for external input.",
            "vision_unchanged_reason": "waiting on external input",
        },
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "next_action": "Waiting without classification.",
            "vision_unchanged_reason": "waiting with omitted classification",
        },
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": turn_key,
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "classification": "missing_host_execution_evidence",
            "summary": "Work is still pending receipt from previous host execution.",
            "next_action": "Wait for the prior execution receipt before continuing.",
            "vision_unchanged_reason": "waiting on previous execution receipt",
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
        assert normalized.get("classification") == wait_result.get("classification")
        assert calls == 0


def test_remediation_raw_reply_matches_turn_rejects_plain_text_mismatched_key_and_invalid_kind() -> None:
    from loopx.capabilities.native_chat.steward_turn_execution import (
        _remediation_raw_reply_matches_turn,
    )

    with pytest.raises(InvalidCorrectionFormat, match="JSON object"):
        _remediation_raw_reply_matches_turn("plain markdown reply", expected_turn_key="tk-1")
    assert (
        _remediation_raw_reply_matches_turn(
            '{"turn_key": "tk-other", "result_kind": "validated_progress"}',
            expected_turn_key="tk-1",
        )
        is None
    )
    assert (
        _remediation_raw_reply_matches_turn(
            '{"turn_key": "tk-1", "result_kind": "validated_completion"}',
            expected_turn_key="tk-1",
            allow_completion=False,
        )
        is None
    )
    assert (
        _remediation_raw_reply_matches_turn(
            '{"turn_key": "tk-1", "result_kind": "validated_completion"}',
            expected_turn_key="tk-1",
            allow_completion=True,
        )
        == "validated_completion"
    )
    assert (
        _remediation_raw_reply_matches_turn(
            '{"result_kind": "validated_progress"}',
            expected_turn_key="tk-1",
        )
        == "validated_progress"
    )


@pytest.mark.parametrize("mode", [
    "codex", "completion", "missing_evidence", "intentional_missing_evidence_wait",
    "oar_backend", "private_offer", "wrong_turn",
    "forbidden_completion", "initial_wrong_turn", "initial_forbidden_completion",
])
def test_execute_steward_turn_wires_readonly_bounded_remediation_for_codex_adapter(
    tmp_path: Path,
    monkeypatch: Any,
    mode: str,
) -> None:
    import json
    import threading
    from loopx.capabilities.native_chat import steward_turn_execution as ste
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    key = _sample_plan()["transaction"]["turn_key"]
    captured_runners: list[Any] = []
    adapter_calls: list[dict[str, Any]] = []
    launch_events: list[str] = []

    class _FakeCodexAdapter(CodexAppServerAdapter):
        def __init__(self) -> None:
            self.session = type(
                "_Sess",
                (),
                {
                    "thread_id": "th-codex-rem-1",
                    "context_generation": "gen-1",
                    "_launch_guard": None,
                },
            )()

        @property
        def upstream_thread_id(self) -> str:
            return "th-codex-rem-1"

        @property
        def uses_oar_backend(self) -> bool:
            return mode == "oar_backend"

        def native_task_network_disabled(self) -> bool:
            return True

        def start_native_task_turn(
            self,
            message: str,
            event_sink: Any,
            policy: dict[str, Any],
            *,
            on_usage_observed: Any = None,
            on_task_completed: Any = None,
        ) -> dict[str, Any]:
            del event_sink, on_usage_observed, on_task_completed
            guard = self.session._launch_guard
            if guard is not None:
                with guard():
                    launch_events.append(f"guard:{len(adapter_calls)}")
            adapter_calls.append({"message": message, "policy": dict(policy)})
            if len(adapter_calls) == 1:
                if mode == "intentional_missing_evidence_wait":
                    return {"message": json.dumps({
                        "turn_key": key,
                        "result_kind": "wait",
                        "classification": "missing_host_execution_evidence",
                        "summary": "Work is not finished yet; awaiting prior receipt.",
                        "next_action": "Wait for the prior host execution receipt.",
                    })}
                if mode == "missing_evidence":
                    drifted = _valid_result(key)
                    drifted.pop("work_evidence")
                    drifted["changes"] = ["src/service.py"]
                    return {"message": json.dumps(drifted)}
                initial = _invalid_enum_result(key)
                if mode == "initial_wrong_turn":
                    initial["turn_key"] = "other-turn"
                if mode in ("initial_forbidden_completion", "completion"):
                    initial["result_kind"] = "validated_completion"
                return {"message": json.dumps(initial)}
            if len(adapter_calls) == 2:
                if mode == "missing_evidence":
                    still_missing = _valid_result(key)
                    still_missing.pop("work_evidence")
                    return {"message": json.dumps(still_missing)}
                return {"message": "broken JSON with private-marker"}
            if len(adapter_calls) == 3:
                if mode == "missing_evidence":
                    return {"message": json.dumps(_valid_result(key))}
                if mode == "wrong_turn":
                    return {"message": json.dumps(_valid_result("other-turn"))}
                if mode == "forbidden_completion":
                    return {"message": '{"result_kind":"validated_completion"}'}
                return {"message": '{"status":"done"}'}
            corrected = _valid_result(key)
            if mode == "completion":
                corrected["result_kind"] = "validated_completion"
            return {"message": json.dumps(corrected)}

    req = {
        "work_kind": "native_turn",
        "host": "codex-app-server",
        "turn_instance_id": "managed-session.advancement.rem.1",
        "todo_id": "todo_rem_1",
        "actor": {
            "schema_version": "loopx_managed_session_actor_v0",
            "goal_id": "g1",
            "agent_id": "worker-1",
            "session_id": "s1",
            "workspace_path": str(tmp_path),
        },
    }

    class _FakeStore:
        def load_turn(self, _sid: str, _tid: str) -> dict[str, Any]:
            return {"turn_id": "t1", "loopx_request": req}

        def load_session(self, _sid: str) -> dict[str, Any]:
            return {"session_id": "s1", "continue_goal": False}

        def load_unconsumed_initial_input(self, _sid: str) -> None:
            return None

        def append_event(self, *_a: Any, **_kw: Any) -> None:
            pass

        def turn_for_client(self, *_a: Any, **_kw: Any) -> None:
            return None

        def queued_turns(self, _sid: str) -> list[dict[str, Any]]:
            return []

    class _FakeHost:
        store = _FakeStore()
        controller = type(
            "_Ctrl",
            (),
            {
                "registry_path": tmp_path / "registry.json",
                "coordination_runtime_root": tmp_path / "runtime",
                "store": store,
                "closed": threading.Event(),
                "steering_writes": type("_Sw", (), {"wait": lambda self, *_a: None})(),
            },
        )()
        bindings = None

        def _admit(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {
                "actor": req["actor"],
                "session_permission_mode": "workspace_write",
                "observation_only": False,
                "workspace_path": str(tmp_path),
                "goal_workspace_path": str(tmp_path),
            }

        def _observe(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"ok": True}

        def _report_validator(self, *_a: Any, **_kw: Any) -> Any:
            return lambda *_va, **_vkw: {"status": "passed"}

        def _task_execution_lease(self, *_a: Any, **_kw: Any) -> Any:
            return nullcontext({
                "schema_version": "task_lease_v0", "status": "active", "version": 1,
                "goal_id": "g1", "owner": "worker-1", "todo_id": "todo_rem_1", "write_scopes": ["**"],
            })

        def _task_lease_proof(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {}

    def fake_handle_turn_command(*_a: Any, **kwargs: Any) -> tuple[int, str]:
        runner = kwargs["native_host_runner"]
        captured_runners.append(runner)
        native_request = {
            "turn_key": key,
            "prompt": "execute task",
            "turn_envelope": {"contract_capsule": {"execution_profile": _sample_plan()["execution_profile"]}},
        }
        remediate = getattr(runner, "remediate_contract", None)
        assert callable(remediate)
        remediated, _, failure = _run_stage(
            tmp_path,
            LocalChatHostRunner(
                lambda _: runner(native_request, nullcontext),
                lambda _, rejected, prompt: remediate(native_request, rejected, prompt, nullcontext),
            ),
            completion_lifecycle_configured=mode == "completion",
        )
        if mode == "intentional_missing_evidence_wait":
            assert failure is None and remediated is not None
            assert remediated["result_kind"] == "wait"
            assert remediated["classification"] == "missing_host_execution_evidence"
            assert len(adapter_calls) == 1
            return 0, json.dumps({"ok": True, "status": "stopped", "result_kind": "wait"})
        if mode in ("initial_wrong_turn", "initial_forbidden_completion"):
            assert len(adapter_calls) == 1
            assert failure is not None or (remediated and remediated["result_kind"] == "wait")
            return 0, json.dumps({"ok": False, "status": "failed", "result_kind": "validation_failed"})
        if mode not in ("codex", "completion", "missing_evidence"):
            assert remediated is None and failure is not None
            assert len(adapter_calls) == (1 if mode in ("oar_backend", "private_offer") else 3)
            return 0, json.dumps({"ok": False, "status": "failed", "result_kind": "validation_failed"})
        assert failure is None and remediated is not None
        assert remediated["result_kind"] == ("validated_completion" if mode == "completion" else "validated_progress")
        assert remediated["delivery_batch_scale"] == "implementation"
        if mode != "missing_evidence":
            assert remediate(native_request, remediated, "retry again", nullcontext) is None
        return (
            0,
            json.dumps(
                {
                    "ok": True,
                    "status": "committed",
                    "result_kind": remediated["result_kind"],
                    "effects": {"host_invoked": True, "state_written": True, "quota_spent": True},
                }
            ),
        )

    # These lazy imports bind the command functions by value. Load them before
    # patching so later managed sessions cannot inherit this test's Goal source.
    from importlib import import_module

    import_module("loopx.capabilities.native_chat.managed_goal_continuation")
    import_module("loopx.capabilities.native_chat.steward_reports")
    monkeypatch.setattr("loopx.cli_commands.turn.handle_turn_command", fake_handle_turn_command)
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_commands.native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path / "runtime"),
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_commands.native_command",
        lambda *_a, **_kw: {"ok": True, "todo": {"todo_id": "todo_rem_1", "status": "open"}},
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.report_service",
        lambda _ctrl, _actor: (
            type(
                "_Reports",
                (),
                {
                    "prepare": lambda self, *_a, **_kw: "",
                    "freeze": lambda self, *_a, **_kw: None,
                    "current_window": lambda self, *_a, **_kw: (None, None),
                    "publish": lambda self, *_a, **_kw: False,
                },
            )(),
            "s1",
        ),
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_turn_context.finalize_steward_execution_response",
        lambda *_a, **_kw: {"ok": True},
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_handoff.previous_context",
        lambda _store, _sess, _adapter, prompt, **_kw: prompt,
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_handoff.delivered_context",
        lambda _adapter, **_kw: None,
    )
    monkeypatch.setattr(
        "loopx.control_plane.turn_driver.host_candidate.extract_turn_authority",
        lambda _req, **_kw: {
            "effective_action": "execute_todo",
            "execution_profile": {"kind": "coding"},
            "_work_identity": {"goal_id": "g1", "agent_id": "worker-1", "todo_id": "todo_rem_1"},
            "execution_preparation": {
                "todo_id": "todo_rem_1", "agent_id": "worker-1", "state": "ready", "delivery_allowed": True,
            },
            "should_run": True,
            "goal_boundary": {"write_scope": ["**"]},
            "normal_delivery_allowed": True,
            "replan_action_packet": None,
        },
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_turn_execution.build_steward_turn_prompt",
        lambda *_a, **_kw: "execute task",
    )

    def prepare_validation(self, request, *_a, **_kw):
        core = self._core_task_validation(request)
        core.validation_basis = {
            "todo_id": "todo_rem_1",
            "plan": {"state": "unbound", "reason": "no_declaration", "todo_id": "todo_rem_1",
                     "source": None, "canonical_done": False, "effects": []},
            **({"task_basis_sha256": "a" * 64} if mode == "completion" else {}),
        }
        monkeypatch.setattr(core, "read_source", lambda *_a, **_kw: core.validation_basis)
        return core

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_managed_mode.ManagedSessionTurn.prepare_validation",
        prepare_validation,
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_managed_mode.ManagedSessionTurn.admit",
        lambda *_a, **_kw: {},
    )

    def read_inbox(*, receiver: Any, **_kw: Any) -> str:
        if mode == "private_offer":
            receiver.items["private-offer"] = {}
        return ""

    monkeypatch.setattr("loopx.capabilities.native_chat.managed_inbox_read.managed_inbox_read", read_inbox)
    ste.execute_steward_turn(
        _FakeHost(),  # type: ignore[arg-type]
        session_id="s1",
        turn_id="t1",
        adapter=_FakeCodexAdapter(),
        event_sink=None,
        context={},
        normalize_advancement=lambda x: dict(x),
        normalize_report=lambda x: dict(x),
        is_replan_deferral=lambda _res: False,
    )
    assert len(captured_runners) == 1
    if mode in ("oar_backend", "private_offer", "initial_wrong_turn", "initial_forbidden_completion", "intentional_missing_evidence_wait"):
        assert launch_events == ["guard:0"]
        assert len(adapter_calls) == 1
        return
    assert adapter_calls[0]["policy"]["type"] == "workspaceWrite"
    for call in adapter_calls[1:]:
        assert call["policy"] == {"type": "readOnly", "networkAccess": False}
        assert "Do NOT call any tools" in call["message"]
        assert "private-marker" not in call["message"]
    if mode == "missing_evidence":
        assert "work_evidence" in adapter_calls[1]["message"]
        assert "work_evidence" in adapter_calls[2]["message"]
        assert launch_events == ["guard:0", "guard:1", "guard:2"]
        return
    assert "delivery_batch_scale" in adapter_calls[1]["message"]
    assert "not a JSON object" in adapter_calls[2]["message"]
    if mode in ("wrong_turn", "forbidden_completion"):
        assert launch_events == ["guard:0", "guard:1", "guard:2"]
        return
    assert "not 'status'" in adapter_calls[3]["message"]
    assert launch_events == ["guard:0", "guard:1", "guard:2", "guard:3"]

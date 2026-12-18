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


def test_remediation_rejects_raw_mismatched_turn_key_and_plain_text_while_allowing_omitted_key(
    tmp_path: Path,
) -> None:
    from loopx.capabilities.native_chat.steward_turn_execution import (
        _finalize_candidate_and_build_result,
        _remediation_raw_reply_matches_turn,
    )

    class _StubHost:
        store = None

    def _make_adapter(reply_text: str) -> tuple[Any, list[str]]:
        posted: list[str] = []

        class _StubAdapter:
            def start_native_task_turn(
                self,
                prompt: str,
                _thread_id: str | None = None,
                _sandbox: dict[str, Any] | None = None,
                *,
                disable_tools: bool = False,
            ) -> dict[str, Any]:
                assert disable_tools is True
                posted.append(prompt)
                return {"message": reply_text}

        return _StubAdapter(), posted

    plan = _sample_plan()
    turn_key = plan["transaction"]["turn_key"]
    mismatched_json = json.dumps({**_valid_result(turn_key), "turn_key": "sha256:" + "b" * 64})
    partial_fields_only = json.dumps({"delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress"})
    missing_result_kind = json.dumps({k: v for k, v in _valid_result(turn_key).items() if k != "result_kind"})
    unsupported_result_kind = json.dumps({**_valid_result(turn_key), "result_kind": "progress"})
    missing_work_evidence = json.dumps({k: v for k, v in _valid_result(turn_key).items() if k != "work_evidence"})
    missing_validation_evidence = json.dumps({k: v for k, v in _valid_result(turn_key).items() if k != "validation_evidence"})
    omitted_key_payload = {k: v for k, v in _valid_result(turn_key).items() if k != "turn_key"}
    explicit_wait_payload = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": "wait",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "waiting_for_external",
        "summary": "Waiting on external review.",
        "next_action": "Recheck once review arrives.",
        "vision_unchanged_reason": "Goal remains active pending review.",
    }

    for bad_reply in (
        mismatched_json,
        "not JSON at all",
        partial_fields_only,
        "{}",
        missing_result_kind,
        unsupported_result_kind,
        missing_work_evidence,
        missing_validation_evidence,
    ):
        adapter, posted = _make_adapter(bad_reply)
        remediation_calls: list[str] = []

        def _remediate(native_req: dict[str, Any], _rejected: dict[str, Any], guidance: str) -> dict[str, Any] | None:
            remediation_calls.append(guidance)
            resp = adapter.start_native_task_turn(
                guidance,
                None,
                {"type": "readOnly", "networkAccess": False},
                disable_tools=True,
            )
            raw_kind = _remediation_raw_reply_matches_turn(str(resp.get("message") or ""), expected_turn_key=str(native_req["turn_key"]))
            if raw_kind is None:
                return None
            built = _finalize_candidate_and_build_result(
                _StubHost(),  # type: ignore[arg-type]
                native_request=native_req,
                response=resp,
                actor={"goal_id": "goal-alpha", "agent_id": "agent-alpha"},
                request={},
                context={},
                adapter=adapter,
                reports=None,
                governance_work=False,
                report_work=False,
                managed_turn_active=True,
                steward_advancement=False,
                steward_actions_state={},
                current_fn=lambda _val: None,
                normalize_advancement=lambda val: dict(val),
                normalize_report=lambda val: dict(val),
            )
            if built.get("result_kind") != raw_kind:
                return None
            return built

        runner = LocalChatHostRunner(
            run=lambda req: _invalid_enum_result(req["turn_key"]),
            remediate_contract=_remediate,
        )
        validated, _phases, failure = _run_stage(tmp_path, runner)
        assert validated is None
        assert failure is not None
        assert failure["result_kind"] == "validation_failed"
        assert failure["validation_stage"] == "host_result_contract"
        assert len(remediation_calls) == 1
        assert len(posted) == 1

    # Omitting turn_key in raw repair JSON remains supported and populates the request turn_key.
    adapter_ok, posted_ok = _make_adapter(json.dumps(omitted_key_payload))

    def _remediate_ok(native_req: dict[str, Any], _rejected: dict[str, Any], guidance: str) -> dict[str, Any] | None:
        resp = adapter_ok.start_native_task_turn(
            guidance,
            None,
            {"type": "readOnly", "networkAccess": False},
            disable_tools=True,
        )
        if not _remediation_raw_reply_matches_turn(str(resp.get("message") or ""), expected_turn_key=str(native_req["turn_key"])):
            return None
        return _finalize_candidate_and_build_result(
            _StubHost(),  # type: ignore[arg-type]
            native_request=native_req,
            response=resp,
            actor={"goal_id": "goal-alpha", "agent_id": "agent-alpha"},
            request={},
            context={},
            adapter=adapter_ok,
            reports=None,
            governance_work=False,
            report_work=False,
            managed_turn_active=True,
            steward_advancement=False,
            steward_actions_state={},
            current_fn=lambda _val: None,
            normalize_advancement=lambda val: dict(val),
            normalize_report=lambda val: dict(val),
        )

    validated_ok, _phases_ok, failure_ok = _run_stage(
        tmp_path,
        LocalChatHostRunner(
            run=lambda req: _invalid_enum_result(req["turn_key"]),
            remediate_contract=_remediate_ok,
        ),
    )
    assert failure_ok is None and validated_ok is not None
    assert validated_ok["turn_key"] == turn_key
    assert len(posted_ok) == 1

    # Explicit valid wait remains accepted while unauthorized validated_completion is rejected.
    assert _remediation_raw_reply_matches_turn(
        json.dumps({**_valid_result(turn_key), "result_kind": "validated_completion"}),
        expected_turn_key=turn_key,
        allow_completion=False,
    ) is None
    assert _remediation_raw_reply_matches_turn(
        json.dumps({**_valid_result(turn_key), "result_kind": "validated_completion"}),
        expected_turn_key=turn_key,
        allow_completion=True,
    ) == "validated_completion"
    adapter_wait, posted_wait = _make_adapter(json.dumps(explicit_wait_payload))

    def _remediate_wait(native_req: dict[str, Any], _rejected: dict[str, Any], guidance: str) -> dict[str, Any] | None:
        resp = adapter_wait.start_native_task_turn(
            guidance,
            None,
            {"type": "readOnly", "networkAccess": False},
            disable_tools=True,
        )
        if not _remediation_raw_reply_matches_turn(str(resp.get("message") or ""), expected_turn_key=str(native_req["turn_key"])):
            return None
        return _finalize_candidate_and_build_result(
            _StubHost(),  # type: ignore[arg-type]
            native_request=native_req,
            response=resp,
            actor={"goal_id": "goal-alpha", "agent_id": "agent-alpha"},
            request={},
            context={},
            adapter=adapter_wait,
            reports=None,
            governance_work=False,
            report_work=False,
            managed_turn_active=True,
            steward_advancement=False,
            steward_actions_state={},
            current_fn=lambda _val: None,
            normalize_advancement=lambda val: dict(val),
            normalize_report=lambda val: dict(val),
        )

    validated_wait, _phases_wait, failure_wait = _run_stage(
        tmp_path,
        LocalChatHostRunner(
            run=lambda req: _invalid_enum_result(req["turn_key"]),
            remediate_contract=_remediate_wait,
        ),
    )
    assert failure_wait is None and validated_wait is not None
    assert validated_wait["result_kind"] == "wait"
    assert validated_wait["classification"] == "waiting_for_external"
    assert len(posted_wait) == 1

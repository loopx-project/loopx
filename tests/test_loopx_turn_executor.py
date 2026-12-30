from __future__ import annotations

import json
import sys
import threading
from collections.abc import Mapping
from pathlib import Path

import pytest

from loopx.cli_commands import turn_cadence
from loopx.cli_commands.turn_cadence import ManagedCadenceStart, managed_cadence_start
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from loopx.control_plane.goals.source_session_recreation import (
    RecreateGoalRequest,
    recreate_goal_instance,
)
from loopx.control_plane.goals.source_session_registry_state import (
    alias_digest,
    guard_path,
)
from loopx.control_plane.projects.registry_codec import (
    load_project_registry,
    source_session_registry_transaction,
)
from loopx.control_plane.turn_driver import executor as turn_executor
from loopx.control_plane.turn_driver import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    TurnRecoveryBlockedError,
    build_loopx_turn_plan,
    load_loopx_turn_plan_from_journal,
    run_loopx_turn_once,
    validate_loopx_turn_host_result,
)
from loopx.control_plane.turn_driver.journal_store import (
    find_loopx_turn_key_by_settlement_identity,
)
from loopx.control_plane.turn_driver.subagent_execution_topology import (
    OPAQUE_REF_PATTERN,
    child_execution_receipts_json_schema,
)
from loopx.control_plane.turn_driver.executor import (
    BuiltInHostError,
    LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
    _task_validation_stage,
    turn_journal_path,
)
from loopx.control_plane.turn_driver.host_binding import managed_executor_binding
from loopx.control_plane.turn_driver.settlement import execute_turn_driver_settlement
from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES
from loopx.file_lock import exclusive_cross_runtime_file_lock
from loopx.hosts.errors import CodexChatAgentError


INSTANCE_A = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTANCE_B = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def _write_source_registry(path: Path, instance_id: str) -> None:
    payload = {
        "schema_version": "0.2",
        "registry_role": "project-local",
        "profile_id": "source_session_v1",
        "common_runtime_root": str(path.parent),
        "projects": [],
        "goals": [
            {
                "id": "fixture-goal",
                "goal_instance_id": instance_id,
                "status": "active",
                "execution_authority": False,
            }
        ],
        "session_bindings": [],
        "session_receipts": [],
        "lifetime_receipts": [],
        "retired_goal_instances": [],
    }
    create = None if path.exists() else lambda: payload
    with source_session_registry_transaction(
        path,
        operation="turn_host_goal_instance_test",
        create=create,
    ) as transaction:
        current = transaction.payload_copy()
        current["goals"] = payload["goals"]
        transaction.commit(current)


def _replace_source_goal(path: Path, instance_id: str) -> None:
    with exclusive_cross_runtime_file_lock(
        guard_path(path, "fixture-goal"),
        operation="turn_host_goal_instance_test_recreate",
    ):
        _write_source_registry(path, instance_id)


def _plan() -> dict[str, object]:
    return build_loopx_turn_plan(
        {
            "ok": True,
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "should_run": True,
            "effective_action": "normal_run",
            "action": {
                "must_attempt": True,
                "delivery_allowed": True,
                "quiet_noop_allowed": False,
                "selected_todo": {
                    "todo_id": "todo_fixture0001",
                    "text": "Advance one public fixture",
                },
            },
            "user": {
                "action_required": False,
                "open_count": 0,
                "notify": "DONT_NOTIFY",
            },
            "writeback": {"spend_after_validation": True},
            "scheduler": {"action": "run_now"},
            "action_signature": {
                "matches": True,
                "source_hash": "sha256:fixture",
                "envelope_hash": "sha256:fixture",
            },
            "compaction": {"within_budget": True},
        },
        host="generic-cli",
        execution_mode="isolated-headless",
    )


def _source_plan() -> dict[str, object]:
    plan = _plan()
    envelope = plan["turn_envelope"]
    assert isinstance(envelope, dict)
    return build_loopx_turn_plan(
        envelope,
        host="generic-cli",
        execution_mode="isolated-headless",
        goal_ref={
            "goal_id": "fixture-goal",
            "goal_instance_id": INSTANCE_A,
        },
    )


def _codex_plan() -> dict[str, object]:
    plan = _plan()
    envelope = plan["turn_envelope"]
    assert isinstance(envelope, dict)
    return build_loopx_turn_plan(
        envelope,
        host="codex-cli",
        execution_mode="isolated-headless",
    )


def _managed_plan(*, runtime_available: bool) -> dict[str, object]:
    """One dsh plan carrying the executor readback the command layer attaches."""

    plan = _plan()
    envelope = plan["turn_envelope"]
    assert isinstance(envelope, dict)
    managed = build_loopx_turn_plan(
        envelope,
        host="dsh",
        execution_mode="isolated-headless",
    )
    managed["managed_executor"] = managed_executor_binding(
        "dsh",
        environ={"DEEPSEEK_API_KEY": "fixture-operator-credential"},
        module_probe=lambda _module: runtime_available,
    )
    return managed


def test_turn_journal_resolves_only_from_exact_settlement_identity(
    tmp_path: Path,
) -> None:
    plan = _plan()
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    turn_key = str(transaction["turn_key"])
    settlement = transaction["settlement_plan"]
    assert isinstance(settlement, dict)
    identity = settlement["identity"]
    assert isinstance(identity, dict)
    runtime_root = tmp_path / "runtime"
    path = turn_journal_path(runtime_root, goal_id="fixture-goal", turn_key=turn_key)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
                "goal_id": "fixture-goal",
                "turn_key": turn_key,
                "status": "in_progress",
                "completed_phases": [],
                "plan": plan,
            }
        ),
        encoding="utf-8",
    )

    assert (
        find_loopx_turn_key_by_settlement_identity(
            runtime_root,
            goal_id="fixture-goal",
            agent_id="codex-fixture",
            todo_id="todo_fixture0001",
            turn_instance_id=str(identity["turn_instance_id"]),
        )
        == turn_key
    )
    assert (
        find_loopx_turn_key_by_settlement_identity(
            runtime_root,
            goal_id="fixture-goal",
            agent_id="other-agent",
            todo_id="todo_fixture0001",
            turn_instance_id=str(identity["turn_instance_id"]),
        )
        is None
    )


def _adaptive_observation_plan(
    *,
    required_write_scopes: list[str] | None = None,
) -> dict[str, object]:
    plan = _plan()
    envelope = plan["turn_envelope"]
    assert isinstance(envelope, dict)
    envelope["task_orchestration_contract"] = {
        "schema_version": "task_orchestration_contract_v2",
        "mode": "adaptive",
        "coordinator_agent_id": "codex-fixture",
        "primary_todo_id": "todo_fixture0001",
        "child_brief_defaults": {
            "schema_version": "subagent_control_plane_handoff_v0",
            "parent_goal_id": "fixture-goal",
            "authority_artifact": "quota_should_run.goal_boundary",
            "latest_state_ref": "quota_should_run.action_signature.source_hash",
            "context_policy": {
                "selection_owner": "task_coordinator",
                "default": "fresh",
                "allowed": ["fresh"],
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
                    "required_write_scopes": required_write_scopes or [],
                    "workspace_isolation": (
                        "independent_git_worktree"
                        if required_write_scopes
                        else "not_required"
                    ),
                },
            }
        ],
        "writeback_owner": "task_coordinator",
    }
    return build_loopx_turn_plan(
        envelope,
        host="codex-cli",
        execution_mode="isolated-headless",
    )


def _adaptive_plan() -> dict[str, object]:
    plan = _plan()
    envelope = plan["turn_envelope"]
    assert isinstance(envelope, dict)
    envelope["action"]["selected_todo"] = {"todo_id": "todo-stale"}
    envelope["task_orchestration_contract"] = {
        "schema_version": "task_orchestration_contract_v2",
        "mode": "adaptive",
        "primary_todo_id": "todo_fixture0001",
    }
    return build_loopx_turn_plan(
        envelope,
        host="generic-cli",
        execution_mode="isolated-headless",
    )


def _host_result(
    plan: dict[str, object], *, kind: str = "validated_progress"
) -> dict[str, object]:
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    result: dict[str, object] = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": transaction["turn_key"],
        "result_kind": kind,
        "completed_phases": ["host_execute", "typed_result"],
    }
    if kind in {"validated_progress", "validated_completion"}:
        result.update(
            classification=(
                "fixture_progress"
                if kind == "validated_progress"
                else "fixture_completion"
            ),
            recommended_action=(
                "Continue the public fixture."
                if kind == "validated_progress"
                else "Refresh the active goal after this Todo completion."
            ),
            next_action=(
                "Run the next public fixture check."
                if kind == "validated_progress"
                else "Select the next Todo from a fresh decision."
            ),
            delivery_batch_scale="implementation",
            delivery_outcome="outcome_progress",
            vision_unchanged_reason="The fixture objective is unchanged after validated progress.",
            summary=(
                "One public fixture advanced."
                if kind == "validated_progress"
                else "One public fixture completed."
            ),
        )
    return result


def _child_execution_receipt(
    plan: dict[str, object],
    *,
    effect_classes: list[str] | None = None,
    evidence_refs: list[str] | None = None,
) -> dict[str, object]:
    topology = plan["subagent_execution_topology"]
    assert isinstance(topology, dict)
    lanes = topology["lanes"]
    assert isinstance(lanes, list)
    lane = lanes[0]
    assert isinstance(lane, dict)
    return {
        "schema_version": "subagent_host_execution_receipt_v0",
        "bundle_id": topology["bundle_id"],
        "lane_id": lane["lane_id"],
        "goal_id": topology["goal_id"],
        "todo_id": lane["todo_id"],
        "execution_kind": lane["execution_kind"],
        "runtime_id": "codex-cli",
        "worker_ref": "worker:fixture-child",
        "source_state_ref": topology["source_state_ref"],
        "task_packet_digest": lane["task_packet_digest"],
        "context_mode": lane["task_packet"]["context"]["mode"],
        "workspace_ref": None,
        "status": "completed",
        "effect_classes": (
            ["local_read"] if effect_classes is None else effect_classes
        ),
        "evidence_refs": (
            ["artifact:fixture-review"] if evidence_refs is None else evidence_refs
        ),
        "raw_transcript_copied": False,
    }


def test_task_validation_stage_reads_result_kind_through_effect_turn(
    tmp_path: Path,
) -> None:
    plan = _plan()
    result = _host_result(plan, kind="wait")
    journal = {
        "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
        "goal_id": "fixture-goal",
        "turn_key": plan["transaction"]["turn_key"],
        "status": "in_progress",
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "plan": plan,
    }
    journal_path = tmp_path / "journal.json"
    turn_executor._write_journal(
        journal_path,
        {**journal, "completed_phases": []},
    )
    turn_executor._write_journal(journal_path, journal)

    completed, payload = _task_validation_stage(
        plan,
        result,
        task_validator=None,
        completed_phases=list(TRANSACTION_PHASES[:2]),
        journal=journal,
        persist_journal=lambda snapshot: turn_executor._write_journal(
            journal_path,
            snapshot,
        ),
        effects={},
        defer_progress_settlement=None,
    )

    assert completed == list(TRANSACTION_PHASES[:3])
    assert journal["status"] == "stopped"
    assert payload is not None
    assert payload["status"] == "stopped"


def test_typed_settlement_fails_closed_when_journal_receipt_payload_is_missing() -> (
    None
):
    transaction = _plan()["transaction"]
    assert isinstance(transaction, dict)
    calls = {"writeback": 0, "spend": 0, "checkpoint": 0}

    result = execute_turn_driver_settlement(
        transaction,
        transaction_phases=TRANSACTION_PHASES,
        completed_phases=TRANSACTION_PHASES[:4],
        writeback_payload=None,
        quota_spend_payload=None,
        writeback=lambda: (
            calls.__setitem__("writeback", calls["writeback"] + 1)
            or {"ok": True, "appended": True}
        ),
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        checkpoint=lambda _kind, _payload, _phases: calls.__setitem__(
            "checkpoint", calls["checkpoint"] + 1
        ),
    )

    assert result.failure is not None
    assert result.failure.kind.value == "receipt_missing"
    assert result.failure.step_kind.value == "durable_writeback"
    assert [receipt.step_kind.value for receipt in result.receipts] == ["validation"]
    assert calls == {"writeback": 0, "spend": 0, "checkpoint": 0}


def test_typed_settlement_fails_closed_when_plan_has_no_settlement_plan() -> None:
    transaction = _plan()["transaction"]
    assert isinstance(transaction, dict)
    legacy = {
        key: value for key, value in transaction.items() if key != "settlement_plan"
    }
    calls = {"writeback": 0, "spend": 0, "checkpoint": 0}

    result = execute_turn_driver_settlement(
        legacy,
        transaction_phases=TRANSACTION_PHASES,
        completed_phases=TRANSACTION_PHASES[:3],
        writeback_payload=None,
        quota_spend_payload=None,
        writeback=lambda: (
            calls.__setitem__("writeback", calls["writeback"] + 1)
            or {"ok": True, "appended": True}
        ),
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        checkpoint=lambda _kind, _payload, _phases: calls.__setitem__(
            "checkpoint", calls["checkpoint"] + 1
        ),
    )

    assert result.failure is not None
    assert result.failure.kind.value == "receipt_missing"
    assert result.failure.step_kind.value == "validation"
    assert "typed settlement plan" in result.failure.reason
    assert result.receipts == ()
    assert calls == {"writeback": 0, "spend": 0, "checkpoint": 0}


def _host_argv(result_path: Path, count_path: Path) -> list[str]:
    script = """
import json
import pathlib
import sys
request = json.load(sys.stdin)
result = json.loads(pathlib.Path(sys.argv[1]).read_text())
result["turn_key"] = request["turn_key"]
count = pathlib.Path(sys.argv[2])
count.write_text(str(int(count.read_text()) + 1 if count.exists() else 1))
json.dump(result, sys.stdout)
"""
    return [sys.executable, "-c", script, str(result_path), str(count_path)]


def _callbacks(calls: dict[str, int]):
    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True, "classification": "fixture_progress"}

    def spend() -> dict[str, object]:
        calls["spend"] += 1
        return {"ok": True, "appended": True, "slots": 1}

    def scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {"completed": True, "acknowledged": False, "disposition": "not_required"}

    return writeback, spend, scheduler


def _journal(runtime_root: Path) -> dict[str, object]:
    journal_paths = [
        path
        for path in (runtime_root / "goals" / "fixture-goal" / "turns").glob("*.json")
        if not path.name.endswith(".lock.holder.json")
    ]
    assert len(journal_paths) == 1
    return json.loads(journal_paths[0].read_text(encoding="utf-8"))


def _passing_validator(
    _plan: dict[str, object],
    _result: dict[str, object],
) -> dict[str, object]:
    return {
        "status": "passed",
        "validator_kind": "fixture",
        "summary": "independent fixture postconditions passed",
    }


def _admit_fixture_plan(registry, plan):
    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="fixture-goal",
        planned_goal_ref=plan["goal_ref"],
    )


def test_late_host_result_cannot_enter_a_recreated_goal(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)
    runtime_root = tmp_path / "runtime"

    def stale_host_result(_request: Mapping[str, object]) -> dict[str, object]:
        _replace_source_goal(registry, INSTANCE_B)
        return _host_result(plan)

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        run_loopx_turn_once(
            plan,
            host_runner=stale_host_result,
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=spend,
            scheduler=scheduler,
            goal_admission=admission,
        )

    assert exc_info.value.code == "stale_goal_instance"
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}
    journal = _journal(runtime_root)
    assert "host_result" not in journal
    assert journal["completed_phases"] == []


def test_stale_source_plan_is_rejected_before_host_start(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    _replace_source_goal(registry, INSTANCE_B)
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)
    runtime_root = tmp_path / "runtime"

    def forbidden_host(_request: Mapping[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        run_loopx_turn_once(
            plan,
            host_runner=forbidden_host,
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=spend,
            scheduler=scheduler,
            goal_admission=admission,
        )

    assert exc_info.value.code == "stale_goal_instance"
    assert calls == {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    assert (
        turn_journal_path(
            runtime_root,
            goal_id="fixture-goal",
            turn_key=str(transaction["turn_key"]),
        ).exists()
        is False
    )


def test_cached_host_result_cannot_resume_after_goal_recreation(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    runtime_root = tmp_path / "runtime"
    path = turn_journal_path(
        runtime_root,
        goal_id="fixture-goal",
        turn_key=str(transaction["turn_key"]),
    )
    journal = {
        "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
        "turn_key": transaction["turn_key"],
        "goal_id": "fixture-goal",
        "status": "in_progress",
        "host": {"kind": "generic-cli"},
        "completed_phases": [],
        "plan": plan,
    }
    admission = _admit_fixture_plan(registry, plan)

    def write_source_journal() -> None:
        with admission.source_journal_admission(
            runtime_root=runtime_root,
        ) as source_admission:
            assert source_admission is not None
            turn_executor._write_journal(
                path,
                journal,
                source_admission=source_admission,
            )

    write_source_journal()
    journal.update(
        completed_phases=list(TRANSACTION_PHASES[:2]),
        host_result=_host_result(plan),
        result_kind="validated_progress",
    )
    write_source_journal()
    _replace_source_goal(registry, INSTANCE_B)
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        run_loopx_turn_once(
            plan,
            host_runner=lambda _request: pytest.fail(
                "cached host result must not relaunch the Host"
            ),
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=spend,
            scheduler=scheduler,
            goal_admission=admission,
        )

    assert exc_info.value.code == "stale_goal_instance"
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}


@pytest.mark.parametrize("field", ["raw_trajectory"])
def test_host_result_requires_bounded_public_material_fields(field: str) -> None:
    plan = _plan()
    result = _host_result(plan)
    result[field] = "not allowed"

    validation = validate_loopx_turn_host_result(plan, result)

    assert validation["ok"] is False
    assert "unsupported host result fields" in " ".join(validation["errors"])


@pytest.mark.parametrize(
    ("kind", "outcome"),
    [
        ("validated_progress", "surface_only"),
        ("validated_completion", "outcome_gap"),
    ],
)
def test_new_material_host_result_requires_qualifying_settlement(kind: str, outcome: str) -> None:
    plan = _plan()
    result = {**_host_result(plan), "result_kind": kind, "delivery_outcome": outcome}

    validation = validate_loopx_turn_host_result(
        plan, result, completion_lifecycle_configured=True,
    )

    assert validation["ok"] is False
    assert outcome in " ".join(validation["errors"])
    assert validation["result"]["delivery_outcome"] == outcome



def _blocked_result(plan, **overrides):
    observation = {
        "schema_version": "typed_progress_observation_v0", "result_class": "blocked",
        "work_item_id": "todo_fixture0001", "blocker_id": "dependency",
        "evidence_ids": ["fixture:unavailable"], **overrides,
    }
    return {**_host_result(plan), "delivery_outcome": "outcome_gap",
            "progress_observation_json": json.dumps(observation)}


@pytest.mark.parametrize("changes", [
    {"work_item_id": "other"}, {"result_class": "advanced"}, {"blocker_id": ""},
    {"evidence_ids": []}, {"evidence_ids": [""]}, {"work_item_id": ""},
])
def test_blocker_requires_original_binding_and_evidence(changes) -> None:
    plan = _plan()
    assert not validate_loopx_turn_host_result(plan, _blocked_result(plan, **changes))["ok"]
    completion = {**_blocked_result(plan), "result_kind": "validated_completion"}
    assert not validate_loopx_turn_host_result(plan, completion, completion_lifecycle_configured=True)["ok"]


@pytest.mark.parametrize("fault", [None, "missing", "foreign", "different", "owed", "paid"])
def test_blocked_writeback_requires_quota_closeout_before_scheduler(tmp_path: Path, fault) -> None:
    plan = _plan()
    result = _blocked_result(plan)
    candidate = validate_loopx_turn_host_result(plan, result)
    assert candidate["ok"], candidate["errors"]
    calls = []
    transaction = plan["transaction"]
    identity = transaction["settlement_plan"]["identity"]
    closeout = {
        "effect_id": identity["effect_id"], "replay_phase": "settled",
        "observation_fingerprint": candidate["result"]["progress_observation"]["fingerprint"],
        "progress": {"schema_version": "quota_settlement_progress_v0", "state": "settled",
                     "next_step": None, "closeout_kind": "typed_blocked_writeback_no_spend"},
    }
    if fault == "foreign":
        closeout["effect_id"] = "unrelated"
    if fault == "different":
        closeout["observation_fingerprint"] = "other"
    if fault == "owed":
        closeout["progress"]["next_step"] = "quota_spend"
    if fault == "paid":
        closeout["progress"].pop("closeout_kind")

    def writeback(_result):
        calls.append("writeback")
        return {"ok": True, "appended": True,
                **({"quota_closeout": closeout} if fault != "missing" else {})}

    def scheduler(receipt):
        calls.append("scheduler")
        assert receipt == closeout
        return {"completed": calls.count("scheduler") > 1, "acknowledged": False}

    def host_runner(_request):
        calls.append("host")
        return result

    kwargs = dict(
        host_runner=host_runner, project=tmp_path, runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal", timeout_seconds=5, execute=True, task_validator=_passing_validator,
        writeback=writeback, spend=lambda: pytest.fail("blocked work cannot debit quota"), scheduler=scheduler,
    )
    first = run_loopx_turn_once(plan, **kwargs)
    if fault:
        assert first["status"] == "failed" and first["result_kind"] == "writeback_failed"
        assert calls == ["host", "writeback"]
        assert "durable_writeback" in _journal(tmp_path / "runtime")["effect_attempts"]
        return
    assert first["status"] == "scheduler_action_required"
    assert first["receipt"]["next_phase"] == "scheduler_apply"
    assert first["effects"]["state_written"] and not first["effects"]["quota_spent"]
    settled = run_loopx_turn_once(plan, **kwargs)
    replay = run_loopx_turn_once(plan, **kwargs)
    for execution in (settled, replay):
        assert execution["status"] == execution["receipt"]["status"] == "committed"
        assert execution["receipt"]["closeout_kind"] == "typed_blocked_writeback_no_spend"
        assert not execution["receipt"]["commit_eligibility"]["quota_spend"]
        assert "quota_spend" not in execution["receipt"]["completed_phases"]
        assert execution["quota_slot_spend_count"] == 0
    assert calls == ["host", "writeback", "scheduler", "scheduler"]
    assert replay["replayed"] is True
    journal = _journal(tmp_path / "runtime")
    assert "quota_spend" not in journal
    inspected = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime", goal_id="fixture-goal", agent_id="codex-fixture",
        turn_key=transaction["turn_key"],
    )
    assert inspected["journal_consistent"]
    assert inspected["recorded_effects"]["quota_spent"] is False


def _continued_vision(*, outcome: str = "continue") -> dict[str, object]:
    return {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {
            "acceptance_summary": "Independently validate the fixture result and recovery.",
        },
        "path_delta": {
            "schema_version": "goal_path_delta_v0",
            "outcome": outcome,
            "prior_assumption": "The fixture result had not been independently checked.",
            "observed_reality": "The fixture produced new checkable result evidence.",
            "retained": ["Keep the original fixture acceptance and execution route."],
            "evidence_refs": ["fixture:result-checkpoint"],
        },
    }


@pytest.mark.parametrize(
    ("kind", "outcome", "from_journal"),
    [
        ("validated_progress", "continue", False),
        ("validated_completion", "no_change", True),
    ],
)
def test_unchanged_route_can_record_fresh_result_checkpoint(
    kind: str, outcome: str, from_journal: bool,
) -> None:
    plan = _plan()
    result = _host_result(plan, kind=kind)
    result.pop("vision_unchanged_reason")
    result["path_delta_mode"] = "unchanged"
    packet = _continued_vision(outcome=outcome)
    result["agent_vision" if from_journal else "agent_vision_json"] = (
        packet if from_journal else json.dumps(packet)
    )

    validation = validate_loopx_turn_host_result(
        plan, result, from_journal=from_journal, completion_lifecycle_configured=True,
    )

    assert validation["ok"] is True, validation["errors"]
    assert validation["result"]["result_kind"] == kind
    assert validation["result"]["agent_vision"]["path_delta"] == packet["path_delta"]


@pytest.mark.parametrize(
    ("outcome", "from_journal"),
    [
        ("replan", False),
        ("stop", True),
    ],
)
def test_unchanged_checkpoint_cannot_hide_route_or_stop_decisions(
    outcome: str, from_journal: bool,
) -> None:
    plan = _plan()
    result = _host_result(plan)
    result.pop("vision_unchanged_reason")
    packet = _continued_vision(outcome=outcome)
    result.update(path_delta_mode="unchanged")
    result["agent_vision" if from_journal else "agent_vision_json"] = (
        packet if from_journal else json.dumps(packet)
    )

    validation = validate_loopx_turn_host_result(plan, result, from_journal=from_journal)

    assert validation["ok"] is False
    assert "outcome must be continue or no_change" in " ".join(validation["errors"])


@pytest.mark.parametrize("defect, expected_error", [
    ("unchanged_reason", "fresh agent_vision cannot also declare"),
    ("completion_replan", "requires result_kind replan_required"),
])
def test_fresh_checkpoint_preserves_explicit_and_legacy_boundaries(
    defect: str, expected_error: str,
) -> None:
    plan = _plan()
    result = _host_result(plan, kind="validated_completion")
    packet = _continued_vision()
    result["path_delta_mode"] = "unchanged"
    if defect != "unchanged_reason":
        result.pop("vision_unchanged_reason")
    if defect == "missing_path_delta":
        packet.pop("path_delta")
    elif defect == "implicit_mode":
        result.pop("path_delta_mode")
    elif defect == "completion_replan":
        result["path_delta_mode"] = "material_replan"
        packet = _continued_vision(outcome="replan")
    result["agent_vision_json"] = json.dumps(packet)

    validation = validate_loopx_turn_host_result(
        plan, result, completion_lifecycle_configured=True,
    )

    assert validation["ok"] is False
    assert expected_error in " ".join(validation["errors"])


@pytest.mark.parametrize("packet, expected_error", [
    (None, "cached agent_vision must be a JSON object"),
    ({"vision_patch": {"acceptance_summary": "x" * 421}}, "acceptance_summary"),
])
def test_cached_host_result_revalidates_decoded_vision(
    packet: object, expected_error: str,
) -> None:
    plan = _plan()
    result = _host_result(plan)
    result.update(result_kind="replan_required", path_delta_mode="material_replan",
                  agent_vision=packet)
    result.pop("vision_unchanged_reason", None)

    validation = validate_loopx_turn_host_result(plan, result, from_journal=True)

    assert validation["ok"] is False
    assert expected_error in " ".join(validation["errors"])


def test_child_receipt_schema_excludes_registered_peer_authority() -> None:
    schema = child_execution_receipts_json_schema()
    item_schema = schema["items"]
    properties = item_schema["properties"]

    assert properties["execution_kind"]["enum"] == ["ephemeral_child"]
    assert {"agent_id", "session_ref", "task_lease_ref"}.isdisjoint(properties)
    assert {"agent_id", "session_ref", "task_lease_ref"}.isdisjoint(
        item_schema["required"]
    )
    assert properties["worker_ref"]["pattern"] == OPAQUE_REF_PATTERN
    assert properties["evidence_refs"]["items"]["pattern"] == OPAQUE_REF_PATTERN
    assert properties["evidence_refs"]["minItems"] == 1


def test_host_result_reconciles_aligned_child_receipt() -> None:
    plan = _adaptive_observation_plan()
    result = _host_result(plan)
    result["child_execution_receipts"] = [_child_execution_receipt(plan)]

    validation = validate_loopx_turn_host_result(plan, result)

    assert validation["ok"] is True
    reconciliation = validation["result"]["subagent_reconciliation"]
    assert reconciliation["status"] == "reconciled"
    assert reconciliation["observation_only"] is True
    assert reconciliation["settlement_enforced"] is False
    assert reconciliation["child_guard"] == {
        "schema_version": "child_execution_guard_v0",
        "enforced_boundaries": ["pre_spawn_task_packet"],
        "validated_observations": [
            "receipt_task_packet_binding",
            "context_mode_binding",
            "workspace_boundary",
            "effect_boundary",
        ],
        "projected_dispositions": [
            "stop_child",
            "quarantine_evidence",
            "continue_parent",
            "fallback_actions",
        ],
        "unsupported_boundaries": [
            "evidence_acceptance_enforcement",
            "live_host_tool_interception",
            "automatic_host_child_termination",
        ],
        "parent_acceptance_required": True,
    }
    assert reconciliation["parent_blocked"] is False
    assert reconciliation["parent_continuation"] == "continue"
    assert reconciliation["counts"] == {
        "planned": 1,
        "pre_spawn_rejected": 0,
        "observed": 1,
        "aligned": 1,
        "incomplete": 0,
        "rejected": 0,
        "cancelled": 0,
        "drifted": 0,
        "orphaned": 0,
    }
    lane = reconciliation["lanes"][0]
    assert lane["status"] == "aligned"
    assert lane["evidence_disposition"] == "candidate_for_parent_acceptance"
    assert lane["recommended_child_action"] == "return_to_parent"
    assert lane["parent_blocked"] is False
    assert lane["candidate_evidence_refs"] == ["artifact:fixture-review"]
    assert "quarantined_evidence_refs" not in lane


def test_host_result_observes_missing_and_drifted_child_receipts() -> None:
    plan = _adaptive_observation_plan()
    missing = validate_loopx_turn_host_result(plan, _host_result(plan))

    assert missing["ok"] is True
    assert missing["result"]["subagent_reconciliation"]["status"] == "incomplete"
    assert missing["result"]["subagent_reconciliation"]["lanes"][0]["reason_codes"] == [
        "worker_receipt_missing"
    ]

    drifted_result = _host_result(plan)
    drifted_result["child_execution_receipts"] = [
        _child_execution_receipt(
            plan,
            effect_classes=["external_write"],
        )
    ]
    drifted = validate_loopx_turn_host_result(plan, drifted_result)

    assert drifted["ok"] is True
    reconciliation = drifted["result"]["subagent_reconciliation"]
    assert reconciliation["status"] == "drifted"
    assert reconciliation["lanes"][0]["reason_codes"] == [
        "side_effect_boundary_exceeded"
    ]
    assert reconciliation["lanes"][0]["evidence_disposition"] == "quarantined"
    assert reconciliation["lanes"][0]["recommended_child_action"] == "stop_child"
    assert reconciliation["lanes"][0]["parent_blocked"] is False
    assert reconciliation["lanes"][0]["quarantined_evidence_refs"] == [
        "artifact:fixture-review"
    ]
    assert "candidate_evidence_refs" not in reconciliation["lanes"][0]
    assert reconciliation["lanes"][0]["fallback_actions"] == [
        "retry_fresh",
        "replace_child",
        "serial_takeover",
        "ignore_optional_result",
    ]

    packet_mismatch_result = _host_result(plan)
    packet_mismatch_result["child_execution_receipts"] = [
        {
            **_child_execution_receipt(plan),
            "task_packet_digest": "sha256:" + "0" * 64,
        }
    ]
    packet_mismatch = validate_loopx_turn_host_result(plan, packet_mismatch_result)
    assert packet_mismatch["ok"] is True
    assert packet_mismatch["result"]["subagent_reconciliation"]["lanes"][0][
        "reason_codes"
    ] == ["task_packet_mismatch"]

    context_mismatch_result = _host_result(plan)
    context_mismatch_result["child_execution_receipts"] = [
        {
            **_child_execution_receipt(plan),
            "context_mode": "forked_snapshot",
        }
    ]
    context_mismatch = validate_loopx_turn_host_result(plan, context_mismatch_result)
    assert context_mismatch["ok"] is True
    context_lane = context_mismatch["result"]["subagent_reconciliation"]["lanes"][0]
    assert context_lane["reason_codes"] == ["context_mode_mismatch"]
    assert context_lane["evidence_disposition"] == "quarantined"

    no_evidence_result = _host_result(plan)
    no_evidence_result["child_execution_receipts"] = [
        _child_execution_receipt(plan, evidence_refs=[])
    ]
    no_evidence = validate_loopx_turn_host_result(plan, no_evidence_result)
    assert no_evidence["ok"] is True
    assert no_evidence["result"]["subagent_reconciliation"]["lanes"][0][
        "reason_codes"
    ] == ["aggregate_settlement_without_lane_evidence"]


@pytest.mark.parametrize(
    ("receipt_status", "lane_status"),
    [
        ("failed", "rejected"),
        ("cancelled", "cancelled"),
    ],
)
def test_host_result_guards_terminal_unsuccessful_child_receipts(
    receipt_status: str,
    lane_status: str,
) -> None:
    plan = _adaptive_observation_plan()
    result = _host_result(plan)
    result["child_execution_receipts"] = [
        {
            **_child_execution_receipt(plan),
            "status": receipt_status,
        }
    ]

    validation = validate_loopx_turn_host_result(plan, result)

    assert validation["ok"] is True
    reconciliation = validation["result"]["subagent_reconciliation"]
    assert reconciliation["status"] == "guarded"
    assert reconciliation["parent_blocked"] is False
    lane = reconciliation["lanes"][0]
    assert lane["status"] == lane_status
    assert lane["evidence_disposition"] == "quarantined"
    assert lane["recommended_child_action"] == "stop_child"


def test_host_result_requires_planned_workspace_for_writing_child() -> None:
    plan = _adaptive_observation_plan(required_write_scopes=["src/**"])
    topology = plan["subagent_execution_topology"]
    lane = topology["lanes"][0]
    receipt = _child_execution_receipt(
        plan,
        effect_classes=["local_read", "held_workspace_write"],
    )
    result = _host_result(plan)
    result["child_execution_receipts"] = [receipt]

    missing_workspace = validate_loopx_turn_host_result(plan, result)
    assert missing_workspace["ok"] is True
    assert missing_workspace["result"]["subagent_reconciliation"]["lanes"][0][
        "reason_codes"
    ] == ["workspace_mismatch"]

    receipt["workspace_ref"] = lane["workspace_ref"]
    aligned = validate_loopx_turn_host_result(plan, result)
    assert aligned["ok"] is True
    assert aligned["result"]["subagent_reconciliation"]["status"] == "reconciled"


def test_enabled_host_result_rejects_receipt_local_path() -> None:
    plan = _adaptive_observation_plan()
    result = _host_result(plan)
    receipt = _child_execution_receipt(plan)
    receipt["workspace_ref"] = "/Users/example/raw-worker-path"
    result["child_execution_receipts"] = [receipt]

    rejected = validate_loopx_turn_host_result(plan, result)
    assert rejected["ok"] is False
    assert "absolute local path" in " ".join(rejected["errors"])


@pytest.mark.parametrize(
    ("field", "value", "expected_error"),
    [
        (
            "worker_ref",
            "C:/workspace/private/worker.json",
            "contains an absolute local path",
        ),
    ],
)
def test_enabled_host_result_rejects_path_shaped_opaque_refs(
    field: str,
    value: object,
    expected_error: str,
) -> None:
    plan = _adaptive_observation_plan()
    result = _host_result(plan)
    receipt = _child_execution_receipt(plan)
    receipt[field] = value
    result["child_execution_receipts"] = [receipt]

    rejected = validate_loopx_turn_host_result(plan, result)

    assert rejected["ok"] is False
    assert expected_error in " ".join(rejected["errors"])
    assert "child_execution_receipts" not in rejected["result"]
    rejected_value = value[0] if isinstance(value, list) else value
    assert rejected_value not in json.dumps(
        rejected["result"],
        ensure_ascii=False,
    )
    reconciliation = rejected["result"]["subagent_reconciliation"]
    assert reconciliation["counts"]["observed"] == 0
    assert reconciliation["lanes"][0]["receipt_present"] is False


def test_managed_start_waits_before_host_and_replay_needs_no_new_admission(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "admit": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: object) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def wait(_identity: object) -> dict[str, object]:
        calls["admit"] += 1
        return {
            "admitted": False,
            "reason": "minimum_interval_wait",
            "next_eligible_at_ms": 9000,
        }

    common = dict(
        host_runner=host,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    denied = run_loopx_turn_once(plan, admit_start=wait, **common)
    assert denied["status"] == "interval_wait"
    assert denied["admission"]["next_eligible_at_ms"] == 9000
    assert denied["effects"]["host_invoked"] is False
    assert calls == {"host": 0, "admit": 1, "writeback": 0, "spend": 0, "scheduler": 0}
    # Lock-holder metadata is not a committed Turn journal on Windows.
    assert not turn_journal_path(
        tmp_path / "runtime", goal_id="fixture-goal",
        turn_key=str(plan["transaction"]["turn_key"]),
    ).exists()

    def allow(_identity: object) -> dict[str, object]:
        calls["admit"] += 1
        return {"admitted": True, "reserved": True, "reason": "admitted"}

    committed = run_loopx_turn_once(plan, admit_start=allow, **common)
    assert committed["status"] == "committed"
    assert calls["host"] == 1
    replay = run_loopx_turn_once(plan, admit_start=wait, **common)
    assert replay["replayed"] is True
    assert calls["admit"] == 2
    assert calls["host"] == 1


def _configure_managed_floor(runtime_root: Path, *, minutes_value: int) -> None:
    """Write the owner floor through the shipped TypeScript cadence store."""

    configured = effect_runtime_result(
        "quota.automation_cadence.manage",
        {
            "runtime_root": str(runtime_root),
            "goal_id": "fixture-goal",
            "agent_id": None,
            "automation_id": None,
            "operation": "configure",
            "expected_revision": 0,
            "min_interval_minutes": minutes_value,
            "owner_reference": "fixture-owner",
            "execute": True,
        },
    )
    assert configured["min_interval_minutes"] == minutes_value, configured


def _cadence_starts(runtime_root: Path) -> list[dict[str, object]]:
    """Read the real TypeScript cadence store that admits managed starts."""

    stores = []
    for path in sorted(runtime_root.rglob("*.json")):
        if path.name.endswith(".lock.holder.json"):
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            isinstance(payload, dict)
            and str(payload.get("schema_version", "")).startswith(
                "automation_cadence_store"
            )
            and payload.get("goal_id") == "fixture-goal"
        ):
            stores.append(payload)
    assert len(stores) == 1, stores
    return list(stores[0]["starts"])


class _FrozenTurnClock:
    """Freeze the managed-start clock so a test can cross the owner floor."""

    def __init__(self, now_ms: int) -> None:
        self._now_ns = now_ms * 1_000_000

    def time_ns(self) -> int:
        return self._now_ns


def _managed_cadence(runtime_root: Path) -> ManagedCadenceStart:
    return managed_cadence_start(
        runtime_root=runtime_root,
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        automation_id=None,
        manual_reason=None,
    )


def _managed_start_fixture(
    tmp_path: Path,
) -> tuple[dict[str, object], Path, dict[str, int], dict[str, object]]:
    plan = _plan()
    runtime_root = tmp_path / "runtime"
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: object) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    _configure_managed_floor(runtime_root, minutes_value=1)
    return (
        plan,
        runtime_root,
        calls,
        {
            "host_runner": host,
            "project": tmp_path,
            "runtime_root": runtime_root,
            "goal_id": "fixture-goal",
            "timeout_seconds": 5,
            "execute": True,
            "task_validator": _passing_validator,
            "writeback": writeback,
            "spend": spend,
            "scheduler": scheduler,
        },
    )


def test_reserved_managed_start_recovers_after_death_before_the_first_journal_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash between the cadence reservation and the journal must not strand a Turn.

    The reservation is written by the real TypeScript cadence store and the
    process is interrupted before any Turn journal write, so the restart asks
    with the same request identity.
    """

    plan, runtime_root, calls, common = _managed_start_fixture(tmp_path)
    turn_key = str(plan["transaction"]["turn_key"])  # type: ignore[index]

    def die_after_reservation(identity: Mapping[str, object]) -> dict[str, object]:
        reservation = _managed_cadence(runtime_root).admit(identity)
        assert reservation["admitted"] is True and reservation["reserved"] is True
        raise RuntimeError("simulated process death after the cadence reservation")

    with pytest.raises(RuntimeError, match="simulated process death"):
        run_loopx_turn_once(plan, admit_start=die_after_reservation, **common)

    assert [
        (row["state"], row["request_id"]) for row in _cadence_starts(runtime_root)
    ] == [("reserved", f"{turn_key}:1")]
    assert not [
        path
        for path in (runtime_root / "goals" / "fixture-goal" / "turns").glob("*.json")
        if not path.name.endswith(".lock.holder.json")
    ]
    assert calls == {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    started_at_ms = int(_cadence_starts(runtime_root)[0]["started_at_ms"])
    monkeypatch.setattr(turn_cadence, "time", _FrozenTurnClock(started_at_ms + 1))
    other = managed_cadence_start(
        runtime_root=runtime_root, goal_id="fixture-goal", agent_id="codex-fixture",
        automation_id="different", manual_reason=None,
    )
    denied = run_loopx_turn_once(plan, admit_start=other.admit, confirm_start=other.confirm, **common)
    assert denied["status"] == "interval_wait", denied
    assert calls == {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    restart = _managed_cadence(runtime_root)
    recovered = run_loopx_turn_once(
        plan, admit_start=restart.admit, confirm_start=restart.confirm, **common
    )

    assert recovered["status"] == "committed", recovered
    assert recovered["admission"]["resumed"] is True
    assert calls == {"host": 1, "writeback": 1, "spend": 1, "scheduler": 1}
    assert [
        (row["state"], row["request_id"]) for row in _cadence_starts(runtime_root)
    ] == [("started", f"{turn_key}:1")]


def test_reserved_managed_start_recovers_after_death_before_the_attempt_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same recovery holds when the journal exists without an attempt."""

    plan, runtime_root, calls, common = _managed_start_fixture(tmp_path)
    turn_key = str(plan["transaction"]["turn_key"])  # type: ignore[index]
    cadence = _managed_cadence(runtime_root)
    journal_writes = turn_executor._write_journal

    def die_before_attempt_record(path: Path, journal: dict[str, object]) -> None:
        if journal.get("host_attempt_count", 0) > 0:
            raise RuntimeError("simulated process death before the attempt record")
        journal_writes(path, journal)

    monkeypatch.setattr(turn_executor, "_write_journal", die_before_attempt_record)
    with pytest.raises(RuntimeError, match="simulated process death"):
        run_loopx_turn_once(
            plan, admit_start=cadence.admit, confirm_start=cadence.confirm, **common
        )
    monkeypatch.setattr(turn_executor, "_write_journal", journal_writes)

    journal = _journal(runtime_root)
    assert journal["host_attempt_count"] == 0
    assert journal["admission"]["reserved"] is True
    assert [
        (row["state"], row["request_id"]) for row in _cadence_starts(runtime_root)
    ] == [("reserved", f"{turn_key}:1")]
    assert calls == {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    started_at_ms = int(_cadence_starts(runtime_root)[0]["started_at_ms"])
    monkeypatch.setattr(turn_cadence, "time", _FrozenTurnClock(started_at_ms + 1))
    restart = _managed_cadence(runtime_root)
    recovered = run_loopx_turn_once(
        plan, admit_start=restart.admit, confirm_start=restart.confirm, **common
    )

    assert recovered["status"] == "committed", recovered
    assert calls == {"host": 1, "writeback": 1, "spend": 1, "scheduler": 1}
    assert [
        (row["state"], row["request_id"]) for row in _cadence_starts(runtime_root)
    ] == [("started", f"{turn_key}:1")]


def test_run_once_rejects_oversized_built_in_host_result(tmp_path: Path) -> None:
    plan = _plan()
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)
    oversized = _host_result(plan)
    oversized["summary"] = "x" * 13_000

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: oversized,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["ok"] is False
    assert payload["reason"] == "built-in host result exceeded the result budget"
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}


def test_invalid_host_result_reinvocation_reenters_admission(tmp_path: Path) -> None:
    plan = _plan()
    calls = {"host": 0, "admit": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: object) -> dict[str, object]:
        calls["host"] += 1
        return {"invalid": True} if calls["host"] == 1 else _host_result(plan)

    def admit(identity: dict[str, object]) -> dict[str, object]:
        calls["admit"] += 1
        assert identity["attempt"] == (1 if calls["admit"] == 1 else 2)
        return {"admitted": calls["admit"] != 2, "reason": "minimum_interval_wait"}

    common = dict(
        host_runner=host,
        admit_start=admit,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    first = run_loopx_turn_once(plan, **common)
    waiting = run_loopx_turn_once(plan, retry_failed=True, **common)
    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)

    assert first["result_kind"] == "validation_failed"
    assert (
        waiting["status"] == "interval_wait"
        and waiting["effects"]["host_invoked"] is False
    )
    assert recovered["status"] == "committed"
    assert calls == {"host": 2, "admit": 3, "writeback": 1, "spend": 1, "scheduler": 1}


def _host_execution_args(host, tmp_path, writeback, spend, scheduler):
    return {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "writeback": writeback,
        "spend": spend,
        "scheduler": scheduler,
    }


def test_run_once_bounds_provider_capacity_retries_without_spending_quota(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        raise BuiltInHostError(
            "codex_cli_provider_capacity",
            failure_kind="provider_capacity",
        )

    common = _host_execution_args(host, tmp_path, writeback, spend, scheduler)

    first = run_loopx_turn_once(plan, **common)
    second = run_loopx_turn_once(plan, retry_failed=True, **common)
    third = run_loopx_turn_once(plan, retry_failed=True, **common)

    assert first["host_failure"]["attempt"] == 1
    assert first["host_failure"]["retry"]["backoff_seconds"] == 30
    assert second["host_failure"]["attempt"] == 2
    assert second["host_failure"]["retry"]["backoff_seconds"] == 60
    assert third["host_failure"]["attempt"] == 3
    assert third["host_failure"]["retry"]["max_attempts"] == 3
    with pytest.raises(TurnRecoveryBlockedError) as exc_info:
        run_loopx_turn_once(plan, retry_failed=True, **common)
    assert exc_info.value.decision["reason"] == "host_retry_budget_exhausted"
    assert calls == {"host": 3, "writeback": 0, "spend": 0, "scheduler": 0}


def test_run_once_never_blindly_retries_output_budget_exhaustion(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        raise BuiltInHostError(
            "dsh_output_budget_exhausted_no_final",
            failure_kind="output_budget_exhausted",
        )

    common = _host_execution_args(host, tmp_path, writeback, spend, scheduler)

    failed = run_loopx_turn_once(plan, **common)

    assert failed["reason"] == "dsh_output_budget_exhausted_no_final"
    assert failed["host_failure"] == {
        "schema_version": "loopx_turn_host_failure_v0",
        "kind": "output_budget_exhausted",
        "attempt": 1,
        "retryable": False,
    }
    with pytest.raises(TurnRecoveryBlockedError) as exc_info:
        run_loopx_turn_once(plan, retry_failed=True, **common)
    assert exc_info.value.decision["reason"] == "host_retry_not_available"
    assert calls == {"host": 1, "writeback": 0, "spend": 0, "scheduler": 0}


@pytest.mark.parametrize("native_children", [True])
def test_run_once_resumes_session_observed_by_recoverable_failed_turn(
    tmp_path: Path, native_children: bool,
) -> None:
    plan = _codex_plan()
    if native_children:
        plan["turn_envelope"]["agent_context"] = {"contributions": [
            {"capability_id": "multi_subagent", "facts": {"max_children": 3}}]}
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    session_actions: list[str] = []
    writeback, spend, scheduler = _callbacks(calls)

    def host(request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        if native_children:
            assert request["host_attempt"] == calls["host"]
            assert request["host_attempt"] == _journal(tmp_path / "runtime")["host_attempt_count"]
        else:
            assert "host_attempt" not in request
        session = request["session"]
        assert isinstance(session, dict)
        session_actions.append(str(session["action"]))
        if calls["host"] == 1:
            raise BuiltInHostError(
                "codex_cli_timeout",
                recovery_kind="resume_session",
            )
        return _host_result(plan)

    def session_binding(
        _turn_envelope: Mapping[str, object],
    ) -> dict[str, object]:
        return {
            "schema_version": "loopx_turn_session_binding_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        }

    common = {
        "host_runner": host,
        "session_binding_resolver": session_binding,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
        "scheduler": scheduler,
    }

    failed = run_loopx_turn_once(plan, **common)
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    inspected = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
        retry_failed=True,
        session_binding_resolver=session_binding,
    )
    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)

    assert failed["reason"] == "codex_cli_timeout"
    assert inspected["recovery_decision"]["can_continue"] is True
    assert inspected["recovery_decision"]["resume_from"] == "host_execute"
    assert inspected["recovery_decision"]["reinvoke_host"] is True
    assert recovered["recovery"]["planned"] == inspected["recovery_decision"]
    assert recovered["status"] == "committed"
    assert session_actions == ["start_new", "resume"]
    replay = run_loopx_turn_once(plan, **common)
    assert replay["replayed"] is True
    assert _journal(tmp_path / "runtime")["host_attempt_count"] == 2
    assert calls == {"host": 2, "writeback": 1, "spend": 1, "scheduler": 1}


@pytest.mark.parametrize("host_recovery", ["corrupted"])
def test_run_once_rejects_corrupted_failed_turn_recovery_before_host_retry(
    tmp_path: Path,
    host_recovery: object,
) -> None:
    plan = _codex_plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        if calls["host"] == 1:
            raise BuiltInHostError(
                "codex_cli_timeout",
                recovery_kind="resume_session",
            )
        return _host_result(plan)

    common = {
        "host_runner": host,
        "session_binding_resolver": lambda _turn_envelope: {
            "schema_version": "loopx_turn_session_binding_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-fixture",
            "todo_id": "todo_fixture0001",
        },
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
        "scheduler": scheduler,
    }

    failed = run_loopx_turn_once(plan, **common)
    journal_paths = [
        path
        for path in (tmp_path / "runtime" / "goals" / "fixture-goal" / "turns").glob(
            "*.json"
        )
        if not path.name.endswith(".lock.holder.json")
    ]
    assert len(journal_paths) == 1
    journal = json.loads(journal_paths[0].read_text(encoding="utf-8"))
    journal["host_recovery"] = host_recovery
    journal_paths[0].write_text(json.dumps(journal), encoding="utf-8")

    with pytest.raises(ValueError, match="host recovery"):
        run_loopx_turn_once(plan, retry_failed=True, **common)

    assert failed["reason"] == "codex_cli_timeout"
    assert calls == {"host": 1, "writeback": 0, "spend": 0, "scheduler": 0}


def test_run_once_recoverable_failed_turn_rejects_session_identity_drift(
    tmp_path: Path,
) -> None:
    plan = _codex_plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        raise BuiltInHostError(
            "codex_cli_timeout",
            recovery_kind="resume_session",
        )

    common = {
        "host_runner": host,
        "session_binding_resolver": lambda _turn_envelope: {
            "schema_version": "loopx_turn_session_binding_v0",
            "goal_id": "fixture-goal",
            "agent_id": "codex-from-another-agent",
            "todo_id": "todo_fixture0001",
        },
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
        "scheduler": scheduler,
    }

    failed = run_loopx_turn_once(plan, **common)
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    inspected = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
        retry_failed=True,
        session_binding_resolver=common["session_binding_resolver"],
    )
    assert inspected["recovery_decision"]["action"] == "blocked"
    assert (
        inspected["recovery_decision"]["reason"] == "session_binding_identity_mismatch"
    )
    with pytest.raises(ValueError, match="session binding does not match") as exc_info:
        run_loopx_turn_once(plan, retry_failed=True, **common)
    assert exc_info.value.decision == inspected["recovery_decision"]

    assert failed["reason"] == "codex_cli_timeout"
    assert calls == {"host": 1, "writeback": 0, "spend": 0, "scheduler": 0}


@pytest.mark.parametrize("saved_outcome", ["outcome_progress"])
def test_provider_can_commit_before_its_journal_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    saved_outcome: str,
) -> None:
    plan = _plan()
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    _writeback, spend, scheduler = _callbacks(calls)
    provider_records: dict[str, dict[str, object]] = {}

    def writeback(_result: dict[str, object], effect_ref: str) -> dict[str, object]:
        calls["writeback"] += 1
        payload = {"ok": True, "appended": True, "effect_ref": effect_ref}
        provider_records[effect_ref] = payload
        return payload

    write_journal = turn_executor._write_journal

    def fail_before_writeback_checkpoint(
        path: Path,
        journal: Mapping[str, object],
    ) -> None:
        if "writeback" in journal and "quota_spend" not in journal:
            raise RuntimeError("injected crash before writeback checkpoint")
        write_journal(path, journal)

    monkeypatch.setattr(
        turn_executor,
        "_write_journal",
        fail_before_writeback_checkpoint,
    )

    with pytest.raises(
        RuntimeError,
        match="injected crash before writeback checkpoint",
    ):
        run_loopx_turn_once(
            plan,
            host_runner=lambda _request: _host_result(plan),
            project=tmp_path,
            runtime_root=tmp_path / "runtime",
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=spend,
            scheduler=scheduler,
        )

    journal = _journal(tmp_path / "runtime")
    assert calls == {"writeback": 1, "spend": 0, "scheduler": 0}
    assert journal["completed_phases"] == list(TRANSACTION_PHASES[:3])
    assert "writeback" not in journal
    prepared = journal["effect_attempts"]["durable_writeback"]
    assert prepared["status"] == "prepared"
    assert prepared["effect_ref"] in provider_records

    monkeypatch.setattr(turn_executor, "_write_journal", write_journal)
    # Model metadata accepted by a historical producer. A new candidate gate
    # cannot erase this unresolved provider commit or replace its saved result.
    journal["host_result"]["delivery_outcome"] = saved_outcome
    write_journal(
        turn_journal_path(
            tmp_path / "runtime", goal_id="fixture-goal", turn_key=journal["turn_key"],
        ),
        journal,
    )
    unresolved = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: pytest.fail("host must not run during recovery"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        writeback_resolver=lambda _effect_ref: {"kind": "unknown", "reason": "provider unavailable"},
        spend=spend,
        scheduler=scheduler,
    )
    assert unresolved["result_kind"] == "writeback_failed"
    assert unresolved["receipt"]["failed_phase"] == "durable_writeback"
    assert _journal(tmp_path / "runtime")["effect_attempts"]["durable_writeback"] == prepared
    assert calls == {"writeback": 1, "spend": 0, "scheduler": 0}
    resumed = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: pytest.fail("host must not run during recovery"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        writeback_resolver=lambda effect_ref: {
            "kind": "committed",
            "payload": provider_records[effect_ref],
        },
        retry_failed=True,
        spend=spend,
        scheduler=scheduler,
    )

    assert resumed["status"] == "committed"
    assert calls == {"writeback": 1, "spend": 1, "scheduler": 1}
    assert "effect_attempts" not in _journal(tmp_path / "runtime")
    assert _journal(tmp_path / "runtime")["host_result"]["delivery_outcome"] == saved_outcome


def _recreate_after_commit(registry, *, goal_instance_id, operation_id):
    return RecreateGoalRequest(
        registry_path=registry,
        goal_id="fixture-goal",
        goal_instance_id=goal_instance_id,
        operation_id=operation_id,
    )


def test_recreation_waits_for_admitted_provider_checkpoint(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    provider_committed = threading.Event()
    allow_provider_return = threading.Event()
    turn_finished = threading.Event()
    turn_errors: list[BaseException] = []
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}

    def writeback(
        _result: dict[str, object],
        effect_ref: str,
    ) -> dict[str, object]:
        calls["writeback"] += 1
        provider_committed.set()
        assert allow_provider_return.wait(timeout=5)
        return {"ok": True, "appended": True, "effect_ref": effect_ref}

    def run_turn() -> None:
        try:
            run_loopx_turn_once(
                plan,
                host_runner=lambda _request: _host_result(plan),
                project=tmp_path,
                runtime_root=runtime_root,
                goal_id="fixture-goal",
                timeout_seconds=5,
                execute=True,
                task_validator=_passing_validator,
                writeback=writeback,
                spend=lambda: (
                    calls.__setitem__("spend", calls["spend"] + 1)
                    or {"ok": True, "appended": True}
                ),
                scheduler=lambda _spend: (
                    calls.__setitem__("scheduler", calls["scheduler"] + 1)
                    or {"completed": True}
                ),
                goal_admission=admission,
            )
        except BaseException as exc:
            turn_errors.append(exc)
        finally:
            turn_finished.set()

    turn_thread = threading.Thread(target=run_turn)
    turn_thread.start()
    assert provider_committed.wait(timeout=5), turn_errors

    request = _recreate_after_commit(
        registry,
        goal_instance_id=INSTANCE_A,
        operation_id="recreate-after-provider-commit",
    )
    blocked = recreate_goal_instance(request)

    assert blocked["ok"] is False
    assert blocked["status"] == "drain_required"
    assert load_project_registry(registry)["goals"][0]["goal_instance_id"] == INSTANCE_A
    gate_path = (
        registry.parent
        / ".loopx"
        / "lifecycle"
        / "goal-instance"
        / "turn-settlement"
        / alias_digest("fixture-goal")
        / "gate.json"
    )
    gate = json.loads(gate_path.read_text(encoding="utf-8"))
    assert gate["state"] == "closing"

    allow_provider_return.set()
    assert turn_finished.wait(timeout=5)
    turn_thread.join(timeout=5)

    assert len(turn_errors) == 1
    assert isinstance(turn_errors[0], FirstPartyHostRuntimeRejected)
    assert turn_errors[0].code == "goal_retirement_in_progress"
    journal = _journal(runtime_root)
    assert journal["writeback"]["appended"] is True
    assert "effect_attempts" not in journal
    assert calls == {"writeback": 1, "spend": 0, "scheduler": 0}

    recreated = recreate_goal_instance(request)
    assert recreated["ok"] is True
    assert recreated["replayed"] is False
    assert recreated["goal_ref"]["goal_instance_id"] != INSTANCE_A
    assert (
        load_project_registry(registry)["goals"][0]["goal_instance_id"]
        == (recreated["goal_ref"]["goal_instance_id"])
    )


def test_source_provider_cannot_change_admitted_effect_ref(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)

    failed = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(plan),
        project=tmp_path,
        runtime_root=runtime_root,
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=lambda _result, _effect_ref: {
            "ok": True,
            "appended": True,
            "effect_ref": "different-effect",
        },
        spend=lambda: pytest.fail("quota must not run after identity drift"),
        scheduler=lambda _spend: pytest.fail(
            "scheduler must not run after identity drift"
        ),
        goal_admission=admission,
    )
    assert failed["status"] == "failed"
    assert failed["settlement_result"]["failure"]["kind"] == "identity_mismatch"

    blocked = recreate_goal_instance(
        _recreate_after_commit(
            registry,
            goal_instance_id=INSTANCE_A,
            operation_id="recreate-after-provider-identity-drift",
        )
    )
    assert blocked["status"] == "drain_required"
    assert blocked["pending_effects"][0]["reason"] == "provider_readback_required"


def test_recreation_cannot_publish_before_tail_hold_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    hold_started = threading.Event()
    allow_hold = threading.Event()
    turn_finished = threading.Event()
    turn_errors: list[BaseException] = []
    original_hold = type(
        admission.turn_effect_admission(
            turn_key=str(plan["transaction"]["turn_key"]),
            journal_path=turn_executor.turn_journal_path(
                runtime_root,
                goal_id="fixture-goal",
                turn_key=str(plan["transaction"]["turn_key"]),
            ),
        )
    ).hold

    def blocked_hold(
        self: object,
        step_kind: object,
        effect_ref: str,
        persist_journal: object,
    ) -> None:
        hold_started.set()
        assert allow_hold.wait(timeout=5)
        original_hold(self, step_kind, effect_ref, persist_journal)

    monkeypatch.setattr(
        "loopx.control_plane.goals.first_party_host_admission."
        "FirstPartyHostTurnEffectAdmission.hold",
        blocked_hold,
    )

    def run_turn() -> None:
        try:
            run_loopx_turn_once(
                plan,
                host_runner=lambda _request: _host_result(plan),
                project=tmp_path,
                runtime_root=runtime_root,
                goal_id="fixture-goal",
                timeout_seconds=5,
                execute=True,
                task_validator=_passing_validator,
                writeback=lambda _result: {"ok": True, "appended": True},
                spend=lambda: {"ok": True, "appended": True},
                scheduler=lambda _spend: {"completed": True},
                goal_admission=admission,
            )
        except BaseException as exc:
            turn_errors.append(exc)
        finally:
            turn_finished.set()

    turn_thread = threading.Thread(target=run_turn)
    turn_thread.start()
    assert hold_started.wait(timeout=5), turn_errors
    request = _recreate_after_commit(registry, goal_instance_id=INSTANCE_A, operation_id="recreate-before-tail-hold")

    blocked = recreate_goal_instance(request)

    assert blocked["status"] == "drain_required"
    assert load_project_registry(registry)["goals"][0]["goal_instance_id"] == INSTANCE_A
    allow_hold.set()
    assert turn_finished.wait(timeout=5)
    turn_thread.join(timeout=5)
    assert turn_errors == []
    assert recreate_goal_instance(request)["ok"] is True


def _no_followup_completion():
    return {
        "ok": True,
        "appended": True,
        "completion": {
            "todo_id": "todo_fixture0001",
            "continuation": "no_followup",
        },
    }


@pytest.mark.parametrize(
    ("result_kind", "tail_step"),
    [
        ("validated_completion", "terminal_closeout"),
    ],
)
def test_final_provider_checkpoint_persists_tail_hold_before_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result_kind: str,
    tail_step: str,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)

    def crash_before_tail_confirmation(
        _self: object,
        _step_kind: object,
        _effect_ref: str,
    ) -> None:
        raise RuntimeError("injected crash after final provider checkpoint")

    monkeypatch.setattr(
        turn_executor.TurnSettlementJournalAdapter,
        "hold_tail",
        crash_before_tail_confirmation,
    )
    completion_callbacks = (
        {
            "completion_writeback": lambda _result: pytest.fail(
                "terminal completion must not use the pre-spend lifecycle callback"
            ),
            "completion_intent": lambda _result: {
                "todo_id": "todo_fixture0001",
                "continuation": "no_followup",
            },
            "terminal_closeout": lambda _result: _no_followup_completion(),
        }
        if result_kind == "validated_completion"
        else {}
    )

    with pytest.raises(
        RuntimeError,
        match="injected crash after final provider checkpoint",
    ):
        run_loopx_turn_once(
            plan,
            host_runner=lambda _request: _host_result(plan, kind=result_kind),
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=lambda _result: {"ok": True, "appended": True},
            spend=lambda: {"ok": True, "appended": True},
            scheduler=lambda _spend: pytest.fail(
                "scheduler must not run before tail confirmation"
            ),
            goal_admission=admission,
            **completion_callbacks,
        )

    journal = _journal(runtime_root)
    hold = journal["source_effect_hold"]
    assert hold["status"] == "held"
    assert hold["step_kind"] == tail_step
    assert "effect_attempts" not in journal

    blocked = recreate_goal_instance(
        _recreate_after_commit(
            registry,
            goal_instance_id=INSTANCE_A,
            operation_id=f"recreate-after-{tail_step}-checkpoint",
        )
    )
    assert blocked["status"] == "drain_required"
    assert blocked["pending_effects"] == [
        {
            "turn_key": str(plan["transaction"]["turn_key"]),
            "step_kind": tail_step,
            "reason": "turn_tail_recovery_required",
            "recovery_action": (
                "Resume this Turn to finish its settlement tail, "
                "then retry recreate-goal."
            ),
        }
    ]
    assert load_project_registry(registry)["goals"][0]["goal_instance_id"] == INSTANCE_A

    journal_path = turn_journal_path(
        runtime_root,
        goal_id="fixture-goal",
        turn_key=str(plan["transaction"]["turn_key"]),
    )
    hold["schema_version"] = "loopx_source_turn_effect_hold_invalid"
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    conflicted = recreate_goal_instance(
        _recreate_after_commit(
            registry,
            goal_instance_id=INSTANCE_A,
            operation_id=f"recreate-after-{tail_step}-checkpoint",
        )
    )
    assert conflicted["changed"] is False
    assert conflicted["replayed"] is True
    assert conflicted["pending_effects"][0]["reason"] == "turn_tail_conflict"


@pytest.mark.parametrize("first_scheduler_result", ["exception"])
def test_recreation_waits_for_tail_recovery(
    tmp_path: Path,
    first_scheduler_result: str,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    def host(_request: Mapping[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def writeback(_result: Mapping[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def spend() -> dict[str, object]:
        calls["spend"] += 1
        return {"ok": True, "appended": True}

    def first_scheduler(_spend: Mapping[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        if first_scheduler_result == "exception":
            raise KeyboardInterrupt
        return {"completed": False, "acknowledged": False}

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": runtime_root,
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
        "goal_admission": admission,
    }
    if first_scheduler_result == "exception":
        with pytest.raises(KeyboardInterrupt):
            run_loopx_turn_once(plan, scheduler=first_scheduler, **common)
    else:
        first = run_loopx_turn_once(plan, scheduler=first_scheduler, **common)
        assert first["status"] == "scheduler_action_required"

    request = _recreate_after_commit(
        registry,
        goal_instance_id=INSTANCE_A,
        operation_id=f"recreate-after-tail-{first_scheduler_result}",
    )
    blocked = recreate_goal_instance(request)
    assert blocked["status"] == "drain_required"
    assert blocked["pending_effects"][0]["reason"] == ("turn_tail_recovery_required")

    def healthy_scheduler(_spend: Mapping[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {"completed": True, "acknowledged": True}

    recovered = run_loopx_turn_once(plan, scheduler=healthy_scheduler, **common)
    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 1, "spend": 1, "scheduler": 2}
    assert recreate_goal_instance(request)["ok"] is True


@pytest.mark.parametrize(
    ("readback_kind", "recreation_completes"),
    [
        ("committed", True),
        ("unknown", False),
    ],
)
def test_recreation_reconciles_crashed_source_provider_without_reexecution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    readback_kind: str,
    recreation_completes: bool,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime_root = registry.parent
    _write_source_registry(registry, INSTANCE_A)
    plan = _source_plan()
    admission = _admit_fixture_plan(registry, plan)
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    provider_records: dict[str, dict[str, object]] = {}

    def writeback(
        _result: dict[str, object],
        effect_ref: str,
    ) -> dict[str, object]:
        calls["writeback"] += 1
        payload = {"ok": True, "appended": True, "effect_ref": effect_ref}
        provider_records[effect_ref] = payload
        return payload

    write_journal = turn_executor._write_journal

    def fail_before_writeback_checkpoint(
        path: Path,
        journal: Mapping[str, object],
        **kwargs: object,
    ) -> None:
        if "writeback" in journal and "quota_spend" not in journal:
            raise RuntimeError("injected source checkpoint crash")
        write_journal(path, journal, **kwargs)

    monkeypatch.setattr(
        turn_executor,
        "_write_journal",
        fail_before_writeback_checkpoint,
    )
    with pytest.raises(RuntimeError, match="injected source checkpoint crash"):
        run_loopx_turn_once(
            plan,
            host_runner=lambda _request: _host_result(plan),
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=lambda: pytest.fail("quota must not run before writeback checkpoint"),
            scheduler=lambda _spend: pytest.fail(
                "scheduler must not run before writeback checkpoint"
            ),
            goal_admission=admission,
        )
    monkeypatch.setattr(turn_executor, "_write_journal", write_journal)

    request = _recreate_after_commit(
        registry,
        goal_instance_id=INSTANCE_A,
        operation_id=f"recreate-after-{readback_kind}-readback",
    )
    blocked = recreate_goal_instance(request)
    assert blocked["status"] == "drain_required"

    effect_ref = next(iter(provider_records))

    def resolver(_effect_ref: str) -> dict[str, object]:
        assert _effect_ref == effect_ref
        if readback_kind == "committed":
            return {"kind": "committed", "payload": provider_records[effect_ref]}
        if readback_kind == "absent":
            return {"kind": "absent"}
        return {"kind": "unknown", "reason": "provider unavailable"}

    def forbidden_writeback(
        _result: dict[str, object],
        _effect_ref: str,
    ) -> dict[str, object]:
        pytest.fail("retirement recovery must not re-execute the provider")

    try:
        resumed = run_loopx_turn_once(
            plan,
            host_runner=lambda _request: pytest.fail(
                "settlement recovery must not relaunch the Host"
            ),
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=forbidden_writeback,
            writeback_resolver=resolver,
            spend=lambda: (
                calls.__setitem__("spend", calls["spend"] + 1)
                or {"ok": True, "appended": True}
            ),
            scheduler=lambda _spend: (
                calls.__setitem__("scheduler", calls["scheduler"] + 1)
                or {"completed": True}
            ),
            goal_admission=admission,
        )
    except FirstPartyHostRuntimeRejected as exc:
        assert readback_kind == "committed"
        assert exc.code == "goal_retirement_in_progress"
    else:
        assert resumed["status"] == "failed"

    assert calls == {"writeback": 1, "spend": 0, "scheduler": 0}
    retried = recreate_goal_instance(request)
    assert retried["ok"] is recreation_completes
    if recreation_completes:
        assert retried["goal_ref"]["goal_instance_id"] != INSTANCE_A
    else:
        assert retried["status"] == "drain_required"
        assert load_project_registry(registry)["goals"][0]["goal_instance_id"] == (
            INSTANCE_A
        )


def _active_goal_completion():
    return {
        "ok": True,
        "appended": True,
        "completion": {
            "todo_id": "todo_fixture0001",
            "continuation": "active_goal",
        },
    }


def test_adaptive_completion_upgrades_legacy_plan_with_primary_todo_identity(
    tmp_path: Path,
) -> None:
    plan = _adaptive_plan()
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    transaction.pop("settlement_plan", None)
    calls = {"completion": 0, "spend": 0, "scheduler": 0}

    def completion_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["completion"] += 1
        return _active_goal_completion()

    committed = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(
            plan,
            kind="validated_completion",
        ),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=lambda _result: {"ok": True, "appended": True},
        completion_writeback=completion_writeback,
        completion_intent=lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "active_goal",
        },
        terminal_closeout=lambda _result: _no_followup_completion(),
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        scheduler=lambda _spend: (
            calls.__setitem__("scheduler", calls["scheduler"] + 1)
            or {"completed": True, "acknowledged": True}
        ),
    )

    assert committed["status"] == "committed"
    assert committed["receipt"]["lineage"]["todo_id"] == "todo_fixture0001"
    assert calls == {"completion": 1, "spend": 1, "scheduler": 1}


def test_validated_completion_requires_explicit_lifecycle_writeback(
    tmp_path: Path,
) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps(_host_result(plan, kind="validated_completion")),
        encoding="utf-8",
    )
    calls = {"writeback": 0, "completion": 0, "spend": 0, "scheduler": 0}

    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def spend() -> dict[str, object]:
        calls["spend"] += 1
        return {"ok": True, "appended": True}

    def scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {"completed": True, "acknowledged": True}

    payload = run_loopx_turn_once(
        plan,
        host_argv=_host_argv(result_path, tmp_path / "host-count"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["result_kind"] == "validation_failed"
    assert payload["receipt"]["failed_phase"] == "validation"
    assert calls == {"writeback": 0, "completion": 0, "spend": 0, "scheduler": 0}


def test_validated_completion_commits_once_with_lifecycle_outcome(
    tmp_path: Path,
) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps(_host_result(plan, kind="validated_completion")),
        encoding="utf-8",
    )
    calls = {"writeback": 0, "completion": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def completion_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["completion"] += 1
        return _active_goal_completion()

    kwargs = {
        "host_argv": _host_argv(result_path, tmp_path / "host-count"),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "completion_writeback": completion_writeback,
        "completion_intent": lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "active_goal",
        },
        "terminal_closeout": lambda _result: _no_followup_completion(),
        "spend": spend,
        "scheduler": scheduler,
    }
    first = run_loopx_turn_once(plan, **kwargs)
    replay = run_loopx_turn_once(plan, **kwargs)

    assert first["status"] == "committed"
    assert first["effects"]["state_written"] is True
    assert first["effects"]["quota_spent"] is True
    assert replay["replayed"] is True
    assert not any(replay["effects"].values())
    assert calls == {"writeback": 0, "completion": 1, "spend": 1, "scheduler": 1}
    assert _journal(tmp_path / "runtime")["writeback"]["completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "active_goal",
    }


def test_invalid_completion_outcome_fails_closed_without_spending(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"completion": 0, "spend": 0, "scheduler": 0}
    writeback, _spend, _scheduler = _callbacks(calls)

    def completion_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["completion"] += 1
        return {
            "ok": True,
            "appended": True,
            "completion": {"todo_id": "todo_other", "continuation": "active_goal"},
        }

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(plan, kind="validated_completion"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        completion_writeback=completion_writeback,
        completion_intent=lambda _result: {
            "todo_id": "todo_other",
            "continuation": "active_goal",
        },
        terminal_closeout=lambda _result: _no_followup_completion(),
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {
                "ok": True,
                "appended": True,
            }
        ),
        scheduler=lambda _spend: (
            calls.__setitem__("scheduler", calls["scheduler"] + 1)
            or {"completed": True, "acknowledged": True}
        ),
    )

    assert payload["result_kind"] == "writeback_failed"
    assert payload["receipt"]["result_kind"] == "writeback_failed"
    assert payload["receipt"]["failed_phase"] == "durable_writeback"
    assert payload["settlement_result"]["failure"]["kind"] == "writeback_rejected"
    assert calls == {"completion": 0, "spend": 0, "scheduler": 0}


def test_terminal_closeout_runs_only_after_matching_spend_receipt(
    tmp_path: Path,
) -> None:
    plan = _plan()
    events: list[str] = []

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(
            plan,
            kind="validated_completion",
        ),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=lambda _result: (
            events.append("writeback") or {"ok": True, "appended": True}
        ),
        completion_writeback=lambda _result: pytest.fail(
            "terminal completion must not use the pre-spend lifecycle callback"
        ),
        completion_intent=lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "no_followup",
        },
        spend=lambda: events.append("spend") or {"ok": True, "appended": True},
        terminal_closeout=lambda _result: (
            events.append("terminal_closeout")
            or _no_followup_completion()
        ),
        scheduler=lambda _spend: (
            events.append("scheduler") or {"completed": True, "acknowledged": True}
        ),
    )

    assert payload["status"] == "committed"
    assert events == ["writeback", "spend", "terminal_closeout", "scheduler"]
    assert [
        receipt["step_kind"] for receipt in payload["settlement_result"]["receipts"]
    ] == ["validation", "durable_writeback", "quota_spend", "terminal_closeout"]
    assert payload["todo_completion"] == {
        "todo_id": "todo_fixture0001",
        "continuation": "no_followup",
    }


def test_terminal_closeout_lost_receipt_retries_without_repeating_effects(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {
        "writeback": 0,
        "spend": 0,
        "terminal_attempt": 0,
        "terminal_mutation": 0,
        "scheduler": 0,
    }
    terminal_committed = False

    def terminal_closeout(_result: dict[str, object]) -> dict[str, object]:
        nonlocal terminal_committed
        calls["terminal_attempt"] += 1
        if not terminal_committed:
            terminal_committed = True
            calls["terminal_mutation"] += 1
            return {
                "ok": False,
                "appended": False,
                "reason": "terminal closeout receipt was interrupted",
            }
        return _no_followup_completion()

    common = {
        "host_runner": lambda _request: _host_result(
            plan,
            kind="validated_completion",
        ),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": lambda _result: (
            calls.__setitem__("writeback", calls["writeback"] + 1)
            or {"ok": True, "appended": True}
        ),
        "completion_writeback": lambda _result: pytest.fail(
            "terminal completion must not use the pre-spend lifecycle callback"
        ),
        "completion_intent": lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "no_followup",
        },
        "spend": lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        "terminal_closeout": terminal_closeout,
        "scheduler": lambda _spend: (
            calls.__setitem__("scheduler", calls["scheduler"] + 1)
            or {"completed": True, "acknowledged": True}
        ),
    }

    failed = run_loopx_turn_once(plan, **common)
    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)

    assert failed["result_kind"] == "terminal_closeout_failed"
    assert failed["receipt"]["failed_phase"] == "terminal_closeout"
    assert failed["effects"]["quota_spent"] is True
    assert recovered["status"] == "committed"
    assert calls == {
        "writeback": 1,
        "spend": 1,
        "terminal_attempt": 2,
        "terminal_mutation": 1,
        "scheduler": 1,
    }


def test_validated_completion_recovers_after_writeback_without_repeating_completion(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"completion": 0, "spend": 0, "scheduler": 0}

    def completion_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["completion"] += 1
        return _active_goal_completion()

    def interrupted_spend() -> dict[str, object]:
        calls["spend"] += 1
        raise SystemExit(8)

    def scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {"completed": True, "acknowledged": True}

    def healthy_spend() -> dict[str, object]:
        calls["spend"] += 1
        return {"ok": True, "appended": True}

    common = {
        "host_runner": lambda _request: _host_result(
            plan,
            kind="validated_completion",
        ),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": lambda _result: {"ok": True, "appended": True},
        "completion_writeback": completion_writeback,
        "completion_intent": lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "active_goal",
        },
        "terminal_closeout": lambda _result: _no_followup_completion(),
        "scheduler": scheduler,
    }
    with pytest.raises(SystemExit):
        run_loopx_turn_once(plan, spend=interrupted_spend, **common)

    recovered = run_loopx_turn_once(
        plan,
        spend=healthy_spend,
        spend_resolver=lambda _effect_ref: {"kind": "absent"},
        **common,
    )

    assert recovered["status"] == "committed"
    assert calls == {"completion": 1, "spend": 2, "scheduler": 1}


def test_run_once_recovers_after_process_exit_before_writeback(tmp_path: Path) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_host_result(plan)), encoding="utf-8")
    count_path = tmp_path / "host-count"
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    healthy_writeback, spend, scheduler = _callbacks(calls)

    def interrupted_writeback(_result: dict[str, object]) -> dict[str, object]:
        raise SystemExit(7)

    common = {
        "host_argv": _host_argv(result_path, count_path),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "spend": spend,
        "scheduler": scheduler,
    }
    with pytest.raises(SystemExit):
        run_loopx_turn_once(plan, writeback=interrupted_writeback, **common)

    interrupted = _journal(tmp_path / "runtime")
    assert interrupted["completed_phases"] == [
        "host_execute",
        "typed_result",
        "validation",
    ]
    assert interrupted["task_validation"]["status"] == "passed"
    assert "writeback" not in interrupted

    recovered = run_loopx_turn_once(
        plan,
        writeback=healthy_writeback,
        writeback_resolver=lambda _effect_ref: {"kind": "absent"},
        **common,
    )

    assert recovered["status"] == "committed"
    assert count_path.read_text(encoding="utf-8") == "1"
    assert calls == {"writeback": 1, "spend": 1, "scheduler": 1}


@pytest.mark.parametrize(
    ("drift_kind", "expected_violations"),
    (
        (
            "todo_binding",
            ["settlement_binding_mismatch", "journal_not_terminal"],
        ),
    ),
)
def test_run_once_blocks_drifted_settlement_identity_before_any_provider(
    tmp_path: Path,
    drift_kind: str,
    expected_violations: list[str],
) -> None:
    plan = _plan()
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    settlement_plan = transaction["settlement_plan"]
    assert isinstance(settlement_plan, dict)
    identity = settlement_plan["identity"]
    assert isinstance(identity, dict)
    if drift_kind == "goal_and_agent":
        identity["goal_id"] = "other-goal"
        identity["agent_id"] = "other-agent"
    else:
        identity["todo_id"] = "todo_other0002"
    identity["effect_id"] = ":".join(
        (
            str(identity["goal_id"]),
            str(identity["agent_id"]),
            str(identity["todo_id"]),
            str(identity["turn_instance_id"]),
        )
    )
    turn_key = str(transaction["turn_key"])
    runtime_root = tmp_path / "runtime"
    journal_path = turn_executor.turn_journal_path(
        runtime_root,
        goal_id="fixture-goal",
        turn_key=turn_key,
    )
    journal_path.parent.mkdir(parents=True)
    journal_path.write_text(
        json.dumps(
            {
                "schema_version": LOOPX_TURN_JOURNAL_SCHEMA_VERSION,
                "goal_id": "fixture-goal",
                "turn_key": turn_key,
                "status": "in_progress",
                "completed_phases": list(TRANSACTION_PHASES[:3]),
                "plan": plan,
                "host_result": _host_result(plan),
                "task_validation": _passing_validator(plan, _host_result(plan)),
            }
        ),
        encoding="utf-8",
    )
    loaded_plan = load_loopx_turn_plan_from_journal(
        runtime_root,
        goal_id="fixture-goal",
        turn_key=turn_key,
    )
    inspected = turn_executor.inspect_loopx_turn_journal(
        runtime_root,
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=turn_key,
    )
    assert inspected["violations"] == expected_violations
    assert inspected["journal_consistent"] is False
    assert inspected["recovery_decision"]["action"] == "blocked"

    calls = {
        "host": 0,
        "validation": 0,
        "writeback": 0,
        "writeback_readback": 0,
        "spend": 0,
        "spend_readback": 0,
        "scheduler": 0,
        "terminal_closeout": 0,
        "terminal_closeout_readback": 0,
    }

    def unexpected_provider(name: str):
        def invoke(*_args: object, **_kwargs: object) -> dict[str, object]:
            calls[name] += 1
            raise AssertionError(f"{name} provider must not run")

        return invoke

    with pytest.raises(TurnRecoveryBlockedError) as exc_info:
        run_loopx_turn_once(
            loaded_plan,
            host_runner=unexpected_provider("host"),
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=unexpected_provider("validation"),
            writeback=unexpected_provider("writeback"),
            writeback_resolver=unexpected_provider("writeback_readback"),
            spend=unexpected_provider("spend"),
            spend_resolver=unexpected_provider("spend_readback"),
            scheduler=unexpected_provider("scheduler"),
            terminal_closeout=unexpected_provider("terminal_closeout"),
            terminal_closeout_resolver=unexpected_provider(
                "terminal_closeout_readback"
            ),
        )

    assert exc_info.value.decision == inspected["recovery_decision"]
    assert all(count == 0 for count in calls.values())


@pytest.mark.parametrize("fresh_checkpoint", [True])
def test_run_once_recovers_saved_host_result_from_validation_without_host_retry(
    tmp_path: Path, fresh_checkpoint: bool,
) -> None:
    plan = _plan()
    calls = {"host": 0, "validation": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        result = _host_result(plan)
        if fresh_checkpoint:
            result.pop("vision_unchanged_reason")
            result.update(path_delta_mode="unchanged", agent_vision_json=json.dumps(_continued_vision()))
        return result

    def interrupted_validation(
        _plan: dict[str, object],
        _result: dict[str, object],
    ) -> dict[str, object]:
        calls["validation"] += 1
        raise SystemExit(9)

    common = _host_execution_args(host, tmp_path, writeback, spend, scheduler)
    with pytest.raises(SystemExit):
        run_loopx_turn_once(
            plan,
            task_validator=interrupted_validation,
            **common,
        )

    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    inspected = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
    )
    assert inspected["replay_legal"] is False
    assert inspected["recovery_decision"]["can_continue"] is True
    assert inspected["recovery_decision"]["resume_from"] == "validation"
    assert inspected["recovery_decision"]["reinvoke_host"] is False
    if fresh_checkpoint:
        saved = json.loads(turn_journal_path(
            tmp_path / "runtime", goal_id="fixture-goal",
            turn_key=str(transaction["turn_key"]),
        ).read_text())
        assert saved["host_result"]["agent_vision"]["path_delta"]["outcome"] == "continue"

    recovered = run_loopx_turn_once(
        plan,
        task_validator=_passing_validator,
        **common,
    )

    assert recovered["status"] == "committed"
    assert recovered["recovery"]["planned"] == inspected["recovery_decision"]
    assert recovered["recovery"]["actual"] == {
        "status": "finished",
        "journal_status": "committed",
        "completed_phases": list(TRANSACTION_PHASES),
        "host_invoked": False,
    }
    audited = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
    )
    assert audited["last_recovery"] == recovered["recovery"]
    assert calls == {
        "host": 1,
        "validation": 1,
        "writeback": 1,
        "spend": 1,
        "scheduler": 1,
    }


@pytest.mark.parametrize("overflow", [False, True])
def test_run_once_resumes_after_writeback_without_duplicate_effects(
    tmp_path: Path, overflow: bool,
) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result = _host_result(plan)
    if overflow:
        result["summary"] = "文" * 444
    result_path.write_text(json.dumps(result), encoding="utf-8")
    count_path = tmp_path / "host-count"
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, healthy_spend, scheduler = _callbacks(calls)

    def interrupted_spend() -> dict[str, object]:
        raise SystemExit(8)

    common = {
        "host_argv": _host_argv(result_path, count_path),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "scheduler": scheduler,
    }
    with pytest.raises(SystemExit):
        run_loopx_turn_once(plan, spend=interrupted_spend, **common)

    interrupted = _journal(tmp_path / "runtime")
    assert interrupted["completed_phases"] == [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
    ]
    assert interrupted["writeback"]["appended"] is True
    assert "quota_spend" not in interrupted

    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    resumed_plan = load_loopx_turn_plan_from_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        turn_key=str(transaction["turn_key"]),
    )
    recovered = run_loopx_turn_once(
        resumed_plan,
        spend=healthy_spend,
        spend_resolver=lambda _effect_ref: {"kind": "absent"},
        **common,
    )

    assert recovered["status"] == "committed"
    assert count_path.read_text(encoding="utf-8") == "1"
    assert calls == {"writeback": 1, "spend": 1, "scheduler": 1}


def test_cancellation_before_writeback_preserves_prefix_and_resumes(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def cancelled_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        raise KeyboardInterrupt

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "spend": lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        "scheduler": lambda _spend: {"completed": True, "acknowledged": True},
    }
    with pytest.raises(KeyboardInterrupt):
        run_loopx_turn_once(plan, writeback=cancelled_writeback, **common)

    assert _journal(tmp_path / "runtime")["completed_phases"] == [
        "host_execute",
        "typed_result",
        "validation",
    ]
    recovered = run_loopx_turn_once(
        plan,
        writeback=lambda _result: (
            calls.__setitem__("writeback", calls["writeback"] + 1)
            or {"ok": True, "appended": True}
        ),
        writeback_resolver=lambda _effect_ref: {"kind": "absent"},
        **common,
    )

    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 2, "spend": 1}


def test_cancellation_during_scheduler_preserves_settlement_and_resumes(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def spend() -> dict[str, object]:
        calls["spend"] += 1
        return {"ok": True, "appended": True}

    def cancelled_scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        raise KeyboardInterrupt

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
    }
    with pytest.raises(KeyboardInterrupt):
        run_loopx_turn_once(plan, scheduler=cancelled_scheduler, **common)

    interrupted_journal = _journal(tmp_path / "runtime")
    assert interrupted_journal["completed_phases"] == [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
        "quota_spend",
    ]
    assert [
        receipt["step_kind"]
        for receipt in interrupted_journal["settlement_result"]["receipts"]
    ] == ["validation", "durable_writeback", "quota_spend"]

    def healthy_scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {"completed": True, "acknowledged": True}

    recovered = run_loopx_turn_once(plan, scheduler=healthy_scheduler, **common)

    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 1, "spend": 1, "scheduler": 2}


def test_permission_denial_from_host_is_typed_and_explicitly_retried(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        if calls["host"] == 1:
            raise PermissionError("host denied")
        return _host_result(plan)

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": lambda _result: (
            calls.__setitem__("writeback", calls["writeback"] + 1)
            or {"ok": True, "appended": True}
        ),
        "spend": lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        "scheduler": lambda _spend: {"completed": True, "acknowledged": True},
    }
    failed = run_loopx_turn_once(plan, **common)
    replayed = run_loopx_turn_once(plan, **common)
    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)

    assert failed["result_kind"] == "host_failure"
    assert failed["receipt"]["failed_phase"] == "host_execute"
    assert failed["reason"] == "PermissionError"
    assert replayed["replayed"] is True
    assert recovered["status"] == "committed"
    assert calls == {"host": 2, "writeback": 1, "spend": 1}


def test_permission_denial_during_spend_preserves_writeback_and_resumes(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def denied_spend() -> dict[str, object]:
        calls["spend"] += 1
        raise PermissionError("quota ledger denied")

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "scheduler": lambda _spend: {"completed": True, "acknowledged": True},
    }
    with pytest.raises(PermissionError):
        run_loopx_turn_once(plan, spend=denied_spend, **common)

    assert _journal(tmp_path / "runtime")["completed_phases"] == [
        "host_execute",
        "typed_result",
        "validation",
        "durable_writeback",
    ]
    recovered = run_loopx_turn_once(
        plan,
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        spend_resolver=lambda _effect_ref: {"kind": "absent"},
        **common,
    )

    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 1, "spend": 2}


def test_quota_run_index_conflict_is_audited_and_retry_keeps_completed_work(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.quota.spend_commit import QuotaRunIndexConflict

    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def conflicting_spend() -> dict[str, object]:
        calls["spend"] += 1
        raise QuotaRunIndexConflict(
            "quota run index compare-and-swap precondition failed"
        )

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "scheduler": lambda _spend: {"completed": True, "acknowledged": True},
    }
    failed = run_loopx_turn_once(plan, spend=conflicting_spend, **common)

    assert failed["result_kind"] == "quota_spend_failed"
    assert failed["receipt"]["failed_phase"] == "quota_spend"
    assert failed["settlement_result"]["failure"]["kind"] == "quota_spend_rejected"
    assert [
        receipt["step_kind"] for receipt in failed["settlement_result"]["receipts"]
    ] == ["validation", "durable_writeback"]
    assert _journal(tmp_path / "runtime")["status"] == "failed"

    replayed = run_loopx_turn_once(
        plan,
        spend=lambda: pytest.fail("failed replay must not call the provider"),
        **common,
    )
    assert replayed["settlement_result"] == failed["settlement_result"]

    recovered = run_loopx_turn_once(
        plan,
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        retry_failed=True,
        **common,
    )
    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 1, "spend": 2}


def test_quota_admission_rejection_is_typed_and_retry_does_not_repeat_writeback(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.testing.quota_fixtures import quota_status_payload, quota_todo_item
    from loopx.quota import spend_quota_slot

    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0}

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["writeback"] += 1
        return {"ok": True, "appended": True}

    def reject_budget() -> dict[str, object]:
        calls["spend"] += 1
        status = quota_status_payload(
            goal_id="fixture-goal", status="active", recommended_action="continue",
            quota_state="throttled", quota_extra={"spent_slots": 10, "allowed_slots": 10},
            agent_todo_items=[quota_todo_item(todo_id="todo_fixture", title="Deliver a result")],
        )
        return spend_quota_slot(status, goal_id="fixture-goal", source="adapter", execute=True)

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "scheduler": lambda _spend: {"completed": True, "acknowledged": True},
    }
    failed = run_loopx_turn_once(plan, spend=reject_budget, **common)

    assert failed["result_kind"] == "quota_spend_failed"
    assert failed["receipt"]["result_kind"] == "quota_spend_failed"
    assert failed["receipt"]["failed_phase"] == "quota_spend"
    assert failed["settlement_result"]["failure"]["kind"] == "budget_rejected"
    assert [
        receipt["step_kind"] for receipt in failed["settlement_result"]["receipts"]
    ] == ["validation", "durable_writeback"]
    assert failed["effects"]["state_written"] is True
    assert failed["effects"]["quota_spent"] is False

    # Stored failure kinds remain historical facts, even if a later callback
    # would return a differently worded refusal. Replay runs no provider.
    replayed = run_loopx_turn_once(
        plan, spend=lambda: pytest.fail("failed replay must not call the provider"), **common,
    )
    assert replayed["settlement_result"] == failed["settlement_result"]
    assert calls == {"host": 1, "writeback": 1, "spend": 1}

    recovered = run_loopx_turn_once(
        plan,
        spend=lambda: (
            calls.__setitem__("spend", calls["spend"] + 1)
            or {"ok": True, "appended": True}
        ),
        retry_failed=True,
        **common,
    )

    assert recovered["status"] == "committed"
    assert calls == {"host": 1, "writeback": 1, "spend": 2}


def test_run_once_fails_closed_without_independent_task_validator(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(plan),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["ok"] is False
    assert payload["status"] == "failed"
    assert payload["result_kind"] == "validation_failed"
    assert payload["validation"]["status"] == "unavailable"
    assert payload["validation"]["recovery_kind"] == "repair_required"
    assert payload["receipt"]["failed_phase"] == "validation"
    assert payload["receipt"]["completed_phases"] == ["host_execute", "typed_result"]
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}


def test_run_once_retries_task_validation_without_reinvoking_host(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host(_request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        return _host_result(plan)

    def reject(
        _plan: dict[str, object],
        _result: dict[str, object],
    ) -> dict[str, object]:
        return {
            "status": "failed",
            "validator_kind": "fixture",
            "summary": "independent fixture postcondition is absent",
            "recovery_kind": "replan_required",
        }

    common = _host_execution_args(host, tmp_path, writeback, spend, scheduler)
    failed = run_loopx_turn_once(plan, task_validator=reject, **common)
    recovered = run_loopx_turn_once(
        plan,
        task_validator=_passing_validator,
        retry_failed=True,
        **common,
    )

    assert failed["result_kind"] == "validation_failed"
    assert failed["validation"]["recovery_kind"] == "replan_required"
    assert recovered["status"] == "committed"
    assert recovered["effects"]["host_invoked"] is False
    assert calls == {"host": 1, "writeback": 1, "spend": 1, "scheduler": 1}


def test_material_result_cannot_use_not_required_validation_receipt(
    tmp_path: Path,
) -> None:
    plan = _plan()
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: _host_result(plan),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=lambda _plan, _result: {
            "status": "not_required",
            "validator_kind": "fixture",
            "summary": "skip validation",
        },
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["result_kind"] == "validation_failed"
    assert payload["validation"]["status"] == "inconclusive"
    assert "cannot skip" in payload["validation"]["summary"]
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}


@pytest.mark.parametrize("result_kind", ["iteration_failed"])
def test_run_once_stops_without_writeback_or_spend(
    tmp_path: Path, result_kind: str
) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(
        json.dumps(_host_result(plan, kind=result_kind)), encoding="utf-8"
    )
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    payload = run_loopx_turn_once(
        plan,
        host_argv=_host_argv(result_path, tmp_path / "host-count"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["ok"] is True
    assert payload["status"] == "stopped"
    assert payload["receipt"]["status"] == "stopped"
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}


def test_run_once_projects_scheduler_action_without_false_ack(tmp_path: Path) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_host_result(plan)), encoding="utf-8")
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, _scheduler = _callbacks(calls)

    def scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        return {
            "completed": False,
            "apply_needed": True,
            "disposition": "host_action_required",
        }

    payload = run_loopx_turn_once(
        plan,
        host_argv=_host_argv(result_path, tmp_path / "host-count"),
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )

    assert payload["ok"] is True
    assert payload["status"] == "scheduler_action_required"
    assert payload["receipt"]["next_phase"] == "scheduler_apply"
    assert payload["effects"]["scheduler_acknowledged"] is False


def test_run_once_resumes_scheduler_without_repeating_committed_effects(
    tmp_path: Path,
) -> None:
    plan = _plan()
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_host_result(plan)), encoding="utf-8")
    count_path = tmp_path / "host-count"
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, _scheduler = _callbacks(calls)

    def scheduler(_spend: dict[str, object]) -> dict[str, object]:
        calls["scheduler"] += 1
        if calls["scheduler"] == 1:
            return {
                "completed": False,
                "apply_needed": True,
                "disposition": "host_action_required",
            }
        return {
            "completed": True,
            "acknowledged": True,
            "disposition": "applied_and_acknowledged",
        }

    kwargs = {
        "host_argv": _host_argv(result_path, count_path),
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "spend": spend,
        "scheduler": scheduler,
    }
    first = run_loopx_turn_once(plan, **kwargs)
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    inspected = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
    )
    resumed = run_loopx_turn_once(plan, **kwargs)

    assert first["status"] == "scheduler_action_required"
    assert inspected["replay_legal"] is False
    assert inspected["recovery_decision"]["resume_from"] == "scheduler_apply"
    assert inspected["recovery_decision"]["reinvoke_host"] is False
    assert resumed["recovery"]["planned"] == inspected["recovery_decision"]
    assert resumed["status"] == "committed"
    assert resumed["effects"]["scheduler_acknowledged"] is True
    assert count_path.read_text(encoding="utf-8") == "1"
    assert calls == {"writeback": 1, "spend": 1, "scheduler": 2}
    audited = turn_executor.inspect_loopx_turn_journal(
        tmp_path / "runtime",
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=str(transaction["turn_key"]),
    )
    assert audited["last_recovery"] == resumed["recovery"]


def test_run_once_fails_closed_when_the_managed_executor_cannot_launch(tmp_path):
    plan = _managed_plan(runtime_available=False)
    transaction = plan["transaction"]
    assert isinstance(transaction, dict)
    runtime_root = tmp_path / "runtime"
    journal = turn_journal_path(
        runtime_root,
        goal_id="fixture-goal",
        turn_key=str(transaction["turn_key"]),
    )

    payload = run_loopx_turn_once(
        plan,
        host_runner=lambda _request: pytest.fail(
            "an unavailable executor must not run"
        ),
        project=tmp_path,
        runtime_root=runtime_root,
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
    )

    assert payload["ok"] is False
    assert payload["status"] == "unavailable"
    assert payload["reason"] == "dsh_runtime_unavailable"
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    assert payload["quota_slot_spend_count"] == 0
    assert payload["managed_executor"] == plan["managed_executor"]
    assert journal.exists() is False


def test_host_result_contract_retry_keeps_ordinary_turn_remediation(
    tmp_path: Path,
) -> None:
    plan = _plan()
    seen_remediations: list[str] = []
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host_runner(request: Mapping[str, object]) -> dict[str, object]:
        calls["host"] += 1
        seen_remediations.append(str(request.get("retry_remediation") or ""))
        if calls["host"] == 1:
            return {
                **_host_result(plan),
                "path_delta_mode": "unchanged",
                "agent_vision_json": "{bad-json",
                "vision_unchanged_reason": "",
            }
        return _host_result(plan)

    common = dict(
        host_runner=host_runner,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    failed = run_loopx_turn_once(plan, **common)
    assert failed["status"] == "failed"
    assert failed["validation_stage"] == "host_result_contract"
    assert "unchanged path_delta_mode requires vision_unchanged_reason" not in failed["reason"]

    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)
    assert recovered["status"] == "committed", recovered
    assert calls == {"host": 2, "writeback": 1, "spend": 1, "scheduler": 1}
    assert "Prior host_result_contract failed" in seen_remediations[1]
    assert "invalid agent_vision_json" in seen_remediations[1]
    assert "stride_control" not in seen_remediations[1]


def test_retry_failed_validation_injects_remediation_instruction_for_private_work_evidence(
    tmp_path: Path,
) -> None:
    from loopx.control_plane.turn_driver.codex_cli import _prompt
    from loopx.control_plane.turn_driver.host_candidate import render_prompt

    plan = _plan()
    calls = {"host": 0, "writeback": 0, "completion": 0, "spend": 0, "scheduler": 0}
    seen_requests: list[dict[str, object]] = []
    writeback, spend, scheduler = _callbacks(calls)

    def completion_writeback(_result: dict[str, object]) -> dict[str, object]:
        calls["completion"] += 1
        return {
            "ok": True,
            "appended": True,
            "completion": {
                "todo_id": "todo_fixture0001",
                "continuation": "active_goal",
            },
        }

    def host(request: dict[str, object]) -> dict[str, object]:
        calls["host"] += 1
        seen_requests.append(dict(request))
        result = _host_result(plan, kind="validated_completion")
        result["validation_evidence"] = ["uv run pytest passed"]
        if calls["host"] == 1:
            result["work_evidence"] = [
                "Updated candidate implementation",
                "/tmp/fixture-private/initial/solution-validated.py preserves candidate",
            ]
            return result
        remediation = request.get("retry_remediation")
        assert isinstance(remediation, str)
        assert "host_result.work_evidence[1] contains a private-looking value" in remediation
        assert "workspace-relative paths" in remediation
        codex_prompt = _prompt(request)
        generic_prompt = render_prompt({
            "primary_action": "Advance one public fixture",
            "retry_remediation": remediation,
        })
        for prompt in (codex_prompt, generic_prompt):
            assert "host_result.work_evidence[1] contains a private-looking value" in prompt
            assert "Verified ordinary public URLs required by the task are allowed." in prompt
            assert "/tmp/fixture-private/" not in prompt
        result["work_evidence"] = [
            "Updated candidate implementation",
            "initial/solution-validated.py preserves candidate",
        ]
        return result

    common = {
        "host_runner": host,
        "project": tmp_path,
        "runtime_root": tmp_path / "runtime",
        "goal_id": "fixture-goal",
        "timeout_seconds": 5,
        "execute": True,
        "task_validator": _passing_validator,
        "writeback": writeback,
        "completion_writeback": completion_writeback,
        "completion_intent": lambda _result: {
            "todo_id": "todo_fixture0001",
            "continuation": "active_goal",
        },
        "terminal_closeout": lambda _result: {
            "ok": True,
            "appended": True,
            "completion": {
                "todo_id": "todo_fixture0001",
                "continuation": "no_followup",
            },
        },
        "spend": spend,
        "scheduler": scheduler,
    }

    failed = run_loopx_turn_once(plan, **common)
    assert failed["ok"] is False
    assert failed["status"] == "failed"
    assert failed["result_kind"] == "validation_failed"
    assert failed["validation_stage"] == "host_result_contract"
    assert "work_evidence[1] contains a private-looking value" in str(failed["reason"])
    assert "retry_remediation" not in plan

    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)
    assert recovered["ok"] is True
    assert recovered["status"] == "committed"
    assert recovered["result_kind"] == "validated_completion"
    assert recovered["effects"] == {
        "host_invoked": True,
        "state_written": True,
        "quota_spent": True,
        "scheduler_acknowledged": False,
    }
    assert calls["host"] == 2
    assert calls["writeback"] == 0
    assert calls["completion"] == 1
    assert calls["spend"] == 1
    assert len(seen_requests) == 2
    assert "retry_remediation" not in seen_requests[0]


def test_validation_evidence_is_ungated_and_auto_redacts_local_paths() -> None:
    plan = _plan()
    base = _host_result(plan, kind="validated_progress")
    base["work_evidence"] = ["artifact:public-change"]

    # Local absolute paths, empty strings, oversize lists, and null/omitted validation_evidence
    # never reject Turn settlement, while local paths are automatically redacted in-place.
    with_local_path = {
        **base,
        "validation_evidence": [
            "uv run pytest passed",
            "checked /Users/example/Developer/repo/out.json and /tmp/probe-run/log.txt",
            "",
            *[f"probe:{idx}" for idx in range(10)],
        ],
    }
    verdict = validate_loopx_turn_host_result(plan, with_local_path)
    assert verdict["ok"] is True, verdict["errors"]
    cleaned = verdict["result"]["validation_evidence"]
    assert len(cleaned) == 8
    assert cleaned[0] == "uv run pytest passed"
    assert "/Users/example" not in cleaned[1]
    assert "/tmp/probe-run" not in cleaned[1]
    assert "<local-path-redacted>" in cleaned[1]

    for omitted_variant in (None, [], "not-a-list"):
        variant = {**base, "validation_evidence": omitted_variant}
        verdict_omitted = validate_loopx_turn_host_result(plan, variant)
        assert verdict_omitted["ok"] is True, verdict_omitted["errors"]
        assert "validation_evidence" not in verdict_omitted["result"]


@pytest.mark.parametrize("code", ["goal_launch_not_allowed"])
def test_predispatch_launch_rejection_settles_journal_and_allows_future_retry(
    tmp_path: Path, code: str,
) -> None:
    from loopx.control_plane.turn_driver import inspect_loopx_turn_journal

    plan = _plan()
    runtime_root = tmp_path / "runtime"
    calls = {"host": 0, "writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host_runner(_request: Mapping[str, object]) -> dict[str, object]:
        calls["host"] += 1
        if calls["host"] == 1:
            raise BuiltInHostError("transient capacity", failure_kind="provider_capacity")
        if calls["host"] == 2:
            exc = FirstPartyHostRuntimeRejected(code)
            exc.execution_effects = {"state_written": True}
            raise exc
        return _host_result(plan)

    common = dict(
        host_runner=host_runner,
        project=tmp_path,
        runtime_root=runtime_root,
        goal_id="fixture-goal",
        timeout_seconds=5,
        execute=True,
        task_validator=_passing_validator,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    first = run_loopx_turn_once(plan, **common)
    assert first["status"] == "failed"

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        run_loopx_turn_once(plan, retry_failed=True, **common)
    assert exc_info.value.code == code
    assert exc_info.value.execution_effects == {
        "state_written": True,
        "host_invoked": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    journal = _journal(runtime_root)
    assert journal["status"] == "failed"
    assert journal["result_kind"] == "host_failure"
    assert journal["completed_phases"] == []
    assert journal["receipt"]["failed_phase"] == "host_execute"
    assert journal["host_failure"]["kind"] == "contract_rejected"

    inspected = inspect_loopx_turn_journal(
        runtime_root,
        goal_id="fixture-goal",
        agent_id="codex-fixture",
        turn_key=plan["transaction"]["turn_key"],
        retry_failed=True,
    )
    assert inspected["recovery_decision"]["action"] == "continue"
    assert inspected["recovery_decision"]["reason"] != "host_outcome_unknown"
    assert inspected["recovery_decision"]["reinvoke_host"] is True
    assert inspected["recovery_decision"]["resume_from"] == "host_execute"

    recovered = run_loopx_turn_once(plan, retry_failed=True, **common)
    assert recovered["status"] == "committed", recovered
    assert calls == {"host": 3, "writeback": 1, "spend": 1, "scheduler": 1}


@pytest.mark.parametrize(
    "raised, reason, error_code",
    [
        (
            CodexChatAgentError(
                "执行器当前不支持会话所选的模型，本轮未完成。", gate=None, error_code="unsupported_model",
            ),
            "CodexChatAgentError:unsupported_model",
            "unsupported_model",
        ),
        (CodexChatAgentError("generic fallback", gate=None), "CodexChatAgentError:host_gate", "host_gate"),
        (RuntimeError("private provider diagnostic"), "RuntimeError", None),
    ],
)
def test_an_in_process_host_exception_keeps_only_its_typed_code(
    tmp_path: Path, raised: Exception, reason: str, error_code: str | None,
) -> None:
    from loopx.capabilities.native_chat.turn_feedback import incomplete_turn_feedback

    plan = _plan()
    runtime_root = tmp_path / "runtime"
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host_runner(_request: Mapping[str, object]) -> dict[str, object]:
        raise raised

    failed = run_loopx_turn_once(
        plan, host_runner=host_runner, project=tmp_path, runtime_root=runtime_root,
        goal_id="fixture-goal", timeout_seconds=5, execute=True, task_validator=_passing_validator,
        writeback=writeback, spend=spend, scheduler=scheduler,
    )
    assert failed["ok"] is False and failed["status"] == "failed"
    assert failed["result_kind"] == "host_failure"
    assert failed["reason"] == reason
    assert failed.get("error_code") == error_code
    assert "private provider" not in json.dumps(failed)
    assert failed["effects"]["host_invoked"] is True and failed["effects"]["state_written"] is False
    journal = _journal(runtime_root)
    assert journal["status"] == "failed" and journal["reason"] == reason
    assert journal["host_failure"] == {
        "schema_version": "loopx_turn_host_failure_v0", "kind": "unknown", "attempt": 1, "retryable": False,
    }
    assert calls == {"writeback": 0, "spend": 0, "scheduler": 0}
    # The Turn reply names a refused model; every other code keeps the recorded generic text.
    reply = incomplete_turn_feedback(failed)
    assert reply == (
        "本轮执行失败。执行器当前不支持会话所选的模型。本次调用已调用执行器，未写回任务状态。"
        "请为该执行器换一个当前账户可用的模型，或修正它的默认模型后再继续。"
        if error_code == "unsupported_model" else
        "本轮执行失败。本次调用已调用执行器，未写回任务状态。"
    )


@pytest.mark.parametrize("code", ["stale_goal_instance"])
def test_post_dispatch_runtime_rejection_leaves_journal_unsettled(
    tmp_path: Path, code: str,
) -> None:
    plan = _plan()
    runtime_root = tmp_path / "runtime"
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)

    def host_runner(_request: Mapping[str, object]) -> dict[str, object]:
        raise FirstPartyHostRuntimeRejected(code)

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        run_loopx_turn_once(
            plan,
            host_runner=host_runner,
            project=tmp_path,
            runtime_root=runtime_root,
            goal_id="fixture-goal",
            timeout_seconds=5,
            execute=True,
            task_validator=_passing_validator,
            writeback=writeback,
            spend=spend,
            scheduler=scheduler,
        )
    assert exc_info.value.code == code
    journal = _journal(runtime_root)
    assert journal["status"] == "in_progress"
    assert "host_failure" not in journal


def test_optional_summary_overflow_preserves_validated_fields_and_checks_the_tail() -> None:
    plan = _plan()
    candidate = _host_result(plan)
    original = validate_loopx_turn_host_result(plan, candidate)
    assert original["ok"]
    boundary = "文" * 400
    for text in (boundary, boundary + "文", "文" * 444):
        supplied = {**candidate, "summary": text}
        checked = validate_loopx_turn_host_result(plan, supplied)
        assert checked["ok"], checked["errors"]
        expected = dict(original["result"])
        if text == boundary:
            expected["summary"] = text
        else:
            expected.pop("summary", None)
        assert checked["result"] == expected
        assert supplied["summary"] == text

    over = boundary + "!"
    for change in (
        {"summary": over + " token=" + "x" * 24},
        {"summary": 444},
        {"classification": "x" * 121},
        {"delivery_outcome": "outcome_gap"},
    ):
        checked = validate_loopx_turn_host_result(plan, {**candidate, "summary": over, **change})
        assert not checked["ok"], change
    assert not validate_loopx_turn_host_result(plan, {**candidate, "summary": over}, from_journal=True)["ok"]


def test_codex_observed_completion_requires_independent_acceptance_before_checkpoint():
    from loopx.control_plane.turn_driver.host_recovery import _accept_codex_completion

    plan = _codex_plan()
    plan["work_contract"] = plan["turn_envelope"]
    candidate = _host_result(plan, kind="validated_completion")
    candidate.update(work_evidence=["artifact:result"], validation_evidence=["check:independent"])
    journal = {"turn_key": candidate["turn_key"], "host_attempt_count": 1}
    snapshots = []

    def recover(result, digest="a" * 64, status="passed"):
        return _accept_codex_completion(
            journal, plan, {"candidate": result, "native_session_sha256": "a" * 64},
            session_binding_resolver=lambda _: {"native_session_sha256": digest},
            task_validator=lambda *_: {"status": status, "validator_kind": "fixture", "summary": "Independent artifact check."},
            completion_lifecycle_configured=True, persist_journal=snapshots.append,
        )

    assert not recover(candidate, status="failed")
    assert not recover(candidate, digest="b" * 64)
    assert not recover({**candidate, "turn_key": "sha256:" + "f" * 64})
    assert not recover({**candidate, "work_evidence": []})
    assert not recover(_host_result(plan))
    assert not snapshots and "host_result" not in journal
    assert recover(candidate)
    assert [entry["completed_phases"] for entry in snapshots] == [
        ["host_execute", "typed_result"], ["host_execute", "typed_result", "validation"],
    ]
    assert journal["host_attempt_count"] == 1 and journal["task_validation"]["ok"]


def test_fresh_wait_preserves_the_whole_condition_and_pins_only_optional_prose(tmp_path: Path) -> None:
    from hashlib import sha256

    from loopx.capabilities.native_chat.steward_turn_execution import _managed_answer
    from loopx.control_plane.turn_driver.host_candidate import normalize_turn_evidence_candidate

    key = "sha256:" + "a" * 64
    detail = "x" * 400 + " Do not submit the order."
    action = "a" * 1180 + " until verified."
    original = {"result_kind": "wait", "summary": detail, "next_action": action}

    def normalize(**changes: str) -> dict[str, object]:
        return normalize_turn_evidence_candidate(
            {**original, **changes}, turn_key=key, runtime_root_resolver=lambda: tmp_path,
        )

    for change in (
        {"summary": "x" * 400}, {"summary": detail + " " + str(tmp_path / "private.data")},
        {"next_action": " "}, {"next_action": "a" * 1201}, {"turn_key": "sha256:" + "b" * 64},
        {"result_kind": "user_action_required"}, {"result_kind": "iteration_failed"},
        {"result_kind": "validated_progress"},
    ):
        assert normalize(**change) == {**original, **change}
    assert not (tmp_path / "context-delivery").exists()
    assert normalize_turn_evidence_candidate(original, turn_key=key) == original
    assert normalize_turn_evidence_candidate(original, runtime_root_resolver=lambda: tmp_path) == original
    repaired = normalize()
    capture, = (tmp_path / "context-delivery").glob("recovery-*/required-context.json")
    data = capture.read_bytes()
    assert json.loads(data) == {"turn_key": key, "evidence": {"summary": [detail]}}
    assert repaired == {**original, "summary": "sha256:" + sha256(data).hexdigest()}
    assert _managed_answer(repaired) == action
    assert _managed_answer(original) == detail

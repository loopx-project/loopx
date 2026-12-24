from __future__ import annotations

from pathlib import Path

import pytest

from loopx.cli_commands.context_delivery_retention_scan import (
    _AdmissionIdentity,
    _is_admission_settled,
)
from loopx.control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from loopx.control_plane.quota import settlement as settlement_mod
from loopx.control_plane.quota.settlement import (
    QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA,
    prefetch_admission_settlement_cache,
    read_heartbeat_settlements_settled_batch,
)


def test_batch_settlement_status_matches_single_readback_and_uses_one_ipc_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.control_plane.test_context_delivery_retention import _run_cli_inprocess
    from tests.control_plane.test_quota_settlement_cli import (
        AGENT_ID,
        GOAL_ID,
        TODO_ID,
        _write_fixture,
    )

    _, runtime_root, registry = _write_fixture(tmp_path / "goal", provider="file")
    goal_id = GOAL_ID
    agent_id = AGENT_ID
    todo_id = TODO_ID

    code_begin, begin_payload = _run_cli_inprocess(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--begin-turn",
    )
    assert code_begin == 0, begin_payload
    settled_turn = str(begin_payload["heartbeat_receipt"]["turn_instance_id"])

    code_settle, settle_payload = _run_cli_inprocess(
        registry,
        runtime_root,
        "refresh-state",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        settled_turn,
        "--classification",
        "validated_progress",
        "--delivery-batch-scale",
        "single_surface",
        "--delivery-outcome",
        "outcome_progress",
        "--settle-turn",
        "--settlement-receipt",
    )
    assert code_settle == 0, settle_payload

    code_open, open_payload = _run_cli_inprocess(
        registry,
        runtime_root,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--begin-turn",
    )
    assert code_open == 0, open_payload
    unsettled_turn = str(open_payload["heartbeat_receipt"]["turn_instance_id"])

    admissions = [
        _AdmissionIdentity(
            runtime_root=str(runtime_root),
            goal_id=goal_id,
            turn_instance_id=settled_turn,
            agent_id=agent_id,
            todo_id=todo_id,
            replan_obligation_id=None,
        ),
        _AdmissionIdentity(
            runtime_root=str(runtime_root),
            goal_id=goal_id,
            turn_instance_id=unsettled_turn,
            agent_id=agent_id,
            todo_id=todo_id,
            replan_obligation_id=None,
        ),
        _AdmissionIdentity(
            runtime_root=str(runtime_root),
            goal_id=goal_id,
            turn_instance_id="guided-start:missing-turn-id",
            agent_id=agent_id,
            todo_id=todo_id,
            replan_obligation_id=None,
        ),
        _AdmissionIdentity(
            runtime_root=str(tmp_path / "foreign-runtime"),
            goal_id=goal_id,
            turn_instance_id=settled_turn,
            agent_id=agent_id,
            todo_id=todo_id,
            replan_obligation_id=None,
        ),
    ]

    single_cache: dict[tuple[str, str, str, str], bool] = {}
    expected = [
        _is_admission_settled(adm, runtime_root=runtime_root, settlement_cache=single_cache)
        for adm in admissions
    ]
    assert expected == [True, False, False, False]

    ipc_calls: list[str] = []
    orig_result = settlement_mod.effect_runtime_result

    def counting_result(operation: str, params: dict[str, object], **kwargs: object) -> object:
        ipc_calls.append(f"{operation}:{params.get('schema_version')}")
        return orig_result(operation, params, **kwargs)

    monkeypatch.setattr(settlement_mod, "effect_runtime_result", counting_result)

    batch_cache: dict[tuple[str, str, str, str], bool] = {}
    prefetch_admission_settlement_cache(admissions, runtime_root=runtime_root, settlement_cache=batch_cache)
    assert ipc_calls == [f"quota.settlement.read:{QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA}"]

    actual = [
        _is_admission_settled(adm, runtime_root=runtime_root, settlement_cache=batch_cache)
        for adm in admissions
    ]
    assert actual == expected
    assert len(ipc_calls) == 1

    direct = read_heartbeat_settlements_settled_batch(
        runtime_root,
        goal_id=goal_id,
        items=[
            {"agent_id": agent_id, "todo_id": todo_id, "turn_instance_id": settled_turn, "replan_obligation_id": None},
            {"agent_id": "INVALID AGENT!", "todo_id": todo_id, "turn_instance_id": settled_turn, "replan_obligation_id": None},
            {"agent_id": agent_id, "todo_id": todo_id, "turn_instance_id": unsettled_turn, "replan_obligation_id": None},
        ],
        tolerate_malformed_history=True,
    )
    assert direct == [True, False, False]

    assert read_heartbeat_settlements_settled_batch(runtime_root, goal_id=goal_id, items=[]) == []
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            "quota.settlement.read",
            {
                "schema_version": QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA,
                "runtime_root": "relative/path",
                "goal_id": goal_id,
                "items": [],
            },
        )
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            "quota.settlement.read",
            {
                "schema_version": QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA,
                "runtime_root": str(runtime_root.resolve()),
                "goal_id": goal_id,
                "items": [{} for _ in range(513)],
            },
        )

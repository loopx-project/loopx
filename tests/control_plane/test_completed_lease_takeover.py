"""Fenced takeover for a Todo completed under a reclaimed lease before guard reentry."""
from __future__ import annotations

import json
import shlex

import pytest

from loopx.control_plane.quota.execution_preparation import (
    RefreshTaskLeaseUnavailable,
    guard_first_writeback_execution,
)
from loopx.rollout_event_log import (
    append_rollout_event,
    build_rollout_event,
    load_rollout_events,
    rollout_event_log_path,
)
from tests.control_plane.test_execution_loss_closeout_cli import (
    OWNER, TURN, _fixture, _guard_args, _readback, _receipt_lines, _spend_run_count,
)


def _write_vision_patch(tmp_path, name: str, *, summary: str, reality: str, evidence: str):
    vision = tmp_path / name
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": summary},
        "path_delta": {
            "outcome": "continue",
            "prior_assumption": "Original lease expired mid-Turn.",
            "observed_reality": reality,
            "retained": ["Original task"],
            "evidence_refs": [evidence],
        },
    }))
    return vision


def _writeback_args_from_plan(decision: dict[str, object], vision_path) -> tuple[dict[str, object], list[str]]:
    plan = decision["interaction_contract"]["cli_channel"]["settlement_plan"]
    writeback = next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")
    tokens = shlex.split(writeback["semantic_closeout_command_template"])
    replacements = {
        "<validated_progress>": "revalidated_result",
        "<scale>": "implementation",
        "<outcome>": "outcome_progress",
        "<file>": str(vision_path),
    }
    args = [replacements.get(token, token) for token in tokens[tokens.index("refresh-state"):]]
    args += ["--no-global-sync", "--suppress-external-sinks"]
    return plan, args


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_completed_todo_under_reclaimed_lease_requires_guard_takeover_then_settles_once(
    tmp_path, monkeypatch, capsys, provider,
):
    """When completion ran under a reclaimed generation before guard takeover,
    direct refresh-state still fails closed, while rerunning the original guard
    records a fenced completed_lease_takeover receipt and settles once."""
    context = _fixture(tmp_path, monkeypatch, capsys, provider, source_profile=False)
    cli = context["cli"]
    code, completed = cli(
        "todo", "complete", "--goal-id", context["goal_id"],
        "--agent-id", OWNER, "--todo-id", context["todo"], "--turn-instance-id", TURN,
        "--claim-operation-id", context["current_claim"]["claim_operation_id"],
        "--evidence", "evidence:completed-before-takeover",
    )
    assert code == 0 and completed["ok"], completed
    assert (context["project"] / "completion-validator-ran").read_text() == "ran"

    vision = _write_vision_patch(
        tmp_path,
        "vision.json",
        summary="Settle completed work after fenced retired-lease takeover.",
        reality="Completion committed under the owner's reclaimed lease.",
        evidence="evidence:completed-before-takeover",
    )
    direct_refresh = [
        "refresh-state", "--goal-id", context["goal_id"], "--agent-id", OWNER,
        "--todo-id", context["todo"], "--turn-instance-id", TURN,
        "--classification", "revalidated_result", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--delivery-boundary", "semantic_closeout",
        "--agent-vision-json", str(vision), "--settle-turn", "--settlement-receipt",
        "--no-global-sync", "--suppress-external-sinks",
    ]
    # Before running the original guard, direct writeback stays fenced.
    code, denied = cli(*direct_refresh)
    assert code == 1 and denied["appended"] is False, denied
    assert denied["error_code"] == "refresh_task_lease_unavailable", denied
    assert _spend_run_count(context["runtime"]) == 0

    before_takeover_lines = _receipt_lines(context)
    code, decision = cli(*_guard_args(context))
    assert code == 0 and decision["ok"] is True, decision
    assert decision["unsettled_host_turn_recovery"]["repair"] == "durable_writeback", decision
    assert decision["heartbeat_receipt"]["status"] == "upgraded", decision["heartbeat_receipt"]
    assert decision["heartbeat_receipt"]["lease_takeover"]["original_lease_epoch"] == (
        context["original_lease"]["lease_epoch"]
    )
    assert decision["heartbeat_receipt"]["lease_takeover"]["current_lease_epoch"] == (
        context["current_lease"]["lease_epoch"]
    )
    assert decision["heartbeat_receipt"]["lease_takeover"]["completion_event_id"]

    readback = _readback(context)
    assert readback is not None
    assert readback.heartbeat_receipt["details"]["settlement_receipt_revision"] == "completed_lease_takeover"
    assert readback.prepared_lease["prepared_lease_epoch"] == context["current_lease"]["lease_epoch"]
    after_takeover_lines = _receipt_lines(context)
    assert after_takeover_lines[:len(before_takeover_lines)] == before_takeover_lines
    assert len(after_takeover_lines) == len(before_takeover_lines) + 1
    assert _spend_run_count(context["runtime"]) == 0

    # Replaying the guard is idempotent and appends no second takeover receipt.
    code, replayed_guard = cli(*_guard_args(context))
    assert code == 0 and replayed_guard["ok"] is True, replayed_guard
    assert replayed_guard["heartbeat_receipt"]["status"] == "replayed", replayed_guard["heartbeat_receipt"]
    assert _receipt_lines(context) == after_takeover_lines

    # Stale original-generation proof remains rejected even after completed takeover.
    stale_proof = {
        "idempotency_key": context["original_lease"]["idempotency_key"],
        "expected_version": context["original_lease"]["version"],
    }
    with pytest.raises(RefreshTaskLeaseUnavailable):
        with guard_first_writeback_execution(
            runtime_root=context["runtime"],
            registry_path=context["registry"],
            goal_id=context["goal_id"],
            todo_id=context["todo"],
            agent_id=OWNER,
            requested_proof=stale_proof,
            settlement=readback,
            locked_goal=None,
        ):
            pass

    plan, args = _writeback_args_from_plan(decision, vision)
    # The guard-returned writeback command settles the original Turn once.
    code, result = cli(*args)
    assert code == 0 and result["settlement_progress"]["state"] == "settled", result
    assert result["settlement_identity"] == plan["identity"]
    assert result["settlement_identity"]["turn_instance_id"] == TURN
    assert _spend_run_count(context["runtime"]) == 1

    code, replay = cli(*args)
    assert code == 0 and replay["idempotent_replay"], replay
    assert _spend_run_count(context["runtime"]) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_completed_lease_takeover_ignores_foreign_goal_instance_accounting(
    tmp_path, monkeypatch, capsys, provider,
):
    """Historical accounting events from another Goal instance (including the
    same Todo's writeback and spend) or another settlement identity must not
    suppress completed_lease_takeover or legacy writeback/spend receipts."""
    context = _fixture(tmp_path, monkeypatch, capsys, provider, source_profile=False)
    cli = context["cli"]
    code, completed = cli(
        "todo", "complete", "--goal-id", context["goal_id"],
        "--agent-id", OWNER, "--todo-id", context["todo"], "--turn-instance-id", TURN,
        "--claim-operation-id", context["current_claim"]["claim_operation_id"],
        "--evidence", "evidence:completed-cross-instance-check",
    )
    assert code == 0 and completed["ok"], completed

    before_readback = _readback(context)
    assert before_readback is not None and before_readback.identity.value is not None
    effect_id = before_readback.identity.value.effect_id
    log_path = rollout_event_log_path(context["runtime"], context["goal_id"])
    foreign_goal_ref = {
        "goal_id": context["goal_id"],
        "goal_instance_id": "ginst_11111111111111111111111111111111",
    }

    # Record historical accounting events from another Goal instance — both
    # another Todo and the exact same Todo's refresh_state / quota_spend /
    # todo_supersede — plus a same-instance event for another Todo/effect.
    append_rollout_event(
        log_path,
        build_rollout_event(
            goal_id=context["goal_id"],
            goal_ref=foreign_goal_ref,
            event_kind="refresh_state",
            agent_id=OWNER,
            todo_id="todo_foreign_instance_work",
            run_id=TURN,
            status="applied",
            summary="historical writeback from another Goal instance",
            details={"settlement_effect_id": effect_id},
        ),
    )
    foreign_same_todo_refresh = append_rollout_event(
        log_path,
        build_rollout_event(
            goal_id=context["goal_id"],
            goal_ref=foreign_goal_ref,
            event_kind="refresh_state",
            agent_id=OWNER,
            todo_id=context["todo"],
            run_id=TURN,
            status="applied",
            summary="historical same-Todo writeback from another Goal instance",
            details={"settlement_effect_id": effect_id},
        ),
    )
    foreign_same_todo_spend = append_rollout_event(
        log_path,
        build_rollout_event(
            goal_id=context["goal_id"],
            goal_ref=foreign_goal_ref,
            event_kind="quota_spend",
            agent_id=OWNER,
            todo_id=context["todo"],
            run_id=TURN,
            status="spent",
            summary="historical same-Todo spend from another Goal instance",
            details={"settlement_effect_id": effect_id},
        ),
    )
    append_rollout_event(
        log_path,
        build_rollout_event(
            goal_id=context["goal_id"],
            goal_ref=foreign_goal_ref,
            event_kind="todo_supersede",
            agent_id=OWNER,
            todo_id=context["todo"],
            run_id=TURN,
            status="done",
            summary="historical supersede from another Goal instance",
            details={"settlement_effect_id": effect_id},
        ),
    )
    append_rollout_event(
        log_path,
        build_rollout_event(
            goal_id=context["goal_id"],
            event_kind="refresh_state",
            agent_id=OWNER,
            todo_id="todo_other_same_instance",
            run_id=TURN,
            status="applied",
            summary="unrelated settlement effect in the same turn log",
            details={"settlement_effect_id": f"{context['goal_id']}:{OWNER}:todo_other_same_instance:{TURN}"},
        ),
    )

    cold_before_guard = _readback(context)
    assert cold_before_guard is not None
    assert cold_before_guard.replay_phase == "settlement_pending"
    assert cold_before_guard.writeback_event is None
    assert cold_before_guard.spend_event is None

    before_takeover_lines = _receipt_lines(context)
    code, decision = cli(*_guard_args(context))
    assert code == 0 and decision["ok"] is True, decision
    assert decision["heartbeat_receipt"]["status"] == "upgraded", decision["heartbeat_receipt"]
    assert decision["heartbeat_receipt"]["lease_takeover"]["current_lease_epoch"] == (
        context["current_lease"]["lease_epoch"]
    )
    after_takeover_lines = _receipt_lines(context)
    assert len(after_takeover_lines) == len(before_takeover_lines) + 1

    readback = _readback(context)
    assert readback is not None
    assert readback.heartbeat_receipt["details"]["settlement_receipt_revision"] == "completed_lease_takeover"
    assert readback.prepared_lease["prepared_lease_epoch"] == context["current_lease"]["lease_epoch"]

    # Replaying the guard stays idempotent.
    code, replayed_guard = cli(*_guard_args(context))
    assert code == 0 and replayed_guard["ok"] is True, replayed_guard
    assert replayed_guard["heartbeat_receipt"]["status"] == "replayed", replayed_guard["heartbeat_receipt"]
    assert _receipt_lines(context) == after_takeover_lines

    vision = _write_vision_patch(
        tmp_path,
        "vision-cross-instance.json",
        summary="Settle original Turn despite foreign Goal instance history.",
        reality="Foreign Goal instance history was ignored during takeover.",
        evidence="evidence:completed-cross-instance-check",
    )
    plan, args = _writeback_args_from_plan(decision, vision)
    code, settled = cli(*args)
    assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_identity"] == plan["identity"]
    assert _spend_run_count(context["runtime"]) == 1

    settled_readback = _readback(context)
    assert settled_readback is not None and settled_readback.replay_phase == "settled"
    assert settled_readback.writeback_event is not None
    assert settled_readback.writeback_event["event_id"] != foreign_same_todo_refresh["event_id"]
    assert "goal_ref" not in settled_readback.writeback_event
    assert settled_readback.spend_event is not None
    assert settled_readback.spend_event["event_id"] != foreign_same_todo_spend["event_id"]
    assert "goal_ref" not in settled_readback.spend_event
    events_after_settle = load_rollout_events(log_path)

    code, replay = cli(*args)
    assert code == 0 and replay["idempotent_replay"], replay
    assert _spend_run_count(context["runtime"]) == 1
    assert len(load_rollout_events(log_path)) == len(events_after_settle)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("replaced", [False, True])
def test_claim_required_reentry_cannot_upgrade_a_replaced_lease_via_completed_takeover(
    tmp_path, monkeypatch, capsys, provider, replaced,
):
    """Reentering the guard preserves the admitted claim epoch, even after completion."""
    context = _fixture(
        tmp_path, monkeypatch, capsys, provider, prepared=False, replace=replaced, source_profile=False,
    )
    cli = context["cli"]
    claimed = context["current_claim"]
    admitted_epoch = context["original_lease"]["lease_epoch"]
    assert (context["current_lease"]["lease_epoch"] != admitted_epoch) is replaced
    code, completed = cli(
        "todo", "complete", "--goal-id", context["goal_id"],
        "--agent-id", OWNER, "--todo-id", context["todo"], "--turn-instance-id", TURN,
        "--claim-operation-id", claimed["claim_operation_id"],
        "--evidence", "evidence:unprepared-turn-completion",
    )
    assert code == 0 and completed["ok"], completed

    before_lines = _receipt_lines(context)
    code, guard = cli(*_guard_args(context))
    assert code == 0 and guard["ok"] is True, guard
    assert _receipt_lines(context) == before_lines
    readback = _readback(context)
    assert readback is not None and readback.prepared_lease is None
    assert readback.claim_lease_epoch == admitted_epoch

    closeout = (
        "refresh-state", "--goal-id", context["goal_id"], "--agent-id", OWNER,
        "--todo-id", context["todo"], "--turn-instance-id", TURN,
        "--classification", "unprepared_completion", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--settle-turn", "--settlement-receipt",
        "--no-global-sync", "--suppress-external-sinks",
    )
    code, result = cli(*closeout)
    if not replaced:
        assert code == 0 and result["appended"] is True, result
        assert _spend_run_count(context["runtime"]) == 1
        code, replay = cli(*closeout)
        assert code == 0 and replay["appended"] is False, replay
        assert _spend_run_count(context["runtime"]) == 1
        return
    assert code == 1 and result["appended"] is False, result
    assert result["error_code"] == "refresh_task_lease_unavailable", result
    assert _spend_run_count(context["runtime"]) == 0

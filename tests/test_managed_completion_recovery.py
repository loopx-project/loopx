"""Periodic reviews settle on their original Turn, with or without a selected task."""

import json
import shlex
import subprocess
import sys
from dataclasses import replace

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_progress
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.capabilities.native_chat.turn_feedback import project_native_turn_feedback
from loopx.cli_commands import turn_settlement_probes as probes
from test_managed_progress_recovery import _check_recovered_view, _repair_failed_turn
from test_managed_replan_refresh import _due_review
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("automatic", [False, True])
def test_periodic_completion_recovers_only_missing_effects(steward, tmp_path, monkeypatch, provider, automatic):
    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    agent, goal = owner["agent_id"], owner["goal_id"]
    root = runtime.coordination_runtime_root
    scope = ("--goal-id", goal)

    def add_check(text):
        command = [sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]
        return cli(runtime, "todo", "add", *scope, "--role", "agent", "--text", text,
                   "--claimed-by", agent, "--action-kind", "validate",
                   "--validation-command-json", json.dumps(command), "--execute")["todo_id"]

    task = add_check("Verify the remaining readiness signal.")
    cli(runtime, "todo", "claim", *scope, "--todo-id", task, "--agent-id", agent, "--claimed-by", agent)
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    send = CodexAppServerAdapter.start_native_task_turn

    def answer(adapter, message, *args, **kwargs):
        reply = send(adapter, message, *args, **kwargs)
        opening, _ = json.JSONDecoder().raw_decode(message.split("Turn request:\n", 1)[1])
        route = opening["detail_ref"]["replan_action_packet"]["writeback"]
        packet = json.loads(subprocess.check_output(shlex.split(route), text=True))
        offer = packet["writeback_contract"]["periodic_review"]
        assert offer["options"] == [True, False]
        # The task passes, but continuing would leave the agent with no runnable work.
        vision = {
            "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "Verify the remaining readiness signals."},
            "periodic_review": {**{k: v for k, v in offer.items() if k != "options"}, "review": True},
            "stride_decision": packet["stride_control"]["minimal_example"],
            "path_delta": {"outcome": "continue", "prior_assumption": "The signal needs verification.",
                           "observed_reality": "The source was ready.", "retained": ["Check the next source."],
                           "evidence_refs": ["managed-source.txt"]},
        }
        result = json.loads(reply["message"])
        assert result["result_kind"] == "validated_completion", result
        result.update(path_delta_mode="unchanged", vision_unchanged_reason="", agent_vision_json=json.dumps(vision))
        return {**reply, "message": json.dumps(result)}

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)
    operation = "selected"
    if automatic:
        actor = service._request(sid, agent, "preview")["actor"]
        row = next(t for t in continuation.native_agent_todos(runtime, actor) if t["todo_id"] == task)
        operation = continuation.advancement_turn_id(row)
    pending, created = service.submit(sid, agent_id=agent, operation_id=operation, todo_id=task, _automatic=automatic)
    assert created
    turn = finish(runtime, pending)
    failed = turn["response"]["native_loopx"]
    assert failed.get("validation") and failed["validation"]["status"] == "passed", failed
    assert failed["result_kind"] == "writeback_failed"
    assert failed["error_code"] == "replan_empty_frontier_requires_actionable_transition"
    assert cli(runtime, "todo", "list", *scope, "--todo-id", task)["todo"]["status"] == "done"
    saved = capture.read_bytes()
    effect = failed["receipt"]["settlement_effect_id"]
    assert effect and failed["quota_slot_spend_count"] == 0
    events = root / "goals" / goal / "rollout-event-log.jsonl"

    def effects():
        return [
            (row["event_kind"], row["details"].get("settlement_effect_id"))
            for row in map(json.loads, events.read_text().splitlines())
            if row.get("todo_id") == task and row["event_kind"] in {"todo_complete", "refresh_state", "quota_spend"}
        ]

    def resume(code):
        return _repair_failed_turn(runtime.registry_path, root, turn["loopx_request"], failed, expected_code=code)

    assert effects() == [("todo_complete", effect)]
    assert resume(1)["error_code"] == failed["error_code"]
    assert effects() == [("todo_complete", effect)]

    def visible(original):
        messages = store.messages(sid)
        rows = project_native_turn_feedback(messages, sid, lambda *_: original, store=store, controller=runtime)
        return next(row for row in rows if row.get("message_id") == f"managed.{turn['turn_id']}.completed")

    assert not visible(turn).get("progress_recovered")
    successor = add_check("Verify the next independent readiness signal.")
    recovered = resume(0)
    assert recovered["status"] == "committed" and recovered["result_kind"] == "validated_completion"
    assert recovered["resume_turn_key"] == failed["resume_turn_key"]
    assert recovered["quota_slot_spend_count"] == 1
    assert recovered["receipt"]["settlement_effect_id"] == effect
    replay = resume(0)
    assert replay["replayed"] and not any(replay["effects"].values())
    assert effects() == [("todo_complete", effect), ("refresh_state", effect), ("quota_spend", effect)]
    assert cli(runtime, "todo", "list", *scope, "--todo-id", successor)["todo"]["status"] == "open"
    assert capture.read_bytes() == saved

    # A completed task is visible in history but must never reopen progress scheduling.
    assert not managed_progress.recovered_progress(store, turn, controller=runtime)
    request = turn["loopx_request"]
    for change in ({"todo_id": successor}, {"todo_id": None}, {"turn_instance_id": "unrelated"},
                   {"actor": {**request["actor"], "goal_instance_id": "unrelated"}}):
        assert not visible({**turn, "loopx_request": {**request, **change}}).get("progress_recovered")
    assert visible(turn)["progress_recovery_phase"] == "durable_writeback"
    read = probes.read_original_settlement
    for missing in ("completion_event", "writeback_run", "spend_run"):
        with monkeypatch.context() as patch:
            patch.setattr(probes, "read_original_settlement",
                          lambda field=missing, **kw: replace(read(**kw), **{field: None}))
            assert not visible(turn).get("progress_recovered")
    _check_recovered_view(store, runtime, turn, independent=True, answer="The synthetic readiness source is ready.")
    assert capture.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_independent_review_recovers_without_granting_work(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat import managed_route
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
    from test_managed_replan_refresh import _decision

    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    agent = owner["agent_id"]
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the follow-up.", "--claimed-by", agent, "--action-kind", "validate", "--execute")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    send = CodexAppServerAdapter.start_native_task_turn
    refresh = turn_run_once.refresh_state_run
    replies = []

    def answer(adapter, message, sink, policy, **kwargs):
        reply = send(adapter, message, sink, policy, **kwargs)
        assert policy["type"] == "readOnly"
        context, _ = json.JSONDecoder().raw_decode(message.split("Steward governance replan context (data):\n", 1)[1])
        decision = _decision(context)
        assert "todo_delta" not in json.loads(decision["agent_vision_json"])
        replies.append(decision["summary"])
        return {**reply, "message": json.dumps(decision)}

    def conflict(*args, **kwargs):
        if not kwargs.get("dry_run"):
            raise StaleCanonicalQuotaSourceError("another writer advanced the snapshot")
        return refresh(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)
        patch.setattr(turn_run_once, "refresh_state_run", conflict)
        turn = finish(runtime, continuation.advance_idle_session(service, actor))
    failure = turn["response"]["native_loopx"]
    assert failure["result_kind"] == "writeback_failed" and failure["quota_slot_spend_count"] == 0
    saved = capture.read_bytes()
    request = turn["loopx_request"]

    def visible(original):
        rows = project_native_turn_feedback(store.messages(sid), sid, lambda *_: original, store=store, controller=runtime)
        return next(row for row in rows if row.get("message_id") == f"managed.{turn['turn_id']}.completed")

    assert not visible(turn).get("progress_recovered")
    result = _repair_failed_turn(runtime.registry_path, runtime.coordination_runtime_root, request, failure)
    assert result["result_kind"] == "replan_required" and result["quota_slot_spend_count"] == 1
    assert result["receipt"]["settlement_effect_id"] == failure["receipt"]["settlement_effect_id"]
    assert visible(turn).get("progress_recovered") is True
    assert not managed_route._reviewed_work(runtime, actor, turn)
    assert not managed_progress.recovered_progress(store, turn, controller=runtime)
    assert not visible({**turn, "_automatic_continuation": False}).get("progress_recovered")
    other = {**request, "turn_instance_id": request["turn_instance_id"] + ".review.2"}
    sibling = {**turn, "loopx_request": other, "client_turn_id": turn["client_turn_id"] + ".review.2"}
    assert not visible(sibling).get("progress_recovered")
    altered = {**failure, "quota_slot_spend_count": 1}
    forged = {**turn, "response": {**turn["response"], "native_loopx": altered}}
    assert not visible(forged).get("progress_recovered")
    read = probes.read_original_settlement
    for missing in ("writeback_run", "spend_run"):
        with monkeypatch.context() as patch:
            patch.setattr(probes, "read_original_settlement",
                          lambda field=missing, **kw: replace(read(**kw), **{field: None}))
            assert not visible(turn).get("progress_recovered")
    summary, = replies
    _check_recovered_view(store, runtime, turn, independent=True, answer=summary)
    assert capture.read_bytes() == saved

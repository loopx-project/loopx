"""Re-evaluate automatic reviews on fresh evidence or a proven retryable host failure."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, steward_turn_execution
from loopx.capabilities.native_chat import managed_retry
from loopx.capabilities.native_chat.managed_retry import _journal_observation, next_replan_attempt
from loopx.capabilities.native_chat.steward_turn_context import _review_deferred
from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups
from loopx.configure_goal import configure_goal
from loopx.hosts.errors import CodexChatAgentError
from loopx.control_plane.runtime.time import parse_timestamp
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _decision(context):
    review = context["review"]
    overdue = review.get("current_agent_overdue_ready_deferred_todo_ids", [])
    evidence = review["recent_evidence"][0]["evidence_ref"]
    vision = {
        "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "Verify readiness and the outstanding follow-up."},
        "path_delta": {
            "schema_version": "goal_path_delta_v0", "outcome": "replan",
            "prior_assumption": "We can inspect readiness independently.",
            "observed_reality": "The source is ready and the second check remains open.",
            "retained": ["Validate the follow-up."], "evidence_refs": [evidence],
        },
        "stride_decision": context["writeback"]["stride_control"]["minimal_example"],
    }
    if overdue:
        vision["todo_delta"] = [f"retain:{item}" for item in overdue]
    return {
        "result_kind": "replan_required", "classification": "periodic_review",
        "summary": "Keep the second check after the readiness validation.",
        "next_action": "Check the follow-up in a fresh Turn.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "work_evidence": ["The first source was ready."], "validation_evidence": ["The readiness test passed."],
        "path_delta_mode": "material_replan", "agent_vision_json": json.dumps(vision),
    }


def test_only_complete_current_actor_obligations_are_projected():
    def project(ids, count, agent="runner"):
        return _review_deferred({"todo_backlog_hygiene": {
            "agent_id": agent, "counts_by_finding": {"current_agent_overdue_ready_deferred": count},
            "current_agent_overdue_ready_deferred_todo_ids": ids,
            "findings": [{"todo_id": "another-owner"}],
        }}, "runner")

    ids = [f"work-{index}" for index in range(9)]
    key = "current_agent_overdue_ready_deferred_todo_ids"
    assert project(ids[:8], 8)[key] == ids[:8]
    assert project(ids, 9)[key] == []
    assert project(ids[:1], 2)[key] == []
    assert project(ids[:1] * 2, 2)[key] == []
    assert project(ids, 9, "another") == {}
    assert project([], 0) == {}


def test_replan_hints_stay_with_the_original_member_and_obligation(monkeypatch):
    from loopx.capabilities.native_chat.steward_turn_context import governance_replan_context
    from loopx.cli_commands import quota_native_context

    actor = {"goal_id": "goal", "agent_id": "member"}
    host = SimpleNamespace(controller=SimpleNamespace(registry_path=None))
    packet = {"review": "quota replan-view --replan-stage review",
              "writeback": "quota replan-view --replan-stage writeback", "obligation_id": "review-1"}
    authority = {"replan_action_packet": packet,
                 "autonomous_replan_obligation": {"replan_context": {"context_id": "captured"}}}
    facts = {**actor, "ok": True, "obligation_id": "review-1", "context_id": "captured"}
    monkeypatch.setattr(quota_native_context, "read_replan_view", lambda args: dict(facts))

    assert set(governance_replan_context(host, actor, authority)) == {"review", "writeback"}
    for field in ("agent_id", "goal_id", "obligation_id", "context_id"):
        original = facts[field]
        facts[field] = "unrelated"
        assert governance_replan_context(host, actor, authority) == {}
        facts[field] = original
    # Keep member-specific hints even when the exact staged reader carries the history.
    pointer = "/autonomous_replan_obligation/replan_context"
    managed = {**actor, "schema_version": "loopx_managed_session_actor_v0"}
    entry = {"context_read": packet["review"]}
    detail = {"replan_action_packet": packet, "offloaded_pointers": [pointer]}
    authority["_model_input"] = {"detail_ref": detail, "task_context": {"autonomous_replan_obligation": entry}}
    facts.update(evidence=[{"evidence_ref": "one"}], decision_followthrough={"observations": ["one"]})
    projected = governance_replan_context(host, managed, authority)
    assert set(projected) == {"review"}
    assert projected["review"]["recent_evidence"] == facts["evidence"]
    assert "decision_followthrough" not in projected["review"]
    assert set(governance_replan_context(host, actor, authority)) == {"review", "writeback"}
    detail["offloaded_pointers"] = []
    assert set(governance_replan_context(host, managed, authority)) == {"review", "writeback"}
    detail["offloaded_pointers"] = [pointer]
    entry["context_read"] = "other"
    assert set(governance_replan_context(host, managed, authority)) == {"review", "writeback"}
    packet["writeback"] = packet["review"]
    assert set(governance_replan_context(host, actor, authority)) == {"review"}
    assert governance_replan_context(host, {**actor, "agent_id": " "}, authority) == {}


def _native_replan_guard(runtime, actor, session, packet):
    """Ask the native Quota entrypoint with the same host and workspace."""
    from loopx.capabilities.native_chat.steward_commands import native_command
    from loopx.capabilities.native_chat.steward_managed_mode import managed_session_host_for_session

    decision = native_command(
        runtime, ["quota", "should-run", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"],
                  "--context-delivery", "off", "--dry-run"],
        guard_workspace=Path(actor["workspace_path"]), guard_turn_host=managed_session_host_for_session(session),
    )
    assert decision["should_run"] and decision["effective_action"] == "autonomous_replan_required"
    assert decision["scheduler_hint"]["action"] == "run_now"
    native = decision["replan_action_packet"]
    assert native["obligation_id"] == packet["obligation_id"]
    assert native["stride_control"]["reference_context_id"] == packet["stride_control"]["reference_context_id"]
    return decision


def _native_replan_followup(runtime, actor, session, turn, packet):
    guard = _native_replan_guard(runtime, actor, session, packet)
    execution = turn["response"]["native_loopx"]
    proof = _journal_observation(runtime, actor, turn, execution, review=True)
    assert proof
    check = ScheduledTurnCheck(execution, review_observation=proof)
    return scheduled_turn_followups(guard, [check], actor=actor, obligation=packet["obligation_id"], wait_count=1)


def _assert_replan_boundaries(runtime, actor, done, previous, current):
    failed = done["response"]["native_loopx"]
    obligation = previous["replan_action_packet"]["obligation_id"]
    proof = _journal_observation(runtime, actor, done, failed, review=True)
    assert proof
    original = ScheduledTurnCheck(failed, review_observation=proof)

    def follow(snapshot, checks, **changes):
        identity = {"actor": actor, "obligation": obligation, "wait_count": 1}
        return scheduled_turn_followups(snapshot, checks, **{**identity, **changes})

    def change(**facts):
        return original._replace(review_observation={**proof, **facts})

    if failed["validation_stage"] == "host_result_contract":
        assert follow(previous, [original]) == [{"recheck_after_seconds": 60}]
        for invalid in (change(journal_host="other"), change(source="other"), change(has_result=True),
                        change(has_attempted_effect=True), change(settlement_matches=True)):
            assert follow(previous, [invalid]) == [{}]
    else:
        assert follow(previous, [original]) == [{}]
    assert follow(current, [original], obligation="different") == [{}]
    assert not any(follow(current, [original], actor={**actor, "agent_id": "different"}))
    assert follow(current, [original], wait_count=3) == [{"recheck_after_seconds": 240}]
    assert follow(current, [original], wait_count=25) == [{"recheck_after_seconds": 3600}]

    hook_mutated = original._replace(
        execution={
            **failed,
            "effects": {**failed["effects"], "state_written": True},
            "turn_start_capability_hook_dispatch": {
                "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
                "phase": "turn_start",
                "registered_count": 1,
                "invoked_count": 1,
                "results": [
                    {
                        "schema_version": "loopx_turn_start_capability_hook_result_v0",
                        "hook_id": "lark.turn_start_inbox_sync",
                        "capability_id": "lark-event-inbox",
                        "phase": "turn_start",
                        "status": "ok",
                        "local_private_state_mutated": True,
                    }
                ],
            },
        }
    )
    assert follow(current, [hook_mutated]) == [{"recheck_after_seconds": 0}]

    refused = [
        ScheduledTurnCheck(failed), change(automatic=False), change(cited="invented"),
        change(delivered="invented"), change(cited_obligation="different"), change(request_instance="other"),
        change(recovery={**proof["recovery"], "can_continue": False}),
        change(inspection={**proof["inspection"], "journal_consistent": False}),
        change(inspection={**proof["inspection"], "recorded_effects": {
            **proof["inspection"]["recorded_effects"], "state_written": True}}),
        hook_mutated._replace(review_observation={
            **proof,
            "inspection": {
                **proof["inspection"],
                "recorded_effects": {**proof["inspection"]["recorded_effects"], "state_written": True},
            },
        }),
        original._replace(execution={**failed, "effects": {**failed["effects"], "state_written": True}}),
        original._replace(execution={
            **failed,
            "effects": {**failed["effects"], "state_written": True},
            "turn_start_capability_hook_dispatch": {
                "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
                "phase": "turn_start",
                "registered_count": 1,
                "invoked_count": 1,
                "results": [{"hook_id": "noop", "local_private_state_mutated": False}],
            },
        }),
        original._replace(execution={
            **failed,
            "effects": {**failed["effects"], "state_written": True},
            "turn_start_capability_hook_dispatch": {
                "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
                "phase": "turn_start",
                "registered_count": 2,
                "invoked_count": 2,
                "results": [
                    {"hook_id": "mutated", "local_private_state_mutated": True},
                    {"hook_id": "unknown", "local_private_state_mutated": None},
                ],
            },
        }),
        original._replace(execution={
            **failed,
            "effects": {**failed["effects"], "state_written": True},
            "turn_start_capability_hook_dispatch": {
                "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
                "phase": "turn_start",
                "registered_count": 2,
                "invoked_count": 2,
                "results": [
                    {"hook_id": "unknown", "local_private_state_mutated": None},
                    {"hook_id": "mutated", "local_private_state_mutated": True},
                ],
            },
        }),
        change(delivered_obligation="other"), change(context="invented"),
        original._replace(execution={**failed, "quota_slot_spend_count": 1}),
        original._replace(execution={**failed, "effects": {**failed["effects"], "quota_spent": True}}),
        original._replace(execution={**failed, "replayed": True}),
    ]
    if failed["validation_stage"] == "host_result_contract":
        refused.extend([
            change(has_result=True), change(has_attempted_effect=True), change(completed_phases=[]),
            change(attempt=2), change(admission={"different": True}), change(validation={}),
            change(recovery={**proof["recovery"], "reinvoke_host": False}),
            change(task_validation={}), change(host_failure={}), change(host={}), change(settlement_matches=True),
            change(inspection={**proof["inspection"], "recorded_effects": {
                **proof["inspection"]["recorded_effects"], "host_invoked": None}}),
            original._replace(execution={**failed, "validation_stage": "task_postcondition"}),
            original._replace(execution={**failed, "validation": {}}),
        ])
        assert follow(current, refused) == [{}] * len(refused)
        return
    refused.append(change(validation={**failed["validation"], "recovery_kind": "repair_required"}))
    for change_to_validation in ({"status": "unavailable"}, {"recovery_kind": "repair_required"}, {"ok": True}):
        invalid = {**failed["validation"], **change_to_validation}
        refused.append(change(validation=invalid)._replace(execution={**failed, "validation": invalid}))
    assert follow(current, refused) == [{}] * len(refused)


def _due_review(steward, tmp_path, monkeypatch, provider):
    service, row, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    sid, agent = row["session_id"], owner["agent_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"],
                          execution_replan_after_turns=1, execute=True)["ok"]
    first, _ = service.submit(sid, agent_id=agent, operation_id="first", todo_id=task)
    assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
    return service, sid, owner, capture


@pytest.mark.parametrize("provider,case", [
    ("file", "repair"), ("sqlite", "repair"), ("sqlite", "switch"),
    ("sqlite", "inbox_actions"), ("file", "inbox_read"), ("sqlite", "inbox_read"),
    ("sqlite", "read_switch"), ("sqlite", "read_actions"),
])
def test_automatic_replan_corrects_only_the_public_result(steward, tmp_path, monkeypatch, provider, case):
    from loopx.capabilities.native_chat import managed_inbox_read
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, *_ = steward
    service, sid, owner, _ = _due_review(steward, tmp_path, monkeypatch, provider)
    agent = owner["agent_id"]
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the follow-up.", "--claimed-by", agent, "--action-kind", "validate", "--execute")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    confirmations, calls, good = [], [], {}
    private_fields = {"inbox_read": "private-read", "inbox_actions": [{"request_id": "private-offer"}]}

    def offer(*, receiver, **kwargs):
        receiver.items["private-offer"] = {}
        receiver.read_confirmation = "private-read"
        receiver.confirm_read = lambda: confirmations.append(True)
        return ""

    send = CodexAppServerAdapter.start_native_task_turn

    def answer(adapter, message, sink, policy, **kwargs):
        reply = send(adapter, message, sink, policy, **kwargs)
        calls.append(policy["type"])
        if len(calls) == 1:
            prompt = message.split("Steward governance replan context (data):\n", 1)[1]
            context, _ = json.JSONDecoder().raw_decode(prompt)
            good.update(_decision(context))
            vision = json.loads(good["agent_vision_json"])
            vision["stride_decision"]["explore_review"] = {
                "revision": "a" * 62, "disposition": "deferred", "considered_refs": [], "reason": "Check later."}
            result = {**good, "agent_vision_json": json.dumps(vision)}
            if case in ("inbox_read", "read_actions", "read_switch"):
                result["inbox_read"] = private_fields["inbox_read"]
            if case in ("inbox_actions", "read_actions"):
                result["inbox_actions"] = private_fields["inbox_actions"]
        else:
            assert "explore_review" in message
            result = {**good, **private_fields}
            if case in ("inbox_read", "read_switch"):
                result["inbox_read"] = "not-the-original-read"
            if case in ("switch", "read_switch"):
                result["result_kind"] = "wait"
        return {**reply, "message": json.dumps(result)}

    monkeypatch.setattr(managed_inbox_read, "managed_inbox_read", offer)
    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)
    pending = continuation.advance_idle_session(service, actor)
    done = finish(runtime, pending)
    native = done["response"]["native_loopx"]
    assert calls == ["workspaceWrite"] + ([] if case in ("inbox_actions", "read_actions") else ["readOnly"])
    assert confirmations == ([True] if case == "inbox_read" else [])
    assert "receiver_followthrough" not in native
    if case not in ("repair", "inbox_read"):
        assert native["validation_stage"] == "host_result_contract"
        assert native["quota_slot_spend_count"] == 0
    else:
        assert native["status"] == "committed" and native["result_kind"] == "replan_required"
        assert native["quota_slot_spend_count"] == 1
        assert store.turn_for_client(sid, pending["client_turn_id"])["turn_id"] == done["turn_id"]
        guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
        assert guard["effective_action"] == "normal_run"


def _review_prompt(capture):
    starts = [c["params"] for c in map(json.loads, capture.read_bytes().splitlines()) if c["method"] == "turn/start"]
    assert starts[-1]["sandboxPolicy"]["type"] == "workspaceWrite"
    return starts[-1]["input"][0]["text"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["timeout", "invalid", "recover"])
def test_unchanged_review_exhausts_host_retry_without_new_input(steward, tmp_path, monkeypatch, provider, mode):
    from loopx.chat.agent_protocol import CodexChatTimeoutError

    store, runtime, *_ = steward
    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    if mode == "recover":
        cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
            "--text", "Verify the retained task.", "--claimed-by", owner["agent_id"], "--action-kind", "validate", "--execute")
    service.configure_continuation(sid, agent_id=owner["agent_id"], continue_goal=True)
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]
    calls = 0
    finalize = steward_turn_execution._finalize_candidate_and_build_result

    def respond(host, **kwargs):
        nonlocal calls
        calls += 1
        if mode == "timeout":
            raise CodexChatTimeoutError("Lost the review response", error_code="response_timeout", gate=None)

        prompt = _review_prompt(capture).split("Steward governance replan context (data):\n", 1)[1]
        reply = _decision(json.JSONDecoder().raw_decode(prompt)[0])
        if mode == "invalid" or calls == 1:
            vision = json.loads(reply["agent_vision_json"])
            vision["path_delta"]["outcome"] = "continue"
            reply["agent_vision_json"] = json.dumps(vision)
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(reply)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", respond)
    first = finish(runtime, continuation.advance_idle_session(service, actor))
    due = int(parse_timestamp(first["completed_at"]).timestamp() * 1000) + 60_000
    monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: (due - 1) * 1_000_000))
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: due * 1_000_000))
    retry = continuation.advance_idle_session(service, actor)
    assert retry and retry["client_turn_id"] == first["client_turn_id"] + ".review.1"
    second = finish(runtime, retry)
    assert store.load_turn(sid, first["turn_id"])["response"] == first["response"]
    if mode == "recover":
        settled = second["response"]["native_loopx"]
        assert settled["status"] == "committed" and settled["quota_slot_spend_count"] == 1 and calls == 2
    for turn in ([first] if mode == "recover" else [first, second]):
        result = turn["response"]["native_loopx"]
        assert result["quota_slot_spend_count"] == 0
        if mode == "timeout":
            assert result["host_failure"]["kind"] == "executor_timeout"
        else:
            assert result["validation_stage"] == "host_result_contract"
    if mode == "recover":
        return
    monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: (due + 7_200_000) * 1_000_000))
    assert continuation.advance_idle_session(service, actor) is None
    assert calls == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("reject_again,timeout", [(False, False), (True, False), (False, True)])
def test_new_inbox_revision_reopens_rejected_periodic_review_once(
    steward, tmp_path, monkeypatch, provider, reject_again, timeout,
):
    from loopx.chat.agent_protocol import CodexChatTimeoutError
    from tests.capabilities.test_managed_turn_operator_inbox import _deliver
    from loopx.control_plane.quota.live_decision_turn_reads import pending_delegation_revision, review_delegations

    store, runtime, *_ = steward
    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    agent = owner["agent_id"]
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the retained work.", "--action-kind", "validate", "--claimed-by", agent, "--execute")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    def current():
        return continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]

    finalize = steward_turn_execution._finalize_candidate_and_build_result
    calls = []

    def answer(host, **kwargs):
        text = _review_prompt(capture)
        prompt = text.split("Steward governance replan context (data):\n", 1)[1]
        context, _ = json.JSONDecoder().raw_decode(prompt)
        reply = _decision(context)
        calls.append(context["review"]["context_id"])
        if timeout and len(calls) == 1:
            raise CodexChatTimeoutError("Lost the first review response", error_code="response_timeout", gate=None)
        if len(calls) == 1 or reject_again:
            vision = json.loads(reply["agent_vision_json"])
            vision["path_delta"]["outcome"] = "continue"
            reply["agent_vision_json"] = json.dumps(vision)
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(reply)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)
    before = current()
    failed = finish(runtime, continuation.advance_idle_session(service, actor))
    original = failed["response"]["native_loopx"]
    assert original["quota_slot_spend_count"] == 0
    if timeout:
        assert original["host_failure"]["kind"] == "executor_timeout"
    else:
        assert original["validation_stage"] == "host_result_contract"
    assert continuation.advance_idle_session(service, actor) is None
    incoming = _deliver(runtime, actor)
    fresh = current()
    packet = fresh["replan_action_packet"]
    assert packet["stride_control"] == before["replan_action_packet"]["stride_control"]
    assert pending_delegation_revision(fresh, agent) == incoming["request_id"] + ":1"
    proof = _journal_observation(runtime, actor, failed, original, review=True)
    assert proof and proof["pending_delegation"] is None
    check = ScheduledTurnCheck(original, review_observation=proof)

    def follow(candidate):
        return scheduled_turn_followups(fresh, [candidate], actor=actor, obligation=packet["obligation_id"], wait_count=1)

    assert follow(check) == [{"recheck_after_seconds": 0}]
    unchanged = check._replace(review_observation={**proof, "pending_delegation": incoming["request_id"] + ":1"})
    assert follow(unchanged) == [{"recheck_after_seconds": 60}]
    uncertain = {**original, "effects": {**original["effects"], "quota_spent": None}}
    assert follow(check._replace(execution=uncertain)) == [{}]
    assert next_replan_attempt(service, {**actor, "agent_id": "other"}, fresh,
                               packet["obligation_id"], now_ms=2**53) == (None, None)
    retry = continuation.advance_idle_session(service, actor)
    assert retry["client_turn_id"] == failed["client_turn_id"] + ".review.1"
    result = finish(runtime, retry)["response"]["native_loopx"]
    if reject_again:
        assert result["validation_stage"] == "host_result_contract" and result["quota_slot_spend_count"] == 0
        assert continuation.advance_idle_session(service, actor) is None
    else:
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
        assert current()["effective_action"] == "normal_run"
    assert calls == [packet["stride_control"]["reference_context_id"]] * 2
    assert store.load_turn(sid, failed["turn_id"])["response"]["native_loopx"] == original
    assert next_replan_attempt(service, actor, fresh, packet["obligation_id"], now_ms=2**53) == (None, None)
    if reject_again:
        from loopx.control_plane.collaboration.peers import request

        # A second independent request must survive the previous refusal in
        # either storage order without replacing the ordinary planning hint.
        second = request(runtime.coordination_runtime_root, runtime.registry_path, actor["goal_id"], "peer",
                         agent, "another-review", {
                             "schema_version": "collaboration_brief_v0", "purpose": "Verify the next artifact",
                             "context": "Inspect the independent report", "constraints": [], "inputs": [],
                             "acceptance": ["Verify the report"], "return_requirement": "Return the findings",
                         })
        assert second["request_id"] != incoming["request_id"]
        updated = current()
        revisions = review_delegations(updated, agent)
        assert isinstance(revisions, list) and set(revisions) == {r["request_id"] + ":1" for r in (incoming, second)}
        assert pending_delegation_revision(updated, agent) == revisions[0]
        assert review_delegations(updated, "other") is None
        assert updated["replan_action_packet"]["stride_control"] == packet["stride_control"]
        completed = parse_timestamp(store.load_turn(sid, retry["turn_id"])["completed_at"])
        due = int((completed.timestamp() + 120) * 1000)
        assert next_replan_attempt(service, actor, updated, packet["obligation_id"], now_ms=due - 1) == (None, due)
        candidate, delay = next_replan_attempt(service, actor, updated, packet["obligation_id"], now_ms=due)
        assert candidate == failed["client_turn_id"].removeprefix("managed.") + ".review.2" and delay is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("auth,contract,first_refusal", [
    (False, False, None), (True, False, None), (False, True, None), ("resume", False, None),
    (False, True, "auth"), (False, False, "auth"), (False, True, "stale"), (False, True, "lock-resume"),
])
def test_automatic_review_refreshes_changed_evidence_once(
    steward, tmp_path, monkeypatch, provider, auth, contract, first_refusal,
):
    store, runtime, *_ = steward
    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    agent = owner["agent_id"]

    def add(text, *args):
        return cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
                   "--text", text, "--action-kind", "validate", "--claimed-by", agent, *args, "--execute")

    registry = json.loads(runtime.registry_path.read_text())
    goal = next(item for item in registry["goals"] if item["id"] == owner["goal_id"])
    goal["coordination"]["registered_agents"].append("other-reviewer")
    runtime.registry_path.write_text(json.dumps(registry))
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "This review belongs to a different agent.", "--action-kind", "validate",
        "--claimed-by", "other-reviewer", "--execute")
    followup = add("Check the follow-up.")["todo_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    def current():
        return continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]

    guard = current()
    previous = guard["replan_action_packet"]
    finalize = steward_turn_execution._finalize_candidate_and_build_result
    calls = []

    def change_basis():
        add("Recheck an overdue dependency.", "--status", "deferred", "--resume-when", "resume_at:2000-01-01T00:00:00Z")

    defer_change = contract and first_refusal is None

    def answer(host, **kwargs):
        assert kwargs["governance_work"]
        text = _review_prompt(capture)
        if not calls:
            # The model must not have to retrieve the complete interaction or
            # replan obligation to discover its required work sources.
            opening, _ = json.JSONDecoder().raw_decode(text.split("Turn request:\n", 1)[1])
            channel = opening["task_context"]["interaction_contract"]["agent_channel"]
            assert channel["work_context"]["sources"]
            assert isinstance(channel["required_reads"], list)
            reads = opening["detail_ref"]["replan_action_packet"]
            assert "--replan-stage review" in reads["review"]
            assert "--replan-stage writeback" in reads["writeback"]
            assert "before reading detail_ref.replan_action_packet.writeback" in text
            assert "writeback before deciding" not in text
        prompt = text.split("Steward governance replan context (data):\n", 1)[1]
        context, _ = json.JSONDecoder().raw_decode(prompt)
        calls.append(context)
        response = _decision(context)
        if len(calls) == 1:
            if contract:
                # Reject before a typed host result exists. The admitted plan
                # remains the only evidence of which Quota basis was delivered.
                vision = json.loads(response["agent_vision_json"])
                vision["path_delta"]["outcome"] = "continue"
                response["agent_vision_json"] = json.dumps(vision)
            if not defer_change:
                change_basis()
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(response)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)

    def refuse_auth(code="model_auth_unavailable"):
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_ensure_adapter_locked", Mock(side_effect=CodexChatAgentError(
                "Adapter unavailable", error_code=code, gate=None)))
            with pytest.raises(CodexChatAgentError):
                continuation.advance_idle_session(service, actor)

    base = "managed." + managed_retry.replan_operation(previous["obligation_id"])
    suffix = ""
    if first_refusal:
        # The first actual review runs on the one allowed startup retry.
        if first_refusal in ("stale", "lock-resume"):
            from loopx.cli_commands import turn as turn_cli
            from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

            code = "lock_acquire_timeout" if first_refusal == "lock-resume" else StaleCanonicalQuotaSourceError.code

            def refuse_before_host(*args, print_payload, **kwargs):
                print_payload({
                    "schema_version": "loopx_turn_execution_v0", "mode": "run_once", "ok": False,
                    "error_code": code, "effects_scope": "current_invocation",
                    "effects": {"host_invoked": False, "state_written": False, "quota_spent": False,
                                "scheduler_acknowledged": False},
                })
                return 1

            with monkeypatch.context() as patch:
                patch.setattr(turn_cli, "handle_turn_command", refuse_before_host)
                refused = finish(runtime, continuation.advance_idle_session(service, actor))
            assert refused["response"]["native_loopx"]["error_code"] == code
            suffix = ".precommit-retry"
        else:
            refuse_auth()
            suffix = ".admission-retry"
        assert continuation.advance_idle_session(service, actor) is None
        assert not calls
        monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
    if first_refusal == "lock-resume":
        refuse_auth("resume_failed")
        failed = store.turn_for_client(sid, base + suffix)
        due = int(parse_timestamp(failed["completed_at"]).timestamp() * 1000) + 60_000
        snapshot = current()

        def check(at):
            return next_replan_attempt(service, actor, snapshot, previous["obligation_id"], now_ms=at)

        suffix = ".quota-retry.1"
        assert check(due - 1) == (None, due)
        assert check(due) == (base.removeprefix("managed.") + suffix, None)
        with monkeypatch.context() as patch:
            patch.setattr(store, "recovery_events", lambda *a, **kw: [])
            assert check(due) == (None, None)
        monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: due * 1_000_000))
        # A numbered attempt may connect to Chat but still lose its Quota
        # snapshot before any executor dispatch. Preserve the same review.
        code = StaleCanonicalQuotaSourceError.code
        with monkeypatch.context() as patch:
            patch.setattr(turn_cli, "handle_turn_command", refuse_before_host)
            refused = finish(runtime, continuation.advance_idle_session(service, actor))
        assert refused["client_turn_id"] == base + suffix
        assert refused["response"]["native_loopx"]["error_code"] == code
        assert not calls
        due = int(parse_timestamp(refused["completed_at"]).timestamp() * 1000) + 120_000
        suffix = ".quota-retry.2"
        assert check(due - 1) == (None, due)
        assert check(due) == (base.removeprefix("managed.") + suffix, None)
        with monkeypatch.context() as patch:
            patch.setattr(store, "recovery_events", lambda *a, **kw: [])
            assert check(due) == (None, None)

    pending = continuation.advance_idle_session(service, actor)
    assert pending and pending["client_turn_id"] == base + suffix
    done = finish(runtime, pending)
    failure = done["response"]["native_loopx"]
    assert failure["result_kind"] == "validation_failed" and failure["quota_slot_spend_count"] == 0
    if contract:
        assert failure["validation_stage"] == "host_result_contract" and failure.get("validation") is None
    else:
        assert failure["validation"]["recovery_kind"] == "replan_required"
    before = capture.stat().st_size
    end = int(parse_timestamp(done["completed_at"]).timestamp() * 1000)
    if first_refusal:
        # A surviving retry proves its missing parent is not a fresh attempt.
        parent = store.turn_for_client(sid, base)
        path = store._turn_path(sid, parent["turn_id"])
        assert tmp_path.resolve() in path.resolve().parents
        original = path.read_bytes()
        path.unlink()
        try:
            assert next_replan_attempt(service, actor, current(), previous["obligation_id"],
                                       now_ms=end + 7_200_000) == (None, None)
            assert capture.stat().st_size == before
        finally:
            path.write_bytes(original)
    if defer_change:
        # The same basis waits for a bounded retry. Fresh evidence can still wake it now.
        assert _native_replan_followup(runtime, actor, store.load_session(sid), done, previous) == [
            {"recheck_after_seconds": 60}]
        assert next_replan_attempt(service, actor, current(), previous["obligation_id"],
                                   now_ms=end) == (None, end + 60_000)
        assert continuation.advance_idle_session(service, actor) is None
        assert capture.stat().st_size == before
        change_basis()
    snapshot = current()
    fresh = snapshot["replan_action_packet"]
    assert fresh["obligation_id"] == previous["obligation_id"]
    assert fresh["stride_control"]["reference_context_id"] != previous["stride_control"]["reference_context_id"]
    _assert_replan_boundaries(runtime, actor, done, guard, snapshot)
    expected_attempt = base + ".review.1"
    assert _native_replan_followup(runtime, actor, store.load_session(sid), done, fresh) == [
        {"recheck_after_seconds": 0}]
    assert next_replan_attempt(service, actor, snapshot, fresh["obligation_id"], now_ms=end) == (
        expected_attempt.removeprefix("managed."), None)
    assert capture.stat().st_size == before
    if auth == "resume":
        # Losing the adapter twice must not consume another review or reset the delay.
        rejected = []
        for ordinal in (1, 2):
            refuse_auth("resume_failed")
            refused = store.turn_for_client(sid, expected_attempt)
            rejected.append(refused)
            assert refused["started_at"] is None and capture.stat().st_size == before
            due = int(parse_timestamp(refused["completed_at"]).timestamp() * 1000) + ordinal * 60_000
            expected_attempt = f"{base}.review.1.quota-retry.{ordinal}"

            def check(at):
                return next_replan_attempt(service, actor, snapshot, fresh["obligation_id"], now_ms=at)

            assert next_replan_attempt(service, actor, {**snapshot, "replan_action_packet": {}},
                                       fresh["obligation_id"], now_ms=due) == (None, None)
            assert check(due - 1) == (None, due)
            assert check(due) == (expected_attempt.removeprefix("managed."), None)
            with monkeypatch.context() as patch:
                patch.setattr(store, "recovery_events", lambda *a, **kw: [])
                assert check(due) == (None, None)
            monkeypatch.setattr(continuation, "time", SimpleNamespace(time_ns=lambda: due * 1_000_000))
        # A surviving retry with a missing parent is never a new dispatch.
        path = store._turn_path(sid, rejected[0]["turn_id"])
        saved = path.read_bytes()
        path.unlink()
        try:
            assert check(due) == (None, None)
        finally:
            path.write_bytes(saved)
    elif auth:
        refuse_auth()
        refused = store.turn_for_client(sid, expected_attempt)
        assert refused["status"] == "failed" and refused["started_at"] is None
        assert refused["response"] is None and capture.stat().st_size == before
        assert continuation.advance_idle_session(service, actor) is None
        monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
        check = managed_retry.recovery_probe(service, actor, obligation=fresh["obligation_id"])
        operation = expected_attempt.removeprefix("managed.")
        assert check(operation, refused)
        assert not check(operation, {k: v for k, v in refused.items() if k != "_automatic_continuation"})
        expected_attempt += ".admission-retry"
    retry = continuation.advance_idle_session(service, actor)
    assert retry and retry["client_turn_id"] == expected_attempt
    reviewed = finish(runtime, retry)
    result = reviewed["response"]["native_loopx"]
    assert result["result_kind"] == "replan_required" and result["status"] == "committed"
    assert result["quota_slot_spend_count"] == 1
    # A quiet wait, failed review or unlinked description must never become
    # a new budget. Exercise the real journal, original writeback and spend.
    from loopx.capabilities.native_chat import managed_route

    captured = {}
    from loopx.control_plane.turn_driver import loop_controller

    qualify = loop_controller.reviewed_work

    def inspect(execution, writeback, **binding):
        captured.update(execution=execution, writeback=writeback, **binding)
        return qualify(**captured)

    monkeypatch.setattr(loop_controller, "reviewed_work", inspect)
    expected = set(calls[1]["review"]["current_agent_overdue_ready_deferred_todo_ids"])
    assert managed_route._reviewed_work(runtime, actor, reviewed) == expected
    assert not managed_route._reviewed_work(runtime, actor, done)
    assert not managed_route._reviewed_work(runtime, actor, {**reviewed, "_automatic_continuation": False})
    assert not managed_route._reviewed_work(runtime, {**actor, "agent_id": "other"}, reviewed)
    assert not managed_route._reviewed_work(runtime, actor, reviewed, target="todo_other")
    assert not qualify(**{**captured, "context": "another"})
    assert not qualify(**{**captured, "turn_instance_id": "another"})
    for facts in ({"replayed": True}, {"quota_slot_spend_count": 0}, {"quota_slot_spend_count": True}):
        assert not qualify(**{**captured, "execution": {**result, **facts}})
    row = captured["writeback"]
    vision, ack = row["agent_vision"], row["autonomous_replan_ack"]
    for change in (
        {"agent_vision": {**vision, "todo_delta": ["Retain the previous work."]}},
        {"agent_vision": {**vision, "path_delta": {**vision["path_delta"], "outcome": "no_change"}}},
        {"agent_vision": {**vision, "path_delta": {**vision["path_delta"], "evidence_refs": []}}},
        {"autonomous_replan_ack": {**ack, "recorded": False}},
        {"autonomous_replan_ack": {**ack, "delta_contract": {"accepted_without_delta": True}}},
        {"replan_obligation_id": "another"},
    ):
        assert not qualify(**{**captured, "writeback": {**row, **change}})
    assert len(calls) == 2
    assert calls[0]["review"]["context_id"] == previous["stride_control"]["reference_context_id"]
    for context in calls:
        assert [row["todo_id"] for row in context["open_agent_todos"]] == [followup]
    assert calls[1]["review"]["context_id"] == fresh["stride_control"]["reference_context_id"]
    assert len(calls[1]["review"]["current_agent_overdue_ready_deferred_todo_ids"]) == 1
    repeated = store.turn_for_client(sid, pending["client_turn_id"])
    assert repeated["response"]["native_loopx"]["receipt"] == failure["receipt"]
    assert next_replan_attempt(service, actor, snapshot, fresh["obligation_id"], now_ms=end + 7_200_000) == (None, None)
    assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[before:].splitlines()) == 1


def _native_replan_debit(runtime, actor, identity):
    from tests.control_plane.test_quota_settlement_cli import _run_generated_cli

    def projected(command):
        code, result = _run_generated_cli(command, registry_path=runtime.registry_path)
        assert code == 0 and result["ok"], result
        return result

    wake = cli(runtime, "quota", "should-run", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"],
               "--codex-app", "--context-delivery", "off", "--turn-instance-id", "probe-next-wake")
    recovery = wake["unsettled_host_turn_recovery"]
    assert recovery["repair"] == "resume_prior_turn" and recovery["binding_kind"] == "autonomous_replan"
    assert recovery["missing_receipts"] == ["quota_spend_receipt"]
    channel = wake["interaction_contract"]["cli_channel"]
    assert not channel["spend_allowed_now"] and not channel["spend_after_validation"]
    guard = channel["next_cli_actions"][1]
    assert "--todo-id" not in shlex.split(guard)
    pending = projected(guard)
    assert pending["heartbeat_receipt"]["settlement_identity"] == identity
    assert not pending.get("selected_todo") and not pending["normal_delivery_allowed"]
    owed = pending["settlement_owed"]
    assert owed["kind"] == "quota_spend" and owed["effect_id"] == identity["effect_id"]
    assert projected(owed["command"])["appended"] is True
    assert projected(owed["command"])["appended"] is False
    assert projected(guard)["effective_action"] == "heartbeat_settled_skip"


def _resume_index_conflict(service, actor, replanned, root, attempts, monkeypatch, *, interrupt_scheduler, native):
    failure = replanned["response"]["native_loopx"]
    from loopx.capabilities.native_chat import managed_progress
    assert failure["error_code"] == "index_digest_conflict"
    path = managed_progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=failure["resume_turn_key"])
    req = replanned["loopx_request"]
    facts = managed_progress._settlement_facts(service, replanned, failure, root)
    assert facts["pending_spend"] and facts["writeback_confirmed"]
    assert attempts == [facts["identity"]["effect_id"] + "#quota_spend"] * 2
    for invalid in ({"obligation": "another"}, {"pending_spend": False}, {"original_receipt": False},
                    {"attempt": {"status": "prepared"}}, {"writeback_confirmed": False},
                    {"failure": {**facts["failure"], "replayed": True}}):
        assert not service.admit(req, progress_settlement={**facts, **invalid})["resume_progress"]
    if native:
        _native_replan_debit(service.controller, actor, facts["identity"])
        after = managed_progress._settlement_facts(service, replanned, failure, root)
        admission = service.admit(req, progress_settlement=after)
        assert admission["resume_progress"] and not admission.get("retry_spend")
        for invalid in ({"settled": False}, {"pending_spend": True}, {"original_receipt": False},
                        {"spend_run": {**after["spend_run"], "effect_ref": "other#quota_spend"}}):
            assert not service.admit(req, progress_settlement={**after, **invalid})["resume_progress"]

        def forbid_spend(*args, **kwargs):
            pytest.fail("confirmation must not invoke the spend provider")

        from loopx.cli_commands import turn_run_once
        monkeypatch.setattr(turn_run_once, "spend_quota_slot", forbid_spend)
    if interrupt_scheduler:
        from test_managed_progress_recovery import _interrupt_scheduler
        _interrupt_scheduler(service, actor, monkeypatch)
        after = managed_progress._settlement_facts(service, replanned, failure, root)
        assert after["inspection"]["recovery_decision"]["resume_from"] == "scheduler_apply"
        assert not service.admit(req, progress_settlement={**after, "settled": False})["resume_progress"]
    assert continuation.advance_idle_session(service, actor) is None
    repaired = managed_progress.load_turn_journal(path)
    assert not managed_progress.settle_idle_progress(service, actor)
    assert repaired["host_attempt_count"] == 1
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [row for row in map(json.loads, index.read_text().splitlines())
            if row.get("settlement_identity") == facts["identity"]]
    assert len(rows) == 2 and rows[-1]["effect_ref"] == attempts[0]
    return repaired


@pytest.mark.parametrize("provider,legacy,interrupt", [
    ("file", False, "mutation"), ("sqlite", False, "mutation"),
    ("file", False, "lock"), ("sqlite", False, "lock"),
    ("file", False, "native-index"), ("sqlite", False, "native-index"),
    ("file", False, "index"), ("sqlite", False, "index"),
    ("file", True, False), ("sqlite", False, False), ("file", True, True), ("sqlite", False, True),
    ("file", False, "lost"), ("sqlite", True, "lost"),
    ("file", False, "portfolio"), ("sqlite", False, "portfolio"),
])
def test_managed_progress_follows_only_quota_replan_cadence(
    steward, tmp_path, monkeypatch, provider, legacy, interrupt,
):
    """Keep the Todo across periodic replans and wait on gaps after a cold restart."""
    from loopx.capabilities.native_chat.steward_commands import native_goal_source
    from loopx.capabilities.native_chat import managed_route

    from test_managed_progress_recovery import _managed_progress, _repair_failed_turn

    service, sid, owner, task, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    agent = owner["agent_id"]
    if interrupt == "portfolio":
        from test_managed_displaced_progress import _add_sibling, _select_task
        _add_sibling(runtime, owner)
        _select_task(monkeypatch, task)
    eighth = 8
    cadence = {"execution_replan_after_todos": 5} if legacy else {"execution_replan_after_turns": 6}
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"], **cadence, execute=True)["ok"]
    actor = service._request(sid, agent, "preview")["actor"]
    finalize = steward_turn_execution._finalize_candidate_and_build_result
    replans = []
    prior_plans = []
    completed = 0

    def answer(host, **kwargs):
        nonlocal completed
        if not kwargs["governance_work"]:
            completed += 1
            progress = json.loads(kwargs["response"]["message"])
            progress["next_action"] = "Wait for the same review."
            progress["work_evidence"] = [f"Fixed sample {completed} in the source reader."]
            progress["validation_evidence"] = [f"Replayed variant {completed}."]
            if not legacy and completed == eighth:
                progress["delivery_outcome"] = "primary_goal_outcome"
            progress.update(vision_unchanged_reason="", agent_vision_json=json.dumps({
                "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
                "vision_patch": {"acceptance_summary": f"Validate readiness group {len(replans) + 1}."},
                "path_delta": {
                    "schema_version": "goal_path_delta_v0", "outcome": "continue",
                    "prior_assumption": "The file needs validation.", "observed_reality": "The file is ready.",
                    "retained": ["Check the outstanding source."], "evidence_refs": ["managed-source.txt"],
                },
            }))
            return finalize(host, **{**kwargs, "response": {"message": json.dumps(progress)}})
        starts = [c["params"] for c in map(json.loads, capture.read_bytes().splitlines()) if c["method"] == "turn/start"]
        context, _ = json.JSONDecoder().raw_decode(starts[-1]["input"][0]["text"].split(
            "Steward governance replan context (data):\n", 1)[1])
        prior_plans.append(context.get("current_agent_vision"))
        window = context["review"]["triggers"][0]
        assert window.get("single_todo_id") == task and window["run_count"] == 6, window
        review = context["review"]
        examples = review["work_comparison"]["examples"]
        assert [item["todo_id"] for item in examples] == [task] * 6
        assert len({item["evidence_ref"] for item in examples}) == 6
        assert "{evidence_ref}" in review["evidence_read_action_template"]
        replans.append(review)
        reply = _decision(context)
        vision = json.loads(reply["agent_vision_json"])
        vision["vision_patch"]["acceptance_summary"] = f"Validate readiness group {len(replans) + 1}."
        vision["todo_delta"] = [f"retain:{task}"]
        reply["agent_vision_json"] = json.dumps(vision)
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(reply)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)

    def step(kind):
        pending = continuation.advance_idle_session(service, actor)
        assert pending, continuation.continuation_status(runtime, store.load_session(sid))
        done = finish(runtime, pending)
        assert done["status"] == "completed", done.get("error")
        result = done["response"]["native_loopx"]
        assert result["result_kind"] == kind and result["status"] == "committed", result
        assert result["quota_slot_spend_count"] == 1
        return done

    original = step("validated_progress")["client_turn_id"]
    for index in range(1, 6):
        assert step("validated_progress")["client_turn_id"] == f"{original}.progress.{index}"

    def preview():
        return continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]

    first = preview()
    assert first["effective_action"] == "autonomous_replan_required"
    attached = cli(runtime, "quota", "should-run", "--goal-id", owner["goal_id"],
                   "--agent-id", agent, "--dry-run", "--context-delivery", "off")
    window = attached["autonomous_replan_obligation"]["triggers"][0]
    assert window.get("single_todo_id") == task and window["run_count"] == 6, window
    store._advancement_discovery = None
    assert preview()["replan_action_packet"]["obligation_id"] == first["replan_action_packet"]["obligation_id"]

    from loopx import quota
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    # The first snapshot becomes stale after validation. With a second
    # rejection the original operator retry must still recover the replan.
    attempts = []
    perform = turn_run_once.refresh_state_run if legacy else quota.build_quota_slot_preview

    def conflict(*args, **kwargs):
        if not kwargs.get("dry_run"):
            attempts.append(kwargs.get("turn_instance_id"))
            if interrupt or len(attempts) == 1:
                raise StaleCanonicalQuotaSourceError("another writer advanced the snapshot")
        return perform(*args, **kwargs)

    from loopx.control_plane.quota import spend_commit
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    commit = spend_commit.effect_runtime_result

    contention = interrupt in ("lock", "mutation")

    def lose_reply(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if interrupt == "mutation":
            from loopx.control_plane.effect_runtime import EffectRuntimeLockTimeout
            raise EffectRuntimeLockTimeout("busy", diagnostic_code="mutation_lock_timeout")
        if interrupt == "lock":
            from loopx.file_lock import LockAcquireTimeoutError
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")
        if request.get("operation") == "verify_committed":
            raise OSError("probe unavailable")
        commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    def index_conflict(preview, status, **kwargs):
        attempts.append(preview["effect_ref"])
        with monkeypatch.context() as patch:
            patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", record)
            peer = cli(runtime, "quota", "spend-slot", "--execute", "--source", "controller",
                       "--goal-id", actor["goal_id"], "--agent-id", agent)
            assert peer["appended"]
        return record(preview, status, **kwargs)

    with monkeypatch.context() as patch:
        if interrupt in ("index", "native-index"):
            from loopx.control_plane.quota import slot_accounting
            record = slot_accounting.record_quota_slot_spend_from_preview
            patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", index_conflict)
        elif contention or interrupt == "lost":
            patch.setattr(spend_commit, "effect_runtime_result", lose_reply)
        elif interrupt == "portfolio":
            pass
        elif legacy:
            patch.setattr(turn_run_once, "refresh_state_run", conflict)
        else:
            patch.setattr(quota, "build_quota_slot_preview", conflict)
        replanned = finish(runtime, continuation.advance_idle_session(service, actor))
    if not contention and interrupt not in ("lost", "portfolio", "index", "native-index"):
        assert attempts == [replanned["loopx_request"]["turn_instance_id"]] * 2
    if interrupt and interrupt != "portfolio":
        failure = replanned["response"]["native_loopx"]
        if contention or interrupt == "lost":
            assert "receipt" not in failure and failure["journal_observation"]["journal_status"] == "in_progress"
        else:
            assert failure["result_kind"] == ("writeback_failed" if legacy else "quota_spend_failed"), failure
        assert not managed_route._reviewed_work(runtime, actor, replanned)
        saved = capture.read_bytes()
        registry, root = native_goal_source(runtime, actor["goal_id"])
        if contention:
            from loopx.capabilities.native_chat import managed_progress
            assert failure["error_code"] == ("mutation_lock_timeout" if interrupt == "mutation" else "lock_acquire_timeout")
            req = replanned["loopx_request"]
            facts = managed_progress._settlement_facts(service, replanned, failure, root)
            assert facts["writeback_confirmed"] and facts["pending_spend"]
            for invalid in ({"obligation": "foreign"}, {"pending_spend": False}, {"writeback_confirmed": False},
                            {"attempt": {**facts["attempt"], "effect_ref": "other#quota_spend"}},
                            {"failure": {**facts["failure"], "error_code": "runtime_error"}}):
                assert not service.admit(req, progress_settlement={**facts, **invalid})["resume_progress"]
            if interrupt == "mutation":
                for extra in ({"scheduler": {}}, {"effects": {**failure["effects"], "quota_spent": True}}):
                    changed = {**facts, "failure": {**facts["failure"], **extra}}
                    assert not service.admit(req, progress_settlement=changed)["resume_progress"]
            if provider == "sqlite":
                _native_replan_debit(runtime, actor, facts["identity"])
            assert managed_progress.settle_idle_progress(service, actor)
            assert not managed_progress.settle_idle_progress(service, actor)
            path = managed_progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=failure["resume_turn_key"])
            repaired = managed_progress.load_turn_journal(path)
            assert repaired["host_attempt_count"] == 1
            index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
            rows = [row for row in map(json.loads, index.read_text().splitlines())
                    if row.get("settlement_identity") == facts["identity"]]
            assert len(rows) == 2 and rows[-1]["effect_ref"] == facts["attempt"]["effect_ref"]
        elif interrupt in ("index", "native-index"):
            with monkeypatch.context() as patch:
                repaired = _resume_index_conflict(
                    service, actor, replanned, root, attempts, patch,
                    interrupt_scheduler=provider == "sqlite", native=interrupt == "native-index",
                )
        else:
            repaired = _repair_failed_turn(registry, root, replanned["loopx_request"], failure)
        assert repaired["status"] == "committed" and repaired["result_kind"] == "replan_required"
        assert store.load_turn(sid, replanned["turn_id"]) == replanned and capture.read_bytes() == saved
        for change in ({"replayed": True}, {"effects": {}}, {"quota_slot_spend_count": 1},
                       {"receipt": {**failure.get("receipt", {}), "settlement_effect_id": "other"}}):
            altered = {**replanned, "response": {"native_loopx": {**failure, **change}}}
            assert not managed_route._reviewed_work(runtime, actor, altered)
        store._advancement_discovery = None
    else:
        result = replanned["response"]["native_loopx"]
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1, result
    assert managed_route._reviewed_work(runtime, actor, replanned) == {task}
    assert prior_plans[0]["vision_patch"]["acceptance_summary"] == "Validate readiness group 1."
    assert len(replans) == 1 and any(t.get("run_count") == 6 for t in replans[0]["triggers"])
    # Check the delivered input outside the host so failures cannot turn into host refusals.
    latest, earlier, *middle = replans[0]["work_comparison"]["examples"]
    assert {x["agent_report"]["work_evidence"][0] for x in middle} == {
        f"Fixed sample {n} in the source reader." for n in range(2, 6)
    }
    assert latest["agent_report"] == {"work_evidence": ["Fixed sample 6 in the source reader."],
                                      "validation_evidence": ["Replayed variant 6."]}
    assert earlier["agent_report"]["work_evidence"] == ["Fixed sample 1 in the source reader."]
    assert preview()["effective_action"] == "normal_run"
    assert step("validated_progress")["client_turn_id"] == f"{original}.progress.6"
    if interrupt == "portfolio":
        from loopx import quota
        from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
        from loopx.capabilities.native_chat import managed_progress

        preview_slot = quota.build_quota_slot_preview

        def stale_slot(*args, **kwargs):
            if not kwargs.get("dry_run"):
                raise StaleCanonicalQuotaSourceError("Concurrent work changed the snapshot.")
            return preview_slot(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(quota, "build_quota_slot_preview", stale_slot)
            last = finish(runtime, continuation.advance_idle_session(service, actor))
        assert last["client_turn_id"] == f"{original}.progress.{eighth - 1}"
        failed = last["response"]["native_loopx"]
        assert failed["agent_selection"]["todo_id"] == task and failed["result_kind"] == "quota_spend_failed"
        saved = capture.read_bytes()
        registry, root = native_goal_source(runtime, actor["goal_id"])
        _repair_failed_turn(registry, root, last["loopx_request"], failed)
        assert managed_progress.settle_idle_progress(service, actor)
        assert capture.read_bytes() == saved
    else:
        assert step("validated_progress")["client_turn_id"] == f"{original}.progress.7"
    # Discard discovery caches. Repeated previews must not synthesize an
    # early replan, dispatch a model or fork a fresh revision at eight.
    store._advancement_discovery = None
    saved = capture.read_bytes()
    assert preview()["effective_action"] == preview()["effective_action"] == "normal_run"
    assert capture.read_bytes() == saved
    ninth = step("validated_progress")
    assert ninth["client_turn_id"] == f"{original}.progress.8"
    assert len(replans) == 1 and completed == 9
    assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[len(saved):].splitlines()) == 1

    if interrupt and interrupt != "portfolio":
        return
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.chat.store import ChatSessionStore

    for ordinal in (9, 10, 11):
        assert step("validated_progress")["client_turn_id"] == f"{original}.progress.{ordinal}"
    step("replan_required")
    assert len(replans) == 2 and completed == 12
    newest = replans[1]["work_comparison"]["examples"][0]
    assert newest["agent_report"]["work_evidence"] == ["Fixed sample 12 in the source reader."]
    assert step("validated_progress")["client_turn_id"] == f"{original}.progress.12"

    # Only the chat copy is missing. Keep the execution journal and later
    # settlements intact, including the second periodic replan.
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    _, root = native_goal_source(runtime, actor["goal_id"])
    key = ninth["response"]["native_loopx"]["receipt"]["turn_key"]
    journal = turn_journal_path(root, goal_id=actor["goal_id"], turn_key=key)
    assert journal.is_file()
    journals = {entry: entry.read_bytes() for entry in journal.parent.glob("*.json")}
    path = store._turn_path(sid, ninth["turn_id"])
    assert tmp_path.resolve() in path.resolve().parents
    original_bytes = path.read_bytes()
    path.unlink()
    remaining = set(path.parent.glob("*.json"))
    saved = capture.read_bytes()
    try:
        for _ in range(2):
            cold = ChatSessionStore(store.root.parent, startup_maintenance=False)
            with monkeypatch.context() as patch:
                patch.setattr(runtime, "store", cold)
                writes = Mock(wraps=turn_run_once.refresh_state_run)
                spends = Mock(wraps=spend_commit.effect_runtime_result)
                patch.setattr(turn_run_once, "refresh_state_run", writes)
                patch.setattr(spend_commit, "effect_runtime_result", spends)
                assert continuation.advance_idle_session(ManagedSessionTurn(runtime), actor) is None
                writes.assert_not_called()
                assert not any(call.args[0] == "quota.spend.commit" and call.args[1].get("execute")
                               for call in spends.call_args_list)
            assert {entry: entry.read_bytes() for entry in journal.parent.glob("*.json")} == journals
            assert set(path.parent.glob("*.json")) == remaining
            assert capture.read_bytes() == saved
    finally:
        path.write_bytes(original_bytes)

    # Restoring that exact receipt permits the actual next operation once.
    store._advancement_discovery = None
    assert step("validated_progress")["client_turn_id"] == f"{original}.progress.13"
    assert completed == 14 and len(replans) == 2
    assert sum(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[len(saved):].splitlines()) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("review,check", [
    (False, "command"), (True, "command"), (True, "progress"), (True, "goal"),
    (True, "reject"), (True, "downgrade"),
])
def test_selected_managed_work_can_answer_cadence_in_place(steward, tmp_path, monkeypatch, provider, review, check):
    import subprocess
    import sys

    service, sid, owner, capture = _due_review(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    agent = owner["agent_id"]
    from test_native_steward_turn_host import configure_native_goal_check

    actor = service._request(sid, agent, "preview")["actor"]
    command = [sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]
    task = cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Check the remaining readiness source.", "--claimed-by", agent, "--action-kind", "validate",
        *(["--validation-command-json", json.dumps(command)] if check == "command" else []), "--execute")["todo_id"]
    if check in ("goal", "reject"):
        configure_native_goal_check(runtime, actor, task, Path(actor["workspace_path"]) / "managed-source.txt",
                                    reject=check == "reject")
    # Preclaim before preview. The actual launch still needs its own current proof.
    cli(runtime, "todo", "claim", "--goal-id", owner["goal_id"], "--todo-id", task,
        "--agent-id", agent, "--claimed-by", agent)
    preview = continuation._bound_continuation_decision(
        runtime, actor=actor, session=store.load_session(sid), todo_id=task,
        turn_instance_id="preview", allowed_reply_routes=[])
    assert preview and preview["effective_action"] == "normal_run"
    assert preview["normal_delivery_allowed"]
    assert preview["execution_preparation"]["state"] == "ready"
    assert preview["execution_preparation"]["todo_id"] == task
    if check == "downgrade":
        store.handoff_managed_session(store.load_session(sid), {"managed_permission_mode": "read_only"},
                                      before_publish=lambda: None)
    before = capture.stat().st_size
    finalize = steward_turn_execution._finalize_candidate_and_build_result

    def answer(host, **kwargs):
        assert not kwargs["governance_work"]
        starts = [c["params"] for c in map(json.loads, capture.read_bytes()[before:].splitlines())
                  if c["method"] == "turn/start"]
        text = starts[-1]["input"][0]["text"]
        opening, _ = json.JSONDecoder().raw_decode(text.split("Turn request:\n", 1)[1])
        route = opening["detail_ref"]["replan_action_packet"]["writeback"]
        packet = json.loads(subprocess.check_output(shlex.split(route), text=True))
        offer = packet["writeback_contract"]["periodic_review"]
        assert offer["options"] == [True, False]
        result = json.loads(kwargs["response"]["message"])
        vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
            "vision_patch": {"acceptance_summary": "Check the remaining readiness signals."},
            "todo_delta": ["retain:" + task],
            "periodic_review": {**{k: v for k, v in offer.items() if k != "options"}, "review": review},
            "path_delta": {"outcome": "continue", "prior_assumption": "The signal needs verification.",
                "observed_reality": "The source was ready.", "retained": ["Verify remaining signals."],
                "evidence_refs": ["managed-source.txt"]}}
        if review:
            vision["stride_decision"] = packet["stride_control"]["minimal_example"]
        result["validation_evidence"] = ["Checked the readiness signal in managed-source.txt."]
        result.update(result_kind="validated_progress", path_delta_mode="unchanged", vision_unchanged_reason="", agent_vision_json=json.dumps(vision))
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(result)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)
    pending, created = service.submit(sid, agent_id=agent, operation_id="selected", todo_id=task)
    assert created
    done = finish(runtime, pending)
    native = done["response"]["native_loopx"]
    if check in ("reject", "downgrade"):
        assert native["result_kind"] == ("wait" if check == "downgrade" else "validation_failed")
        assert not native["effects"]["state_written"] and not native["effects"]["quota_spent"]
        if check == "downgrade":
            start, = [json.loads(line)["params"] for line in capture.read_bytes()[before:].splitlines()
                      if json.loads(line)["method"] == "turn/start"]
            assert start["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
        assert cli(runtime, "todo", "list", "--goal-id", owner["goal_id"], "--todo-id", task)["todo"]["status"] == "open"
        return
    assert native["result_kind"] == "validated_progress" and native["status"] == "committed", native
    assert native["quota_slot_spend_count"] == 1
    assert not any(row["kind"] == "native_loopx.replan_result" for row in store.events_after(sid, pending["turn_id"], None))
    assert sum(json.loads(row)["method"] == "turn/start" for row in capture.read_bytes()[before:].splitlines()) == 1
    index = runtime.coordination_runtime_root / "goals" / owner["goal_id"] / "runs" / "index.jsonl"
    work, = [row for row in map(json.loads, index.read_text().splitlines())
             if row.get("todo_id") == task and row.get("autonomous_replan_ack")]
    assert work["autonomous_replan_ack"]["semantic_delta"]["periodic_review"]["review"] is review
    assert native["receipt"]["lineage"]["todo_id"] == task
    replay, created = service.submit(sid, agent_id=agent, operation_id="selected", todo_id=task)
    assert not created and replay["turn_id"] == pending["turn_id"]
    assert sum(json.loads(row)["method"] == "turn/start" for row in capture.read_bytes()[before:].splitlines()) == 1

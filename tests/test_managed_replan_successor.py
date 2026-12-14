"""Successor staging must not rewrite the evidence used to authorize the replan."""
import json

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, steward_turn_execution
from loopx.cli_commands import turn_run_once, turn_todo_writeback
from loopx.configure_goal import configure_goal
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture
from test_managed_replan_refresh import _decision

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("concurrent,empty", [(False, False), (True, False), (False, True)])
def test_successor_excludes_only_its_own_staging_from_review(steward, tmp_path, monkeypatch, provider, concurrent, empty):
    service, row, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    sid, agent = row["session_id"], owner["agent_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=owner["goal_id"],
                          execution_replan_after_turns=1, execute=True)["ok"]
    first, _ = service.submit(sid, agent_id=agent, operation_id="first", todo_id=task)
    assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
    if not empty:
        cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
            "--text", "Continue the existing check.", "--action-kind", "validate", "--claimed-by", agent, "--execute")
    cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--text", "Review endangered dependency.", "--action-kind", "validate", "--claimed-by", agent,
        "--status", "deferred", "--resume-when", "resume_at:2000-01-01T00:00:00Z", "--execute")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    if concurrent:
        materialize = turn_run_once.materialize_replan_successor_before_refresh

        def interleave(*args, **kwargs):
            staged, failure = materialize(*args, **kwargs)
            assert staged and not failure
            cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
                "--text", "Revisit a separate dependency.", "--action-kind", "validate", "--claimed-by", agent,
                "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z", "--execute")
            return staged, failure

        monkeypatch.setattr(turn_run_once, "materialize_replan_successor_before_refresh", interleave)
    finalize = steward_turn_execution._finalize_candidate_and_build_result

    def answer(host, **kwargs):
        starts = [c["params"] for c in map(json.loads, capture.read_bytes().splitlines()) if c["method"] == "turn/start"]
        prompt = starts[-1]["input"][0]["text"].split("Steward governance replan context (data):\n", 1)[1]
        context, _ = json.JSONDecoder().raw_decode(prompt)
        result = _decision(context)
        result["replan_successor_json"] = json.dumps({
            "schema_version": "turn_replan_successor_v0", "mode": "create_successor",
            "text": "Verify the new evidence.", "priority": "P1", "action_kind": "validate",
            "target_key": "follow-up-verification",
        })
        return finalize(host, **{**kwargs, "response": {"message": json.dumps(result)}})

    monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", answer)
    pending = continuation.advance_idle_session(service, actor)
    settled = finish(runtime, pending)
    outcome = settled["response"]["native_loopx"]
    todos = cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]
    successor, = [t for t in todos if t.get("target_key") == "follow-up-verification"]
    assert successor["claimed_by"] == agent
    if concurrent:
        assert outcome.get("error_code") == "stride_review_basis_mismatch"
        assert outcome["result_kind"] == "writeback_failed"
        assert not outcome["effects"]["quota_spent"] and not outcome["effects"]["state_written"]
        assert successor["status"] == "deferred"
    else:
        assert outcome["status"] == "committed"
        assert outcome["quota_slot_spend_count"] == 1
        assert successor["status"] == "open"


def test_create_preview_keeps_independent_semantic_refusals():
    from types import SimpleNamespace

    def refused(reason, required):
        return SimpleNamespace(semantic_delta={"reason_code": reason, "required_any_of": required},
                               obligation={"resolution_mode": "todo_lifecycle_settlement"})

    allowed = ["new_runnable_successor"]
    empty = "replan_empty_frontier_requires_actionable_transition"
    assert turn_todo_writeback._is_missing_dry_run_successor_rejection(refused(empty, allowed))
    for problem in (refused("stride_review_basis_mismatch", allowed),
                    refused("progress_observation_replayed", allowed),
                    refused(empty, ["new_concrete_blocker"]), refused(empty, None)):
        assert not turn_todo_writeback._is_missing_dry_run_successor_rejection(problem)

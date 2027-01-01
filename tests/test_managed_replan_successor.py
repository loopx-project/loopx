"""Successor staging must not rewrite the evidence used to authorize the replan."""
import json
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, steward_turn_execution
from loopx.capabilities.native_chat.managed_retry import _journal_observation, next_replan_attempt
from loopx.cli_commands import turn_run_once, turn_todo_writeback
from loopx.configure_goal import configure_goal
from loopx.control_plane.runtime.time import parse_timestamp
from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture
from test_managed_replan_refresh import _decision, _native_replan_followup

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
            # Only a new finding changes the review basis. A healthy future wait changes totals alone.
            cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
                "--text", "Revisit a separate dependency.", "--action-kind", "validate", "--claimed-by", agent,
                "--status", "deferred", "--resume-when", "resume_at:2001-01-01T00:00:00Z", "--execute")
            return staged, failure

        monkeypatch.setattr(turn_run_once, "materialize_replan_successor_before_refresh", interleave)
    finalize = steward_turn_execution._finalize_candidate_and_build_result

    reviews = []

    def answer(host, **kwargs):
        starts = [c["params"] for c in map(json.loads, capture.read_bytes().splitlines()) if c["method"] == "turn/start"]
        prompt = starts[-1]["input"][0]["text"].split("Steward governance replan context (data):\n", 1)[1]
        context, _ = json.JSONDecoder().raw_decode(prompt)
        result = _decision(context)
        reviews.append(context["review"]["context_id"])
        if len(reviews) > 1:
            return finalize(host, **{**kwargs, "response": {"message": json.dumps(result)}})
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
        monkeypatch.setattr(turn_run_once, "materialize_replan_successor_before_refresh", materialize)
        end = int(parse_timestamp(settled["completed_at"]).timestamp() * 1000)
        snapshot = continuation.check_continuation(service, actor, (), session=steward[0].load_session(sid))[1]
        obligation = snapshot["replan_action_packet"]["obligation_id"]
        _assert_rejected_writeback(runtime, actor, settled, snapshot, obligation)
        assert _native_replan_followup(runtime, actor, steward[0].load_session(sid), settled,
                                       snapshot["replan_action_packet"]) == [{"recheck_after_seconds": 0}]
        assert next_replan_attempt(service, actor, snapshot, obligation, now_ms=end) == (
            pending["client_turn_id"].removeprefix("managed.") + ".review.1", None)
        _pause_before_review_dispatch(service, actor, capture, monkeypatch)
        retry = continuation.advance_idle_session(service, actor)
        assert retry and retry["client_turn_id"] == pending["client_turn_id"] + ".review.1"
        reviewed = finish(runtime, retry)["response"]["native_loopx"]
        assert reviewed["status"] == "committed" and reviewed["quota_slot_spend_count"] == 1
        assert next_replan_attempt(service, actor, snapshot, obligation, now_ms=end + 7_200_000) == (None, None)
        assert len(reviews) == 2 and reviews[0] != reviews[1]
        rows = cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]
        assert [(t["todo_id"], t["status"]) for t in rows if t.get("target_key") == "follow-up-verification"] == [
            (successor["todo_id"], "deferred")
        ]
    else:
        assert outcome["status"] == "committed"
        assert outcome["quota_slot_spend_count"] == 1
        assert successor["status"] == "open"


def _pause_before_review_dispatch(service, actor, capture, monkeypatch):
    """A pause after Quota selected the retry must preserve the review slot."""
    from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors

    sid, agent = actor["session_id"], actor["agent_id"]
    runtime = service.controller
    submit = type(service).submit
    before = capture.read_bytes()
    attempts = []

    def interleave(worker, session_id, **kwargs):
        if session_id == sid and kwargs.get("_automatic"):
            attempts.append(kwargs["operation_id"])
            service.configure_continuation(sid, agent_id=agent, continue_goal=False)
        return submit(worker, session_id, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(service), "submit", interleave)
        assert not pump_managed_session_monitors(runtime)
    assert len(attempts) == 1 and attempts[0].endswith(".review.1")
    assert capture.read_bytes() == before
    row = service.store.load_session(sid)
    assert row["continue_goal"] is False
    assert continuation.continuation_status(runtime, row)["state"] == "paused"
    assert "failure.continuation.session." + sid not in runtime._steward_monitor_failure_state
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)


def _assert_rejected_writeback(runtime, actor, settled, snapshot, obligation):
    execution = settled["response"]["native_loopx"]
    proof = _journal_observation(runtime, actor, settled, execution, review=True)
    assert _journal_observation(runtime, actor, settled, {**execution, "settlement_result": None}, review=True) is None
    original = ScheduledTurnCheck(execution, review_observation=proof)
    settlement = execution["settlement_result"]
    refused = [
        original._replace(execution={**execution, **change}) for change in (
            {"error_code": "other"}, {"replayed": True}, {"quota_slot_spend_count": 1},
            {"settlement_result": None}, {"effects": {**execution["effects"], "state_written": True}},
        )
    ]
    refused.extend(original._replace(review_observation={**proof, **change}) for change in (
        {"automatic": False}, {"cited": "unrelated"}, {"settlement_matches": False},
        {"recovery": {**proof["recovery"], "reinvoke_host": True}},
        {"context": snapshot["replan_action_packet"]["stride_control"]["reference_context_id"]},
    ))
    for change in ({"receipts": []}, {"receipts": settlement["receipts"] * 2},
                   {"failure": {"kind": "unknown", "step_kind": "durable_writeback"}}):
        altered = {**settlement, **change}
        refused.append(ScheduledTurnCheck({**execution, "settlement_result": altered},
                                          review_observation=proof))
    checks = scheduled_turn_followups(snapshot, [original, *refused], actor=actor, obligation=obligation, wait_count=1)
    assert checks == [{"recheck_after_seconds": 0}] + [{}] * len(refused)


def test_create_preview_keeps_independent_semantic_refusals():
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("phase", ["writeback", "publication"])
@pytest.mark.parametrize("field, replacement", [
    ("target_key", "substituted"), ("task_repository", "git:github.com/acme/widgets"),
])
def test_changed_successor_cannot_inherit_review_or_publication(tmp_path, monkeypatch, provider, phase, field, replacement):
    import test_loopx_turn_replan_successor as scenario
    from loopx.control_plane.turn_driver.replan_successor_publication import reconcile_settled_replan_successors

    project, root, registry = scenario._write_live_fixture(tmp_path, provider=provider)
    workspace = project / "separate-checkout"
    workspace.mkdir()
    scenario._complete_initial_todo(monkeypatch, root, registry, workspace)
    scenario._patch_codex_cli_host(monkeypatch, scenario._staged_successor_responder)
    prefix = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json"]
    goal, agent = "loopx-turn-fixture", "codex-fixture"
    step = "refresh_state_run" if phase == "writeback" else "publish_settled_replan_successor"
    original = getattr(turn_run_once, step)
    changed = []

    def current():
        return next(row for row in scenario._list_fixture_todos(registry, root)[1]["todos"]
                    if row.get("target_key") in ("followup-step", "substituted"))

    def substitute(**kwargs):
        if not changed and (phase == "publication" or kwargs.get("staged_replan_successor_todo_id")):
            row = current()
            assert row["status"] == "deferred"
            code, update = scenario._cli_json([*prefix, "todo", "update", "--goal-id", goal, "--agent-id", agent,
                "--role", "agent", "--todo-id", row["todo_id"],
                "--" + field.replace("_", "-"), replacement, "--reason", "A different task was proposed."])
            assert code == 0 and update["ok"]
            assert current()[field] == replacement
            changed.append(row["todo_id"])
        return original(**kwargs)

    monkeypatch.setattr(turn_run_once, step, substitute)
    _, result = scenario._cli_json([*prefix, "turn", "run-once", "--host", "codex-cli",
        "--goal-id", goal, "--agent-id", agent, "--project", str(workspace),
        "--turn-instance-id", "changed-output", "--no-global-sync", "--execute"])
    assert changed == [current()["todo_id"]]
    if phase == "writeback":
        assert result.get("quota_slot_spend_count", 0) == 0
        assert result.get("status") != "committed"
    else:
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    reconcile_settled_replan_successors(registry_path=registry, runtime_root=root,
        runtime_root_arg=str(root), goal_id=goal, agent_id=agent)
    assert current()["status"] == "deferred" and current()[field] == replacement

@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_claim_recovery_keeps_pending_publication_receipt(tmp_path, monkeypatch, provider):
    import test_loopx_turn_replan_successor as scenario
    from loopx.control_plane.turn_driver.replan_successor_publication import reconcile_settled_replan_successors

    project, root, registry = scenario._write_live_fixture(tmp_path, provider=provider)
    workspace = project / "separate-checkout"
    workspace.mkdir()
    scenario._complete_initial_todo(monkeypatch, root, registry, workspace)
    calls = {"host": 0}
    staged, _ = scenario._trigger_before_publish_exit(monkeypatch=monkeypatch, registry=registry, runtime=root,
        host_project=workspace, turn_instance_id="recover-claim", calls=calls)
    goal, agent = "loopx-turn-fixture", "codex-fixture"
    for change, expected in [(["--clear-claim"], []), (["--claimed-by", agent], [staged])]:
        code, result = scenario._cli_json(["--registry", str(registry), "--runtime-root", str(root),
            "--format", "json", "todo", "update", "--goal-id", goal, "--agent-id", agent, "--role", "agent",
            "--todo-id", staged, "--reason", "Recheck the original assignment.", *change])
        assert code == 0 and result["ok"]
        assert reconcile_settled_replan_successors(registry_path=registry, runtime_root=root,
            runtime_root_arg=str(root), goal_id=goal, agent_id=agent) == expected
    scenario._assert_successor_published(registry, root, staged)
    assert calls == {"host": 1}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("has_competing_open", [False, True])
def test_managed_continuation_reopens_due_deferred_successor_e2e(
    steward, tmp_path, monkeypatch, provider, has_competing_open,
):
    import sys

    service, row, owner, open_p1_task, _, _capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    sid, agent = row["session_id"], owner["agent_id"]
    vision_file = tmp_path / f"baseline-vision-{provider}-{has_competing_open}.json"
    vision_file.write_text(
        json.dumps({
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "vision_patch_proposed",
            "vision_patch": {
                "acceptance_summary": "Keep scheduled verification lane ready and verify completion.",
            },
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": "continue",
                "prior_assumption": "Scheduled verification runs once due.",
                "observed_reality": "Baseline vision established for managed continuation.",
                "retained": ["Scheduled verification lane"],
                "evidence_refs": ["evidence:baseline-vision"],
            },
        }),
        encoding="utf-8",
    )
    seeded = cli(
        runtime, "refresh-state", "--goal-id", owner["goal_id"], "--agent-id", agent,
        "--classification", "baseline", "--agent-vision-json", str(vision_file), "--no-global-sync",
    )
    assert seeded["ok"] is True
    if not has_competing_open:
        parked = cli(
            runtime, "todo", "update", "--goal-id", owner["goal_id"], "--todo-id", open_p1_task,
            "--agent-id", agent, "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z",
            "--reason", "Wait for scheduled follow-up.",
        )
        assert parked["ok"] is True
    added = cli(
        runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--priority", "P0", "--text", "Deliver scheduled verification summary.",
        "--action-kind", "validate", "--claimed-by", agent,
        "--status", "deferred", "--resume-when", "resume_at:2000-01-01T00:00:00Z",
        "--target-key", "scheduled-deferred-e2e",
        "--continuation-policy", "same_agent_non_delivery",
        "--validation-command-json", json.dumps([sys.executable, "-c", "print('ok')"]),
    )
    assert added["ok"] is True
    due_todo_id = added["todo"]["todo_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    # Preview must stay read-only while surfacing successor_replan_required as eligible.
    continuation.check_continuation(service, actor, (), session=service.store.load_session(sid), enrolling=True)
    preview_status = continuation.continuation_status(service.controller, {"session_id": sid})
    assert preview_status["state"] == "eligible"
    assert preview_status["action"] == "successor_replan_required"
    before_todos = {item["todo_id"]: item for item in cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]}
    assert before_todos[due_todo_id]["status"] == "deferred"

    # Idle continuation must reopen the due P0 deferred Todo and immediately dispatch it.
    pending = continuation.advance_idle_session(service, actor)
    assert pending is not None
    loopx_request = pending.get("loopx_request") or {}
    after_todos = {item["todo_id"]: item for item in cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]}
    assert after_todos[due_todo_id]["status"] == "open"
    assert not after_todos[due_todo_id].get("resume_when")
    if has_competing_open:
        assert due_todo_id in (loopx_request.get("advancement_choices") or {})
        finish(runtime, pending)
    else:
        assert loopx_request.get("todo_id") == due_todo_id
        assert after_todos[open_p1_task]["status"] == "deferred"
        settled = finish(runtime, pending)
        assert settled["response"]["native_loopx"]["status"] == "committed", settled["response"]["native_loopx"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("has_competing_open", [False, True])
def test_managed_continuation_preserves_newer_deferral_when_reopen_races_e2e(
    steward, tmp_path, monkeypatch, provider, has_competing_open,
):
    """Concurrent reopen + re-deferral to a future resume_at must reject stale reopen atomically."""
    import sys

    service, row, owner, open_p1_task, _, _capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    sid, agent = row["session_id"], owner["agent_id"]
    if not has_competing_open:
        parked = cli(
            runtime, "todo", "update", "--goal-id", owner["goal_id"], "--todo-id", open_p1_task,
            "--agent-id", agent, "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z",
            "--reason", "Wait for scheduled follow-up.",
        )
        assert parked["ok"] is True
    added = cli(
        runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent",
        "--priority", "P0", "--text", "Deliver scheduled verification summary.",
        "--action-kind", "validate", "--claimed-by", agent,
        "--status", "deferred", "--resume-when", "resume_at:2000-01-01T00:00:00Z",
        "--target-key", "scheduled-deferred-race-e2e",
        "--continuation-policy", "same_agent_non_delivery",
        "--validation-command-json", json.dumps([sys.executable, "-c", "print('ok')"]),
    )
    assert added["ok"] is True
    due_todo_id = added["todo"]["todo_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]

    real_native_command = continuation.native_command
    raced = {"done": False}

    def racing_native_command(controller, argv, **kwargs):
        if not raced["done"] and argv[:2] == ["todo", "update"]:
            raced["done"] = True
            # Interleave two real CLI mutations before the stale reopen executes:
            # 1) reopen and clear the old due condition; 2) re-defer to a future timestamp.
            step1 = cli(
                runtime, "todo", "update", "--goal-id", owner["goal_id"], "--todo-id", due_todo_id,
                "--agent-id", agent, "--status", "open", "--clear-resume-when",
                "--reason", "Interleaved manual reopen.",
            )
            assert step1["ok"] is True
            step2 = cli(
                runtime, "todo", "update", "--goal-id", owner["goal_id"], "--todo-id", due_todo_id,
                "--agent-id", agent, "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z",
                "--reason", "Interleaved future deferral.",
            )
            assert step2["ok"] is True
            interleaved = {
                item["todo_id"]: item
                for item in cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]
            }
            assert interleaved[due_todo_id]["status"] == "deferred"
            assert interleaved[due_todo_id]["resume_when"] == "resume_at:2099-01-01T00:00:00Z"
        return real_native_command(controller, argv, **kwargs)

    monkeypatch.setattr(continuation, "native_command", racing_native_command)

    pending = continuation.advance_idle_session(service, actor)
    assert raced["done"] is True
    after_todos = {
        item["todo_id"]: item
        for item in cli(runtime, "todo", "list", "--goal-id", owner["goal_id"])["todos"]
    }
    # The newer future deferral must survive untouched on both file and sqlite stores.
    assert after_todos[due_todo_id]["status"] == "deferred"
    assert after_todos[due_todo_id]["resume_when"] == "resume_at:2099-01-01T00:00:00Z"
    if has_competing_open:
        assert pending is not None
        loopx_request = pending.get("loopx_request") or {}
        assert loopx_request.get("todo_id") != due_todo_id
        assert due_todo_id not in (loopx_request.get("advancement_choices") or {})
        assert loopx_request.get("todo_id") == open_p1_task
        finish(runtime, pending)
    else:
        assert pending is None
        status = continuation.continuation_status(service.controller, {"session_id": sid})
        assert status["state"] == "waiting"

"""Real managed decisions and provider storage with a synthetic Codex app server."""
from datetime import datetime
import json
from pathlib import Path
import sys

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("phase", ["worker", "chooser", "chosen_worker", "preflight"])
def test_codex_usage_limit_holds_automatic_work(steward, tmp_path, monkeypatch, provider, phase):
    _, runtime, *_ = steward
    runtime.codex_home = tmp_path / "profile"
    runtime.codex_home.mkdir()
    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    sid, agent = session["session_id"], owner["agent_id"]
    if phase in ("chooser", "chosen_worker"):
        cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent", "--claimed-by", agent,
            "--text", "Compare retained artifact", "--action-kind", "validate", "--validation-command-json",
            json.dumps([sys.executable, "-c", "pass"]), "--execute")
    fake = Path(runtime.codex_bin)
    marker = 'if "typed terminal failure" in json.dumps(request.get("params") or {}):'
    source = fake.read_text()
    assert marker in source and '"codexErrorInfo": "cyberPolicy"' in source
    meter = tmp_path / "meter.json"
    meter.write_text(json.dumps({"ordinaryUsageAllowed": phase != "preflight"}))
    source = source.replace('    elif method == "turn/start":', f"""    elif method == "account/read":
        assert request["params"] == {{"refreshToken": False}}
        result = {{"account": {{"type": "chatgpt"}}}}
    elif method == "account/rateLimits/read":
        assert request["params"] == {{}}
        result = json.loads(open({str(meter)!r}).read())
        if result is None:
            print(json.dumps({{"id": request_id, "error": {{"code": -32603, "message": "Unavailable"}}}}), flush=True)
            continue
    elif method == "turn/start":""")
    if phase == "preflight":
        # On recovery the host itself compacts during the first admitted task.
        source = source.replace(marker, """for method in ("item/started", "item/completed"):
            print(json.dumps({"method": method, "params": {"threadId": "durable-thread", "turnId": active_turn,
                "item": {"id": "compact", "type": "contextCompaction"}}}), flush=True)
        """ + marker)
    else:
        source = source.replace(marker, "if True:").replace('"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "usageLimitExceeded"')
    fake.write_text(source)
    if phase == "chosen_worker":
        from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
        launch = CodexAppServerAdapter.start_native_task_turn

        def select(adapter, prompt, sink, policy, **kwargs):
            if policy["type"] == "readOnly":
                with adapter.session._launch_guard():
                    return {"message": json.dumps({"todo_id": task})}
            return launch(adapter, prompt, sink, policy, **kwargs)

        monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", select)

    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    initial = capture.stat().st_size
    pending = continuation.advance_idle_session(service, actor)
    done = finish(runtime, pending)
    if phase == "preflight":
        methods = [json.loads(line)["method"] for line in capture.read_bytes()[initial:].splitlines()]
        assert "account/rateLimits/read" in methods and "turn/start" not in methods
    native = done["response"]["native_loopx"]
    assert native["effects"]["host_invoked"] is True
    assert native["ok"] is False and native["effects"]["quota_spent"] is False
    assert native["error_code"] == "quota_exhausted"
    if phase == "chooser":
        assert native["agent_selection"]["todo_id"] is None
    else:
        if phase == "chosen_worker":
            assert native["agent_selection"]["todo_id"] == task
        assert native["host_failure"]["kind"] == "quota_exhausted"
        assert native["host_failure"]["retryable"] is False
    completed = datetime.fromisoformat(done["completed_at"]).timestamp()
    deadline = int((completed + 600) * 1000)
    assert managed_retry.quota_cooldown_due_ms(done) == deadline
    if phase == "worker":
        from loopx.capabilities.native_chat.steward_monitor_turns import _is_precommit_retryable_advancement_turn

        assert not _is_precommit_retryable_advancement_turn(done, now=completed + 180)
        # A clock can open the quota probe, never the generic precommit retry.
        assert not _is_precommit_retryable_advancement_turn(done, now=completed + 601)
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before
    assert continuation.continuation_status(service.controller, session).get("next_eligible_at_ms") == deadline
    if phase == "preflight":
        monkeypatch.setattr(managed_retry.time, "time_ns", lambda: deadline * 1_000_000)
        assert continuation.advance_idle_session(service, actor) is None
        assert "turn/start" not in [json.loads(line)["method"] for line in capture.read_bytes()[initial:].splitlines()]
        meter.write_text('{"ordinaryUsageAllowed": true}')
        monkeypatch.setattr(managed_retry.time, "time_ns", lambda: (deadline + 600_000) * 1_000_000)
        resumed = finish(runtime, continuation.advance_idle_session(service, actor))
        assert resumed["response"]["native_loopx"]["result_kind"] == "validated_completion"
        saved = runtime.store.load_session(sid)
        assert saved["upstream_thread_id"] == session["upstream_thread_id"] and not saved.get("upstream_context_history")
        calls = [json.loads(line)["method"] for line in capture.read_bytes()[initial:].splitlines()]
        assert calls.count("turn/start") == 1 and "thread/compact/start" not in calls and "thread/start" not in calls
    if phase == "worker":
        with monkeypatch.context() as idle:
            idle.setattr(continuation, "_submit_idle_replan", lambda *_: pytest.fail("quota held"))
            for action in ("terminal_no_followup", "monitor_quiet_skip"):
                idle.setattr(continuation, "check_continuation",
                             lambda *_a, **_kw: (actor, {"should_run": False, "effective_action": action}))
                assert continuation.advance_idle_session(service, actor) is None
        monkeypatch.setattr(managed_retry.time, "time_ns", lambda: deadline * 1_000_000)
        # An expired timer may probe the account, never the worker thread.
        for answer in (False, None, "true", "error"):
            meter.write_text(json.dumps(None if answer == "error" else {"ordinaryUsageAllowed": answer}))
            assert continuation.advance_idle_session(service, actor) is None
            calls = [json.loads(line)["method"] for line in capture.read_bytes()[len(before):].splitlines()]
            assert "account/rateLimits/read" in calls
            assert not {"thread/start", "thread/resume", "turn/start"}.intersection(calls)
            assert continuation.continuation_status(runtime, session)["next_eligible_at_ms"] == deadline + 600_000
            before = capture.read_bytes()
            deadline += 600_000
        meter.write_text('{"ordinaryUsageAllowed": true}')
        second = finish(runtime, continuation.advance_idle_session(service, actor))
        assert [json.loads(line)["method"] for line in capture.read_bytes()[len(before):].splitlines()].count("turn/start") == 1
        assert second["response"]["native_loopx"]["error_code"] == "quota_exhausted"
        assert second["loopx_request"]["turn_instance_id"] != done["loopx_request"]["turn_instance_id"]
        deadline = int((datetime.fromisoformat(second["completed_at"]).timestamp() + 1200) * 1000)
        monkeypatch.setattr(managed_retry.time, "time_ns", lambda: (deadline - 1) * 1_000_000)
        before = capture.read_bytes()
        assert continuation.advance_idle_session(service, actor) is None
        assert capture.read_bytes() == before
        assert continuation.continuation_status(service.controller, session).get("next_eligible_at_ms") == deadline


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("review_due", [False, True])
def test_overflow_reviews_the_same_task_without_replaying_work(steward, tmp_path, monkeypatch, provider, review_due):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from loopx.capabilities.native_chat import steward_turn_execution as execution
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor_turns import _is_precommit_retryable_advancement_turn
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from test_managed_progress_recovery import _managed_progress, commands
    from test_managed_replan_refresh import _decision

    store, runtime, *_ = steward
    runtime.codex_home = tmp_path / "profile"
    runtime.codex_home.mkdir()
    service, sid, owner, todo, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store.update_session(sid, agent_model_id="fixture-model", requested_agent_model_id="fixture-model",
                         requested_agent_reasoning_effort="high")
    goal = owner["goal_id"]
    cli(runtime, "handoff-mode", "set", "--goal-id", goal, "--mode", "hard_lease")
    actor = service._request(sid, owner["agent_id"], "preview")["actor"]

    def run():
        return finish(runtime, continuation.advance_idle_session(service, actor))

    def starts():
        return [r["params"] for line in capture.read_text().splitlines() if (r := json.loads(line))["method"] == "turn/start"]

    fake = Path(runtime.codex_bin)
    src = fake.read_text().replace('{"thread": {"id": "durable-thread"}}',
                                   '{"thread": {"id": "durable-thread"}, "model": "fixture-model", "reasoningEffort": "high"}')
    fake.write_text(src)
    if review_due:
        from loopx.configure_goal import configure_goal
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal,
                              execution_replan_after_turns=1, execute=True)["ok"]
    assert run()["response"]["native_loopx"]["result_kind"] == "validated_progress"
    runtime.adapters.pop(sid).close_session()
    failure = src.replace('if "typed terminal failure" in json.dumps(request.get("params") or {}):', "if True:")
    failure = failure.replace('"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "contextWindowExceeded"')
    fake.write_text("\n".join(line for line in failure.splitlines() if '"delta": "Partial answer."' not in line))
    failed = run()
    assert (failed["loopx_request"]["todo_id"] is None) == review_due
    result = failed["response"]["native_loopx"]
    assert result["error_code"] == result["host_failure"]["kind"] == "context_window_exceeded"
    assert result["effects"]["quota_spent"] is False and result["receipt"]["commit_eligibility"]["writeback"] is False
    assert not _is_precommit_retryable_advancement_turn(failed, now=datetime.fromisoformat(failed["completed_at"]).timestamp() + 601)
    _, root = commands.native_goal_source(runtime, goal)
    journal = turn_journal_path(root, goal_id=goal, turn_key=result["resume_turn_key"])
    before, messages, count = journal.read_bytes(), store.messages(sid), len(starts())
    if sid in runtime.adapters:
        runtime.adapters.pop(sid).close_session()
    key = failed["upstream_turn_id"]
    terminal = {"id": key, "status": "failed", "error": {"codexErrorInfo": "contextWindowExceeded"}}
    turns = [terminal]
    items = [{"turnId": key, "item": {"id": "input", "type": "userMessage"}}]
    reader = Mock(response_timeout_sec=5)
    reader._background_terminals.side_effect = AssertionError("persisted observer has no live terminals")
    reader._control_items.side_effect = lambda method, params, deadline: turns if method == "thread/turns/list" else items
    monkeypatch.setattr(CodexAppServerAdapter, "_persisted_thread_observer", lambda **kw: nullcontext(reader))
    fake.write_text(src.replace("durable-thread", "fresh-thread").replace("durable-turn-", "fresh-turn-"))
    items.append({"turnId": key, "item": {"id": "tool", "type": "commandExecution"}})
    assert continuation.advance_idle_session(service, actor) is None
    assert store.load_session(sid)["upstream_thread_id"] == "durable-thread"
    items.pop()
    turns.insert(0, {"id": "later", "status": "completed"})
    assert continuation.advance_idle_session(service, actor) is None
    assert store.load_session(sid)["upstream_thread_id"] == "durable-thread"
    turns.pop(0)
    assert continuation.advance_idle_session(service, actor) is None
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == "fresh-thread"
    assert saved["upstream_context_history"][-1]["thread_id"] == "durable-thread"
    assert saved["managed_permission_mode"] == "workspace_write"
    assert store.messages(sid) == messages and len(starts()) == count

    finalize = execution._finalize_candidate_and_build_result

    def retain(host, **kw):
        prompt = starts()[-1]["input"][0]["text"]
        ctx, _ = json.JSONDecoder().raw_decode(prompt.split("Steward governance replan context (data):\n", 1)[1])
        reply = _decision(ctx)
        vision = json.loads(reply["agent_vision_json"])
        vision["todo_delta"] = ["retain:" + todo]
        reply["agent_vision_json"] = json.dumps(vision)
        return finalize(host, **{**kw, "response": {"message": json.dumps(reply)}})

    with monkeypatch.context() as review:
        review.setattr(execution, "_finalize_candidate_and_build_result", retain)
        assert run()["response"]["native_loopx"]["result_kind"] == "replan_required"
    clock = managed_retry.time.time_ns
    monkeypatch.setattr(managed_retry.time, "time_ns", lambda: clock() + 70_000_000_000)
    resumed = run()
    assert resumed["loopx_request"]["todo_id"] == todo
    assert resumed["response"]["native_loopx"]["result_kind"] == "validated_progress"
    assert len(starts()) == count + 2 and journal.read_bytes() == before


def test_overflow_observation_reads_one_stable_pair_for_a_legacy_retry():
    from unittest.mock import Mock
    from loopx.hosts.codex_app_server import confirmed_context_overflow

    keys = ["retry", "original"]
    turns = [{"id": key, "status": "failed", "error": {"codexErrorInfo": "contextWindowExceeded"}} for key in keys]
    rows = [[{"turnId": key, "item": {"id": "input", "type": "userMessage"}}] for key in keys]
    reader = Mock(response_timeout_sec=5)
    reader._background_terminals.side_effect = AssertionError("persisted observer has no live terminals")
    reader._control_items.side_effect = [turns, *rows, *rows, turns]
    assert confirmed_context_overflow(reader, keys)
    assert [c.args[0] for c in reader._control_items.call_args_list].count("thread/turns/list") == 2
    reader._control_items.side_effect = [turns, *rows, [*rows[0], {"turnId": "retry", "item": {"id": "tool", "type": "fileChange"}}]]
    assert not confirmed_context_overflow(reader, keys)
    reader._control_items.side_effect = [turns, *rows, *rows, [{"id": "new", "status": "inProgress"}, *turns]]
    assert not confirmed_context_overflow(reader, keys)


def test_denied_fold_cannot_erase_the_original_task():
    from unittest.mock import Mock
    from loopx.capabilities.native_chat.codex_task_fold import _digest, _replace_tail
    from loopx.hosts.errors import CodexChatAgentError

    host = Mock(thread_id="thread", current_turn_id="", response_timeout_sec=5, _managed_goal_read_default=True)
    host._background_terminals.return_value = []
    host._control_items.return_value = [{"turnId": "done", "item": {"type": "userMessage",
                                       "content": [{"type": "text", "text": "original"}]}}]
    tail = {"data": [{"id": "done", "status": "completed"}]}
    host._request.side_effect = [tail, tail, {"ordinaryUsageAllowed": False}]
    with pytest.raises(CodexChatAgentError, match="usage limit"):
        _replace_tail(host, {"native_session_sha256": _digest("thread"), "before_turn_id": "done",
                             "native_input_sha256": _digest("original")})
    assert [c.args[0] for c in host._request.call_args_list] == [
        "thread/turns/list", "thread/turns/list", "account/rateLimits/read"]

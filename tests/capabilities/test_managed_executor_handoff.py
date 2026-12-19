"""A new native executor may adopt exactly one unchanged, idle member."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.managed_worktree import observed_worktree
from loopx.capabilities.native_chat.model_settings_api import handle_managed_handoff
from loopx.chat.oar_chat_adapter import OarChatAdapter
from tests.capabilities.test_managed_delivery_worktree import _peer_checkout
from tests.capabilities.test_managed_turn_operator_inbox import _deliver, _worker_inbox
from tests.control_plane.test_managed_turn_oar_agy import _FakeOarClient, _install_fake_cli
from tests.test_native_steward_private import finish, steward as steward
from tests.test_native_steward_turn_host import cli


def _source(steward, tmp_path, monkeypatch, provider):
    service, row, agent, todo, _, _ = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid = row["session_id"]
    cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--text", "Verify the independent workspace.",
        "--action-kind", "implement", "--task-domain", "code", "--task-repository", "git:example.invalid/team/project",
        "--execute")
    service.prepare_continuation(sid, agent_id=agent)
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    client = _FakeOarClient()
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    handler = SimpleNamespace()
    handler.server = SimpleNamespace(chat_store=store, runtime_controller=runtime)
    handler._session_context = lambda _: {"objective": "Inspect readiness"}

    def post(**kw):
        row = store.load_session(sid)
        handler._read_json = lambda: {
            "goal_id": row["goal_id"], "managed_agent_id": agent, "goal_instance_id": row.get("goal_instance_id"),
            "if_session_updated_at": row["updated_at"], "from_executor": "codex", "executor": "agy-cli",
            "agent_model_id": "gemini-4-carbon", "agent_reasoning_effort": "high", "confirm_unrestricted": True,
            "if_permission_mode": "unrestricted_explicit",
            **kw,
        }
        responses = []
        handler._send_json = lambda value: responses.append((200, value))
        handler._send_error = lambda message, status, **_: responses.append((status, message))
        handle_managed_handoff(handler, sid)
        result, = responses
        return result
    return sid, client, post, service, todo


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_move_preserves_identity_history_and_checkout(steward, tmp_path, monkeypatch, provider):
    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    store.append_message(sid, role="agent", text="Keep the original result.")
    before = store.load_session(sid)
    transcript = store.messages(sid)
    worktree = observed_worktree(store, before)
    assert worktree is not None
    (worktree / "draft.txt").write_text("local work")
    for fields, code in [
        ({"if_session_updated_at": "old"}, 409), ({"goal_id": "other"}, 409), ({"goal_instance_id": "other"}, 409),
        ({"managed_agent_id": "peer"}, 409), ({"executor": "unknown"}, 409), ({"from_executor": "pi"}, 409),
        ({"executor": "codex"}, 400), ({"confirm_unrestricted": False}, 409), ({"subscription_slot": "a"}, 409),
        ({"if_permission_mode": "workspace_write"}, 409), ({"if_permission_mode": None}, 400),
        ({"confirm_unrestricted": 1}, 400), ({"work_dir": str(tmp_path)}, 400), ({"agent_model_id": []}, 400),
    ]:
        assert post(**fields)[0] == code
    assert not client.opens and store.load_session(sid) == before
    status, result = post()
    assert status == 200, result
    saved = store.load_session(sid)
    for key in ("goal_id", "goal_instance_id", "managed_agent_id", "managed_workspace_path", "managed_worktree",
                "managed_worktree_registration", "continue_goal", "session_id", "created_at", "channel_id",
                "continuation_reply_routes"):
        assert saved.get(key) == before.get(key)
    assert result["session"]["session_id"] == sid
    assert result["session"]["agent_id"] == result["session"]["executor_endpoint_id"] == "agy-cli"
    assert "subscription_slot" not in result["session"] and not saved.get("codex_home")
    assert "codex_chat_configuration" not in saved and "managed_subscription" not in saved
    assert saved["upstream_context_history"][-1]["thread_id"] == before["upstream_thread_id"]
    assert saved["upstream_thread_id"] != before["upstream_thread_id"]
    assert Path(client.opens[0]["cwd"]) == observed_worktree(store, saved) == worktree
    assert (worktree / "draft.txt").read_text() == "local work"
    assert not client.opens[0].get("resume") and not client.prompts
    assert store.messages(sid) == transcript
    assert post()[0] == 409 and len(client.opens) == 1
    assert isinstance(runtime.adapters[sid], OarChatAdapter)
    runtime.adapters.pop(sid).close_session()
    restored = runtime._ensure_adapter(saved, work_dir=worktree, objective="Inspect readiness")
    assert restored.work_dir == worktree and restored.upstream_thread_id == saved["upstream_thread_id"]
    assert client.opens[-1]["resume"] == saved["upstream_thread_id"]
    assert service.inspect(sid, agent_id=saved["managed_agent_id"])["available"] is True
    incoming = _deliver(runtime, {"goal_id": saved["goal_id"], "agent_id": saved["managed_agent_id"]},
                        allow_workspace=True)
    client.responses[:] = [json.dumps({"todo_id": todo}),
                           json.dumps({"result_kind": "wait", "classification": "observation",
                                      "summary": "Checked the source.", "next_action": "Validate the source."})]
    accepted, created = service.submit(sid, agent_id=saved["managed_agent_id"],
                                       operation_id="resume-after-handoff")
    assert created
    final = finish(runtime, accepted)
    assert final["status"] == "completed", final.get("error")
    assert final["response"]["native_loopx"]["effects"]["host_invoked"]
    selection, prompt = client.prompts
    assert "Post-handoff continuation:" in selection["input"].splitlines()[0]
    assert str(store._session_dir(sid) / "messages.jsonl") in selection["input"].splitlines()[0]
    facts = json.loads(selection["input"].split("\n", 1)[1])
    assert facts["incoming_delegations"]["items"][0]["step"] == "assess_request"
    assert incoming["request_id"] in selection["input"]
    assert "Compare both readings against the independent receipt" not in selection["input"]
    assert final["response"]["native_loopx"]["agent_selection"]["todo_id"] == todo
    content = prompt["input"]
    assert isinstance(content, str)
    assert str(store._session_dir(sid) / "messages.jsonl") in content
    for pillar in ("(1) Read session context:", "(2) Inherit LoopX state:", "(3) Replan tasks:"):
        assert pillar in content
    assert "Keep the original result." not in content
    assert "manager-inbox read --attention-only" in content
    assert incoming["request_id"] in _worker_inbox(content)
    assert store.load_session(sid)["upstream_thread_id"] == saved["upstream_thread_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_handoff_keeps_source_on_unavailable_target_or_a_competing_request(steward, tmp_path, monkeypatch, provider):
    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, provider)
    before = store.load_session(sid)
    source = runtime._ensure_adapter(before, work_dir=observed_worktree(store, before), objective="Review")
    before = store.load_session(sid)
    with monkeypatch.context() as local:
        local.setattr(OarChatAdapter, "healthcheck", lambda _: False)
        assert post()[0] == 424
    assert store.load_session(sid) == before and runtime.adapters[sid] is source
    assert not client.live_sessions and not client.prompts

    start = runtime._start_adapter

    def concurrent_request(**kwargs):
        candidate = start(**kwargs)
        _, created = store.create_queued_turn(sid, client_turn_id="late-followup", message="Please wait.")
        assert created
        return candidate

    monkeypatch.setattr(runtime, "_start_adapter", concurrent_request)
    assert post()[0] == 409
    assert not client.live_sessions and not client.prompts
    assert store.load_session(sid)["upstream_thread_id"] == before["upstream_thread_id"]
    assert runtime.adapters[sid] is source
    assert store.queued_turns(sid)[0]["message"] == "Please wait."
    assert post()[0] == 409 and len(client.opens) == 2


@pytest.mark.parametrize("executor", ["codex", "pi", "opencode"])
def test_change_executor_again_without_another_conversation(steward, tmp_path, monkeypatch, executor):
    store, runtime, *_ = steward
    sid, client, post, service, _ = _source(steward, tmp_path, monkeypatch, "file")
    original = store.load_session(sid)
    checkout = observed_worktree(store, original)
    assert post()[0] == 200
    first = store.load_session(sid)
    assert first["agent_id"] == "agy-cli"
    config = dict(from_executor=first["agent_id"], executor=executor, confirm_unrestricted=executor != "codex",
                  if_permission_mode="workspace_write" if executor == "codex" else "unrestricted_explicit",
                  agent_model_id="fixture-model", agent_reasoning_effort=None)
    if executor != "codex":
        _install_fake_cli(tmp_path, executor, monkeypatch)
    else:
        fake = Path(runtime.codex_bin)
        fake.write_text(fake.read_text().replace(
            '{"thread": {"id": "durable-thread"}}',
            '{"thread": {"id": "fresh-thread"}, "model": "fixture-model", "reasoningEffort": "high"}',
        ))
    status, result = post(**config)
    assert status == 200, result
    second = store.load_session(sid)
    assert second["agent_id"] == second["executor_endpoint_id"] == executor
    assert second["agent_model_id"] == "fixture-model"
    assert second["requested_agent_reasoning_effort"] is None and second["agent_reasoning_effort"] == "high"
    assert second["session_id"] == sid and second["managed_agent_id"] == original["managed_agent_id"]
    assert second.get("continue_goal") == original.get("continue_goal")
    assert [row["thread_id"] for row in second["upstream_context_history"]] == [
        original["upstream_thread_id"], first["upstream_thread_id"]]
    assert ("managed_permission" in result["session"]) == (executor != "codex")
    assert observed_worktree(store, second) == checkout
    assert service.inspect(sid, agent_id=second["managed_agent_id"])["available"] is True
    assert not client.prompts
    assert post(**config)[0] == 409
    runtime.adapters.pop(sid).close_session()
    restored = runtime._ensure_adapter(second, work_dir=checkout, objective="Continue inspection")
    assert restored.upstream_thread_id == second["upstream_thread_id"]
    assert store.load_session(sid)["agent_id"] == executor


@pytest.mark.parametrize(("provider", "failure"), [
    ("file", "lock_acquire_timeout"), ("sqlite", "quota_canonical_source_changed"),
    ("file", "interrupted"), ("sqlite", "interrupted"), ("sqlite", "unbound"),
    ("file", "receiver"), ("sqlite", "receiver"),
])
def test_receiver_rechecks_only_unstarted_work(steward, tmp_path, monkeypatch, provider, failure):
    from threading import Event
    import time

    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor_pump import (
        clear_steward_monitor_check_hints, pump_managed_session_monitors,
    )
    from loopx.cli_commands import turn, turn_cadence
    from loopx.hosts.errors import CodexChatAgentError

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    session = store.load_session(sid)
    agent = session["managed_agent_id"]
    actor = service._request(sid, agent, "preview")["actor"]
    cli(runtime, "automation-cadence", "--goal-id", actor["goal_id"], "--agent-id", agent,
        "--min-interval-minutes", "720", "--expected-revision", "0", "--owner-reference", "fixture", "--execute")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)

    def denied(*args, print_payload, **kwargs):
        print_payload({"ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
            "error_code": failure, "effects_scope": "current_invocation",
            "effects": {"host_invoked": False, "state_written": False,
                        "scheduler_acknowledged": False, "quota_spent": False}})
        return 1

    choosing = Event()

    def select(adapter, prompt, sink, policy, **kwargs):
        with adapter.session._launch_guard():
            assert policy["type"] == "readOnly"
            if failure == "interrupted":
                active = store.load_session(sid)["active_turn_id"]
                choosing.set()
                deadline = time.monotonic() + 10
                while (sid, active) not in runtime.cancelled_turns and time.monotonic() < deadline:
                    time.sleep(0.01)
                raise CodexChatAgentError("choice interrupted", error_code="interrupted", gate=None)
            return {"message": "{}"}

    retry_receiver = failure == "receiver"
    if retry_receiver:
        failure = "interrupted"
    with monkeypatch.context() as start:
        if failure in {"interrupted", "unbound"}:
            start.setattr(CodexAppServerAdapter, "start_native_task_turn", select)
            minutes = 1442 if retry_receiver else 721
            start.setattr(turn_cadence, "time", SimpleNamespace(time_ns=lambda: time.time_ns() - minutes * 60 * 10**9))
        else:
            start.setattr(turn, "handle_turn_command", denied)
        first, = pump_managed_session_monitors(runtime)
        if failure == "interrupted":
            assert choosing.wait(10)
            runtime.interrupt_turn(session_id=sid, turn_id=first["turn_id"])
        finish(runtime, first)
    prior = store.load_turn(sid, first["turn_id"])
    assert prior["_automatic_continuation"]
    assert prior["status"] == ("interrupted" if failure == "interrupted" else "completed")
    choices = prior["loopx_request"]["advancement_choices"]
    operation = prior["client_turn_id"].removeprefix("managed.")
    check = managed_retry.recovery_probe(service, actor, choices=choices)
    monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **k: True)
    if failure == "interrupted":
        assert prior["response"] is None and not check(operation, prior)
    assert post()[0] == 200
    assert store.load_session(sid)["upstream_context_history"][-1]["agent_id"] == "codex"
    assert check(operation, prior)
    for change in ({"_automatic_continuation": False}, {"delta_count": 1}, {"upstream_turn_id": "started"},
                   {"loopx_request": {**prior["loopx_request"], "host": "other"}}):
        assert not check(operation, {**prior, **change})
    if failure == "interrupted":
        events = store.recovery_events(sid, prior["turn_id"])
        event = events[-2]["payload"]
        with monkeypatch.context() as corrupt:
            corrupt.setattr(store, "recovery_events", lambda *a, **kw: events[:-1])
            assert not check(operation, prior)
            for change in ({"agent_selection": {"host_invoked": True, "todo_id": todo}},
                           {"effects": {**event["effects"], "quota_spent": True}}, {"receipt": {}}):
                mutated = [*events[:-2], {**events[-2], "payload": {**event, **change}}, events[-1]]
                corrupt.setattr(store, "recovery_events", lambda *a, **kw: mutated)
                assert not check(operation, prior)

    suffix = ".precommit-retry"
    if retry_receiver:
        # An unbound observation on the new executor uses a real start.
        # Advance only the fixture clock, retaining the 12h interval.
        client.responses[:] = ["{}"]
        with monkeypatch.context() as second:
            second.setattr(turn_cadence, "time", SimpleNamespace(time_ns=lambda: time.time_ns() - 721 * 60 * 10**9))
            clear_steward_monitor_check_hints(runtime, sid)
            intermediate, = pump_managed_session_monitors(runtime)
            failed = finish(runtime, intermediate)
        assert failed["client_turn_id"] == prior["client_turn_id"] + suffix
        assert failed["response"]["native_loopx"]["agent_selection"]["todo_id"] is None
        assert check(operation + suffix, failed)
        assert not check(operation + suffix, {**failed, "_automatic_continuation": False})
        suffix += ".admission-retry"
        from loopx.turn_identity import normalize_turn_instance_id

        for step, length in [(10, 103), (1000, 105)]:
            token = f"{operation}.progress.{step}{suffix}"
            assert len(token) == length
            instance = service._request(sid, agent, token)["turn_instance_id"]
            for derived in (instance + ".replan", "choice:" + instance):
                assert normalize_turn_instance_id(derived) == derived
        with pytest.raises(ValueError, match="operation_id"):
            service._request(sid, agent, f"{operation}.progress.10000{suffix}")

    # The original Goal file differs from the file in the accepted checkout.
    # Both independent validation and lifecycle writeback must see the latter.
    client.responses[:] = [json.dumps({"todo_id": todo}), json.dumps({"result_kind": "validated_completion", "classification": "implementation",
        "summary": "Checked the readiness source.", "next_action": "Verify the remaining cases.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The goal still needs the remaining cases.",
        "work_evidence": ["Read managed-source.txt"],
        "validation_evidence": ["The checkout contains the original readiness signal"]})]
    clear_steward_monitor_check_hints(runtime, sid)
    accepted, = pump_managed_session_monitors(runtime)
    final = finish(runtime, accepted)
    assert final["client_turn_id"] == prior["client_turn_id"] + suffix
    native = final["response"]["native_loopx"]
    assert native["status"] == "committed" and native["quota_slot_spend_count"] == 1
    assert native["receipt"]["lineage"]["todo_id"] == todo and len(client.prompts) == 2 + retry_receiver
    assert store.load_turn(sid, prior["turn_id"]) == prior
    retry, retained = managed_retry.retry_candidate(store, actor, operation, prior, None)
    assert retry is None and retained["turn_id"] == final["turn_id"]
    clear_steward_monitor_check_hints(runtime, sid)
    assert not pump_managed_session_monitors(runtime) and len(client.prompts) == 2 + retry_receiver


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_three_pillar_handoff_replan_retry_and_restart_durability(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.steward_monitor_pump import (
        clear_steward_monitor_check_hints, pump_managed_session_monitors,
    )
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
        ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
        advancement_turn_id,
        resolve_advancement_turn_id,
    )
    from loopx.capabilities.native_chat.steward_commands import native_agent_todos
    from tests.test_managed_replan_refresh import _decision

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    session = store.load_session(sid)
    agent = session["managed_agent_id"]
    worktree = observed_worktree(store, session)
    assert worktree is not None

    # Record prior committed native LoopX work on the source Codex executor before handoff.
    prior_turn, created = service.submit(sid, agent_id=agent, operation_id="prior-codex-progress", todo_id=todo)
    assert created
    prior_done = finish(runtime, prior_turn)
    assert prior_done["response"]["native_loopx"]["status"] == "committed"

    # Hand off codex -> agy-cli and opt into automatic continuation.
    status, _ = post()
    assert status == 200
    handed_off = store.load_session(sid)
    assert handed_off.get("handoff_acknowledged_thread_id") is None
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **k: True)

    # An interactive ordinary chat turn gets 3-pillar context on the chat lane
    # without suppressing the first automatic native_loopx post-handoff wake.
    client.responses[:] = ["Reviewed chat status."]
    chat_turn, _ = runtime.submit_turn(
        session_id=sid, client_turn_id="operator-check",
        message="Confirm current branch status.", work_dir=worktree, objective="Inspect readiness",
    )
    assert finish(runtime, chat_turn)["status"] == "completed"
    assert "(1) Read session context:" in client.prompts[-1]["input"]
    client.prompts.clear()

    # First automatic wake after handoff MUST schedule executor_handoff_replan_required.
    # Make attempt 1 stop in wait (non-committed) to prove non-settled replan attempts
    # retain 3-pillar previous_context and leave handoff_acknowledged_thread_id unset.
    client.responses[:] = [json.dumps({
        "result_kind": "wait", "classification": "observation",
        "summary": "Reading prior transcript before committing replan.",
        "next_action": "Settle post-handoff replan.",
    })]
    clear_steward_monitor_check_hints(runtime, sid)
    replan_first, = pump_managed_session_monitors(runtime)
    assert replan_first["client_turn_id"].startswith("managed.replan.")
    replan_waited = finish(runtime, replan_first)
    assert replan_waited["response"]["native_loopx"]["status"] == "stopped"
    assert replan_waited["response"]["native_loopx"]["result_kind"] == "wait"
    assert "(3) Replan tasks:" in client.prompts[0]["input"]
    assert store.load_session(sid).get("handoff_acknowledged_thread_id") is None

    # Attempt 2 (.review.1) MUST still receive 3-pillar previous_context,
    # settle the replan, and durably record handoff_acknowledged_thread_id across restarts.
    from loopx.capabilities.native_chat import managed_goal_continuation as mgc
    actor = service._request(sid, agent, "preview")["actor"]
    guard = mgc.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    replan_ctx = guard["autonomous_replan_obligation"]["replan_context"]
    replan_packet = guard["replan_action_packet"]
    client.responses[:] = [json.dumps(_decision({
        "review": {"recent_evidence": replan_ctx["evidence"]},
        "writeback": {"stride_control": replan_packet["stride_control"]},
    }))]
    import time
    real_time_ns = time.time_ns
    monkeypatch.setattr(mgc, "time", SimpleNamespace(time_ns=lambda: real_time_ns() + 3600 * 10**9))
    clear_steward_monitor_check_hints(runtime, sid)
    replan_second, = pump_managed_session_monitors(runtime)
    replan_committed = finish(runtime, replan_second)
    assert replan_committed["response"]["native_loopx"]["status"] == "committed", replan_committed["response"]["native_loopx"]
    assert replan_committed["response"]["native_loopx"]["result_kind"] == "replan_required"
    assert "(1) Read session context:" in client.prompts[-1]["input"]
    acknowledged = store.load_session(sid)
    assert acknowledged["handoff_acknowledged_thread_id"] == handed_off["upstream_thread_id"]

    # Simulate daemon restart: durable handoff_acknowledged_thread_id prevents
    # duplicate post-handoff replan or duplicate previous_context injection.
    runtime.adapters.pop(sid).close_session()
    client.prompts.clear()
    client.responses[:] = [
        json.dumps({"todo_id": todo}),
        json.dumps({"result_kind": "wait", "classification": "observation",
                    "summary": "Continued cleanly after replan.", "next_action": "Await final check."}),
    ]
    clear_steward_monitor_check_hints(runtime, sid)
    next_turn, = pump_managed_session_monitors(runtime)
    assert next_turn["client_turn_id"].startswith("managed.advancement.")
    next_done = finish(runtime, next_turn)
    assert next_done["response"]["native_loopx"]["status"] == "stopped"
    assert all("(1) Read session context:" not in p["input"] for p in client.prompts)

    # Also verify cross-executor .precommit-retry.admission-retry unblocking when
    # both primary and .precommit-retry failed with zero-write host_failure before handoff.
    todo_row = next(row for row in native_agent_todos(runtime, actor) if row["todo_id"] == todo)
    base = advancement_turn_id(todo_row)
    codex_req = {**service._request(sid, agent, base, todo), "host": "codex-app-server"}
    failed_payload = {
        "ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
        "status": "failed", "result_kind": "host_failure", "error_code": "usage_limit_exceeded",
        "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
    }
    for suffix in ("", ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX):
        op = base + suffix
        req = {**codex_req, "turn_instance_id": "managed-session." + op}
        accepted = store.accept_managed_turn(
            sid, client_turn_id="managed." + op, message="Advance.", display_message="推进。",
            origin="native_loopx", loopx_execution=True, loopx_request=req, automatic_continuation=True,
        )
        store.update_turn(
            sid, accepted.turn["turn_id"], expected_statuses={"queued", "starting", "running"},
            status="completed", completed_at="2026-01-01T00:00:00Z", response={"native_loopx": failed_payload},
        )
        store.update_session(sid, status="ready", active_turn_id=None)
    assert resolve_advancement_turn_id(store, actor, todo_row, controller=runtime) == (
        base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX + ADVANCEMENT_ADMISSION_RETRY_SUFFIX
    )
    # Same-executor host_failure on agy-cli does NOT get a second retry beyond .precommit-retry.
    agy_req = service._request(sid, agent, base, todo)
    todo_row_same = {**todo_row, "updated_at": "2026-01-02T00:00:00Z"}
    base_same = advancement_turn_id(todo_row_same)
    for suffix in ("", ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX):
        op = base_same + suffix
        req = {**agy_req, "turn_instance_id": "managed-session." + op}
        accepted = store.accept_managed_turn(
            sid, client_turn_id="managed." + op, message="Advance.", display_message="推进。",
            origin="native_loopx", loopx_execution=True, loopx_request=req, automatic_continuation=True,
        )
        store.update_turn(
            sid, accepted.turn["turn_id"], expected_statuses={"queued", "starting", "running"},
            status="completed", completed_at="2026-01-01T00:00:00Z", response={"native_loopx": failed_payload},
        )
        store.update_session(sid, status="ready", active_turn_id=None)
    assert resolve_advancement_turn_id(store, actor, todo_row_same, controller=runtime) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_oar_managed_worktree_bind_and_resume_rotate_directory_bound_thread(steward, tmp_path, monkeypatch, provider):
    """Binding a managed worktree after an initial canonical-cwd replan rotates the OAR thread cleanly."""
    from loopx.chat.oar_observation import managed_oar_binding_matches
    from loopx.hosts.oar_client import OarHostError

    store, runtime, *_ = steward
    service, row, agent, *_ = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    canonical_workspace = Path(row["managed_workspace_path"]).resolve()

    # Open an agy-cli OAR session directly in the canonical workspace (before any managed_worktree exists).
    client = _FakeOarClient()
    thread_counter = 0
    thread_dirs: dict[str, str] = {}
    orig_open = client.open_session

    def directory_pinned_open(params, *, timeout=None):
        nonlocal thread_counter
        cwd = str(Path(params["cwd"]).resolve())
        resumed_id = params.get("resume")
        if resumed_id:
            if resumed_id not in thread_dirs:
                raise OarHostError(
                    "oar_resume_cwd_unlisted",
                    f"cannot confirm the saved directory of session {resumed_id}; this runtime resumes in its saved directory, so open a new session instead",
                    failure_kind="session_missing",
                )
            bound_dir = thread_dirs.get(resumed_id)
            if bound_dir and bound_dir != cwd:
                raise OarHostError(
                    "oar_resume_cwd_mismatch",
                    f"session {resumed_id} lives in {bound_dir} and this runtime resumes it only there",
                    failure_kind="session_missing",
                )
            opened = orig_open(params, timeout=timeout)
            opened["native_session_id"] = resumed_id
            return opened
        thread_counter += 1
        opened = orig_open(params, timeout=timeout)
        native_id = f"agy-thread-{thread_counter}"
        opened["native_session_id"] = native_id
        thread_dirs[native_id] = cwd
        return opened

    monkeypatch.setattr(client, "open_session", directory_pinned_open)
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    store.update_session(row["session_id"], status="closed")

    opened, _ = runtime.open_session(
        goal_id=row["goal_id"], agent_id="agy-cli", work_dir=canonical_workspace,
        objective="Review queue", mode="new", managed_agent_id=agent,
        agent_model_id="gemini-4-carbon", agent_reasoning_effort="high",
    )
    oar_sid = opened["session_id"]
    initial_thread = opened["upstream_thread_id"]
    assert initial_thread == "agy-thread-1"
    assert thread_dirs[initial_thread] == str(canonical_workspace)

    # Mark 3-pillar post-handoff replan already acknowledged on the canonical-cwd thread.
    store.update_session(oar_sid, handoff_acknowledged_thread_id=initial_thread, handoff_replan_required=False)

    # Add a repository-write Todo so prepare_continuation triggers prepare_worktree.
    cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--text", "Deliver in isolated peer worktree.",
        "--action-kind", "implement", "--task-domain", "code", "--task-repository", "git:example.invalid/team/project",
        "--execute")
    stamp = store.load_session(oar_sid)["updated_at"]
    service.prepare_continuation(oar_sid, agent_id=agent)

    after_bind = store.load_session(oar_sid)
    worktree = observed_worktree(store, after_bind)
    assert worktree is not None and worktree != canonical_workspace
    rotated_thread = after_bind["upstream_thread_id"]
    assert rotated_thread == "agy-thread-2" != initial_thread
    assert after_bind["upstream_context_history"][-1]["thread_id"] == initial_thread
    assert after_bind["handoff_acknowledged_thread_id"] == rotated_thread
    assert after_bind["updated_at"] == stamp
    assert managed_oar_binding_matches(runtime, after_bind)

    # Initial launch check (if_session_updated_at=stamp) succeeds with the rotated OAR binding.
    service.configure_continuation(oar_sid, agent_id=agent, continue_goal=True, if_session_updated_at=stamp)

    # Reactive self-heal: simulate a pre-existing session whose managed_worktree was bound on disk
    # while upstream_thread_id still pointed at the canonical-cwd thread (review-a / review-b case).
    runtime.adapters.pop(oar_sid).close_session()
    store.update_session(
        oar_sid,
        upstream_thread_id=initial_thread,
        handoff_acknowledged_thread_id=initial_thread,
        last_error_code="resume_failed",
    )
    healed_adapter = runtime._ensure_adapter(
        store.load_session(oar_sid), work_dir=worktree, objective="Review queue",
    )
    healed_row = store.load_session(oar_sid)
    assert healed_adapter.work_dir == worktree
    assert healed_row["upstream_thread_id"] == healed_adapter.upstream_thread_id == "agy-thread-3"
    assert healed_row["handoff_acknowledged_thread_id"] == "agy-thread-3"
    assert healed_row["last_error_code"] is None
    assert healed_row["upstream_context_history"][-1]["thread_id"] == initial_thread

    # Unprompted OAR thread omitted from native session/list rotates cleanly without losing replan obligation.
    runtime.adapters.pop(oar_sid).close_session()
    thread_dirs.pop("agy-thread-3", None)
    store.update_session(
        oar_sid,
        handoff_acknowledged_thread_id=None,
        handoff_replan_required=True,
        last_error_code="resume_failed",
    )
    unlisted_healed = runtime._ensure_adapter(
        store.load_session(oar_sid), work_dir=worktree, objective="Review queue",
    )
    unlisted_row = store.load_session(oar_sid)
    assert unlisted_row["upstream_thread_id"] == unlisted_healed.upstream_thread_id == "agy-thread-4"
    assert unlisted_row["handoff_replan_required"] is True
    assert unlisted_row["handoff_acknowledged_thread_id"] is None
    assert unlisted_row["last_error_code"] is None

    # Negative case: a thread that already committed a replan must fail closed if unlisted.
    runtime.adapters.pop(oar_sid).close_session()
    thread_dirs.pop("agy-thread-4", None)
    store.update_session(oar_sid, handoff_acknowledged_thread_id="agy-thread-4", handoff_replan_required=False)
    from loopx.chat_agent import CodexChatAgentError

    with pytest.raises(CodexChatAgentError) as exc_info:
        runtime._ensure_adapter(store.load_session(oar_sid), work_dir=worktree, objective="Review queue")
    assert exc_info.value.error_code == "resume_failed"


def test_post_cutover_work_does_not_fabricate_handoff_replan_and_manual_advance_settles_owed_replan(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.native_chat import managed_goal_continuation as mgc
    from loopx.capabilities.native_chat.managed_handoff import handoff_replan_revision
    from tests.test_managed_replan_refresh import _decision

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, "sqlite")
    agent = store.load_session(sid)["managed_agent_id"]

    # 1) Hand off BEFORE any native work ran on the source Codex executor.
    assert post()[0] == 200
    assert handoff_replan_revision(store, store.load_session(sid)) is None

    # First turn on the NEW executor commits real progress (`status="committed"`);
    # it must NOT retroactively fabricate a pre-handoff context obligation on Turn 2.
    client.responses[:] = [json.dumps({
        "result_kind": "validated_completion", "classification": "implementation",
        "summary": "Checked the readiness source.", "next_action": "Verify the remaining cases.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The goal still needs the remaining cases.",
        "work_evidence": ["Read managed-source.txt"],
        "validation_evidence": ["The checkout contains the original readiness signal"],
    })]
    post_cutover_turn, _ = service.submit(sid, agent_id=agent, operation_id="post-cutover-progress", todo_id=todo)
    post_cutover_done = finish(runtime, post_cutover_turn)
    assert post_cutover_done["response"]["native_loopx"]["status"] == "committed"
    assert handoff_replan_revision(store, store.load_session(sid)) is None

    # 2) When handoff_replan_required IS owed, a manual unbound `[推进一轮]`
    # (non-`replan.` operation_id) must enter handoff_replan_review, settle
    # replan_required, and durably clear the obligation.
    store.update_session(sid, handoff_replan_required=True, handoff_acknowledged_thread_id=None)
    owed_row = store.load_session(sid)
    assert handoff_replan_revision(store, owed_row) is not None
    actor = service._request(sid, agent, "preview")["actor"]
    guard = mgc.check_continuation(service, actor, (), session=owed_row)[1]
    assert guard["effective_action"] == "autonomous_replan_required"
    replan_ctx = guard["autonomous_replan_obligation"]["replan_context"]
    replan_packet = guard["replan_action_packet"]
    client.responses[:] = [json.dumps(_decision({
        "review": {"recent_evidence": replan_ctx["evidence"]},
        "writeback": {"stride_control": replan_packet["stride_control"]},
    }))]
    manual_turn, _ = service.submit(sid, agent_id=agent, operation_id="manual-advance-unblock")
    manual_done = finish(runtime, manual_turn)
    assert manual_done["response"]["native_loopx"]["status"] == "committed", manual_done["response"]["native_loopx"]
    assert manual_done["response"]["native_loopx"]["result_kind"] == "replan_required"
    settled_row = store.load_session(sid)
    assert settled_row["handoff_acknowledged_thread_id"] == owed_row["upstream_thread_id"]
    assert settled_row["handoff_replan_required"] is False
    assert handoff_replan_revision(store, settled_row) is None

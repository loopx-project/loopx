"""A new native executor may adopt exactly one unchanged, idle member."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.managed_worktree import observed_worktree
from loopx.capabilities.native_chat.model_settings_api import handle_managed_handoff
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.oar_chat_adapter import OarChatAdapter
from tests.capabilities.test_managed_delivery_worktree import _peer_checkout, _progress_candidate
from tests.capabilities.test_managed_turn_operator_inbox import _deliver, _worker_inbox
from tests.control_plane.test_managed_turn_oar_agy import _FakeOarClient, _install_fake_cli
from tests.test_native_steward_private import finish, steward as steward
from tests.test_native_steward_turn_host import cli


def _source(steward, tmp_path, monkeypatch, provider, *, delivery=True):
    service, row, agent, todo, _, _ = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid = row["session_id"]
    if delivery:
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
        body = {
            "goal_id": row["goal_id"], "managed_agent_id": agent, "goal_instance_id": row.get("goal_instance_id"),
            "if_session_updated_at": row["updated_at"], "from_executor": "codex", "executor": "agy-cli",
            "agent_model_id": "gemini-4-carbon", "agent_reasoning_effort": "high", "confirm_unrestricted": True,
            "if_permission_mode": "unrestricted_explicit",
            **kw,
        }
        if "permission_only" in kw:
            body.pop("agent_model_id")
            body.pop("agent_reasoning_effort")
        handler._read_json = lambda: body
        responses = []
        handler._send_json = lambda value: responses.append((200, value))
        handler._send_error = lambda message, status, **_: responses.append((status, message))
        handle_managed_handoff(handler, sid)
        result, = responses
        return result
    return sid, client, post, service, todo


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("in_place", [False, True])
def test_idle_peer_handoff_does_not_prepare_delivery(steward, tmp_path, monkeypatch, provider, in_place):
    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider, delivery=False)
    before = store.load_session(sid)
    history = store.messages(sid)
    assert not before.get("managed_worktree")
    assert post(if_session_updated_at="stale")[0] == 409
    assert post(confirm_unrestricted=False)[0] == 409
    assert not client.opens
    status, result = post()
    assert status == 200, result
    saved = store.load_session(sid)
    assert saved["managed_agent_id"] == before["managed_agent_id"]
    assert saved["upstream_context_history"][-1]["thread_id"] == before["upstream_thread_id"]
    assert saved["upstream_thread_id"] != before["upstream_thread_id"]
    assert client.opens[0]["cwd"] == saved["managed_workspace_path"] == before["managed_workspace_path"]
    assert not client.prompts and store.messages(sid) == history
    assert not saved.get("managed_worktree") and not saved.get("continue_goal")
    assert not (runtime.codex_home / "worktrees").exists()

    if in_place:
        store.update_session(sid, status="resume_failed", last_error_code="resume_failed")
        assert post(from_executor="agy-cli")[0] == 200
        saved = store.load_session(sid)
        assert saved["upstream_context_history"][-1]["agent_id"] == saved["agent_id"]

    agent = saved["managed_agent_id"]
    cli(runtime, "todo", "add", "--goal-id", saved["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--text", "Update the repository.",
        "--action-kind", "implement", "--task-domain", "code", "--execute")
    service.prepare_continuation(sid, agent_id=agent)
    prepared = store.load_session(sid)
    checkout = observed_worktree(store, prepared)
    assert checkout and checkout != Path(saved["managed_workspace_path"])
    assert (checkout / "managed-source.txt").read_text() == "ready"
    assert prepared["upstream_thread_id"] == saved["upstream_thread_id"]
    assert not client.prompts and store.messages(sid) == history

    # The provider pins resume to the original directory. Exercise first
    # dispatch, including a cold adapter, not just checkout preparation.
    from loopx.hosts.oar_client import OarHostError

    if provider == "sqlite":
        runtime.adapters.pop(sid).close_session()
    original_open = client.open_session
    attempts = []

    def directory_bound(params, **kwargs):
        assert params["cwd"] == str(checkout)
        attempts.append(params.get("resume"))
        if params.get("resume"):
            raise OarHostError("oar_resume_cwd_mismatch", "different directory", reason="other_cwd",
                               saved_cwd=saved["managed_workspace_path"], requested_cwd=params["cwd"])
        return original_open(params, **kwargs)

    monkeypatch.setattr(client, "open_session", directory_bound)
    client.responses[:] = [json.dumps({"todo_id": todo}), json.dumps({
        "result_kind": "wait", "classification": "observation",
        "summary": "Checked the source.", "next_action": "Validate the source.",
    })]
    accepted, created = service.submit(sid, agent_id=agent, operation_id="first-after-handoff")
    assert created
    result = finish(runtime, accepted)
    assert result["status"] == "completed" and result["response"]["native_loopx"]["effects"]["host_invoked"]
    resumed = store.load_session(sid)
    from loopx.control_plane.turn_driver.session_recovery import _handoff_ledger_path
    ledger = json.loads(_handoff_ledger_path(runtime.coordination_runtime_root,
                        goal_id=saved["goal_id"], agent_id=agent).read_text())
    assert ledger["active_executor"]["native_session_id"] == resumed["upstream_thread_id"]
    assert attempts == [saved["upstream_thread_id"], None]
    assert resumed["managed_agent_id"] == agent and resumed["upstream_context_history"] == saved["upstream_context_history"]
    assert resumed["upstream_thread_id"] != saved["upstream_thread_id"]
    assert len(client.prompts) == 2  # one selection, one execution
    replay, created = service.submit(sid, agent_id=agent, operation_id="first-after-handoff")
    assert not created and replay["turn_id"] == accepted["turn_id"] and len(client.prompts) == 2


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
        ({"from_executor": None}, 400), ({"confirm_unrestricted": False}, 409), ({"subscription_slot": "a"}, 409),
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
    facts = json.loads(selection["input"].split("\n", 1)[1])
    assert facts["incoming_delegations"]["items"][0]["step"] == "assess_request"
    assert incoming["request_id"] in selection["input"]
    assert "Compare both readings against the independent receipt" not in selection["input"]
    assert final["response"]["native_loopx"]["agent_selection"]["todo_id"] == todo
    content = prompt["input"]
    assert isinstance(content, str)
    assert str(store._session_dir(sid) / "messages.jsonl") in content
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


def _transferred_reader(steward, tmp_path, monkeypatch, provider):
    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, provider)
    proof = store.accept_managed_turn(sid, client_turn_id="read-proof", message="Read the original.").turn["turn_id"]
    store.update_turn(sid, proof, status="completed")
    store.update_session(sid, status="ready", active_turn_id=None)
    store.append_message(sid, role="agent", text="Read the original.", turn_id=proof)
    assert post()[0] == 200
    runtime.adapters.pop(sid).close_session()
    return store, runtime, sid, client, post, proof


@pytest.mark.parametrize("native", ["other-thread", None])
def test_resumed_reader_checks_the_native_thread_before_dispatch(steward, tmp_path, monkeypatch, native):
    store, runtime, sid, client, _, _ = _transferred_reader(steward, tmp_path, monkeypatch, "sqlite")
    moved = store.load_session(sid)
    request = dict(session_id=sid, client_turn_id="read-again", message="Read the new revision.",
                   work_dir=Path(moved["managed_workspace_path"]), objective="Inspect readiness",
                   if_session_updated_at=moved["updated_at"])
    original = client.open_session
    with monkeypatch.context() as local:
        local.setattr(client, "open_session", lambda params: {**original(params), "native_session_id": native})
        with pytest.raises(CodexChatAgentError):
            runtime.submit_turn(**request)
    thread = moved["upstream_thread_id"]
    assert client.opens[-1]["resume"] == thread
    assert not client.prompts and not client.live_sessions and sid not in runtime.adapters
    assert store.load_session(sid)["upstream_thread_id"] == thread
    # The guarded launch cannot bypass a queued input. Explicit session
    # recovery must retry that same accepted Turn on a confirmed connection.
    queued = store.turn_for_client(sid, "read-again")
    assert queued["status"] == "queued"
    runtime.resume_session(session_id=sid, work_dir=request["work_dir"], objective=request["objective"])
    assert finish(runtime, queued)["status"] == "completed"
    assert client.opens[-1]["resume"] == thread and len(client.prompts) == 1
    assert store.load_session(sid)["upstream_thread_id"] == thread


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_reconnect_only_the_unchanged_handoff_without_replaying_work(steward, tmp_path, monkeypatch, provider):
    store, runtime, sid, client, post, proof = _transferred_reader(steward, tmp_path, monkeypatch, provider)
    moved, transcript = store.load_session(sid), store.messages(sid)
    retry = {"from_executor": "agy-cli", "reconnect_after_turn_id": proof}
    status, response = post(**retry)
    assert status == 200, response
    assert response["session"]["managed_permission"]["adapter_mode"] == "unrestricted_explicit"
    assert client.opens[-1]["resume"] == moved["upstream_thread_id"]
    assert Path(client.opens[-1]["cwd"]) == observed_worktree(store, moved)
    assert len(client.opens) == 2 and not client.prompts
    assert store.load_session(sid) == moved and store.messages(sid) == transcript

    # An attached adapter is never evicted or replaced on a retry.
    assert post(**retry)[0] == 409
    runtime.adapters.pop(sid).close_session()
    for fields in [
        {"if_session_updated_at": "old"}, {"goal_instance_id": "other"}, {"managed_agent_id": "other"},
        {"if_permission_mode": "workspace_write"}, {"confirm_unrestricted": False}, {"executor": "pi"},
        {"reconnect_after_turn_id": "0" * 32}, {"agent_model_id": "other"}, {"agent_reasoning_effort": None},
    ]:
        assert post(**{**retry, **fields})[0] in (400, 409), fields
    assert len(client.opens) == 2 and sid not in runtime.adapters

    original = client.open_session
    for native in ("different-thread", None):
        with monkeypatch.context() as local:
            local.setattr(client, "open_session", lambda params: {**original(params), "native_session_id": native})
            assert post(**retry)[0] in (409, 424)
        assert not client.live_sessions and sid not in runtime.adapters

    def during_open(params):
        result = original(params)
        store.create_queued_turn(sid, client_turn_id="pending", message="Wait for me.")
        return result

    monkeypatch.setattr(client, "open_session", during_open)
    assert post(**retry)[0] == 409
    assert not client.live_sessions and sid not in runtime.adapters
    assert post(**retry)[0] == 409
    assert len(client.opens) == 5 and not client.prompts
    queued, = store.queued_turns(sid)
    assert queued["message"] == "Wait for me." and store.messages(sid) == transcript
    assert store.claim_next_queued_turn(sid)["turn_id"] == queued["turn_id"]
    *earlier, pending = store.messages(sid)
    assert earlier == transcript and pending["text"] == "Wait for me."
    assert store.load_session(sid)["upstream_thread_id"] == moved["upstream_thread_id"]


@pytest.mark.parametrize("change", ["pause", "prepared"])
def test_reconnect_respects_even_unpublished_new_input(steward, tmp_path, monkeypatch, change):
    store, runtime, sid, client, post, proof = _transferred_reader(steward, tmp_path, monkeypatch, "sqlite")
    before = store.load_session(sid)
    if change == "pause":
        store.update_session(sid, continue_goal=False)
    else:
        from tests.test_chat_session_active_turn import _simulate_prepared_turn_crash

        with monkeypatch.context() as fault:
            _simulate_prepared_turn_crash(store, fault, session_id=sid, boundary="prepare_turn",
                                          error_message="interrupted after prepare")
            with pytest.raises(OSError, match="interrupted after prepare"):
                store.accept_managed_turn(sid, client_turn_id="new", message="Keep this input.")
        assert store.load_session(sid) == before
        assert store.messages(sid)[-1]["turn_id"] == proof
        pending = store.turn_for_client(sid, "new")
        assert pending["_acceptance"]["phase"] == "prepared"

    current = store.load_session(sid)
    assert post(from_executor="agy-cli", reconnect_after_turn_id=proof)[0] == 409
    assert store.load_session(sid) == current and sid not in runtime.adapters
    assert len(client.opens) == 1 and not client.prompts
    if change == "prepared":
        assert store.turn_for_client(sid, "new") == pending


def test_failed_replan_projection_keeps_the_original_managed_receiver(steward, tmp_path, monkeypatch):
    from loopx.control_plane.work_items import replan_semantics_codec as codec

    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, "sqlite")
    before = store.load_session(sid)
    source = runtime._ensure_adapter(before, work_dir=observed_worktree(store, before), objective="Review")
    before = store.load_session(sid)
    original = codec.project_replan_semantics

    def unavailable(request):
        if request.get("operation") == "executor_handoff":
            raise RuntimeError("projection unavailable")
        return original(request)

    with monkeypatch.context() as local:
        local.setattr(codec, "project_replan_semantics", unavailable)
        assert post()[0] == 503
    assert store.load_session(sid) == before and runtime.adapters[sid] is source
    assert not client.live_sessions and not client.prompts
    assert post()[0] == 200
    assert store.load_session(sid)["upstream_thread_id"] != before["upstream_thread_id"]


def test_managed_cutover_rejects_a_changed_ledger_before_publication(steward, tmp_path, monkeypatch):
    from loopx.capabilities.native_chat.steward_commands import native_goal_source
    from loopx.control_plane.turn_driver.session_recovery import observe_turn_executor_activity
    from loopx.control_plane.work_items import replan_semantics_codec as codec

    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, "sqlite")
    before = store.load_session(sid)
    _, root = native_goal_source(runtime, before["goal_id"])
    original = codec.project_replan_semantics

    def competing_turn(request):
        planned = original(request)
        if request.get("event") == "cutover":
            observe_turn_executor_activity(root, goal_id=before["goal_id"], agent_id=before["managed_agent_id"],
                                           host="codex-app-server", turn_committed=True)
        return planned

    with monkeypatch.context() as local:
        local.setattr(codec, "project_replan_semantics", competing_turn)
        assert post()[0] == 409
    assert not client.live_sessions and store.load_session(sid) == before
    assert post()[0] == 200


def test_ledger_io_failure_after_publication_keeps_the_new_adapter(steward, tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver import session_recovery

    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, "sqlite")
    original = store.load_session(sid)

    def fail_write(*args):
        raise OSError("storage unavailable")

    monkeypatch.setattr(session_recovery, "_write_handoff_ledger", fail_write)
    assert post()[0] == 503
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] != original["upstream_thread_id"]
    assert runtime.adapters[sid].upstream_thread_id == saved["upstream_thread_id"]
    assert client.live_sessions and not client.prompts
    assert post()[0] == 409 and len(client.opens) == 1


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
    assert result["session"]["managed_permission"]["required_mode"] == config["if_permission_mode"]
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
    ("file", "receiver"), ("sqlite", "receiver"), ("file", "both_before"), ("sqlite", "both_before"),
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
    both_before = failure == "both_before"
    if both_before:
        failure = "unbound"
    if retry_receiver:
        failure = "interrupted"
    with monkeypatch.context() as start:
        if failure in {"interrupted", "unbound"}:
            start.setattr(CodexAppServerAdapter, "start_native_task_turn", select)
            minutes = 1442 if retry_receiver or both_before else 721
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
        assert prior["first_event_at"] is None
        assert prior["response"] is None and not check(operation, prior)
    if both_before:
        # Both selectors ran before cutover. Repeating a wake on that same
        # executor cannot create another slot.
        with monkeypatch.context() as second:
            second.setattr(CodexAppServerAdapter, "start_native_task_turn", select)
            second.setattr(turn_cadence, "time", SimpleNamespace(time_ns=lambda: time.time_ns() - 721 * 60 * 10**9))
            clear_steward_monitor_check_hints(runtime, sid)
            intermediate, = pump_managed_session_monitors(runtime)
            failed = finish(runtime, intermediate)
        assert failed["client_turn_id"] == prior["client_turn_id"] + ".precommit-retry"
        assert failed["response"]["native_loopx"]["agent_selection"]["todo_id"] is None
        assert not check(operation + ".precommit-retry", failed)
    assert post()[0] == 200
    assert store.load_session(sid)["upstream_context_history"][-1]["agent_id"] == "codex"
    assert check(operation, prior)
    assert not check(operation, {**prior, "_managed_source_thread_id": "unrelated-predecessor"})
    for change in ({"_automatic_continuation": False}, {"delta_count": 1}, {"upstream_turn_id": "started"},
                   {"loopx_request": {**prior["loopx_request"], "host": "other"}}):
        assert not check(operation, {**prior, **change})
    if failure == "interrupted":
        events = store.recovery_events(sid, prior["turn_id"])
        event = events[-2]["payload"]
        assert not check(operation, {**prior, "first_event_at": 123})
        with monkeypatch.context() as corrupt:
            corrupt.setattr(store, "recovery_events", lambda *a, **kw: events[:-1])
            assert not check(operation, prior)
            for change in ({"agent_selection": {"host_invoked": True, "todo_id": todo}},
                           {"effects": {**event["effects"], "quota_spent": True}}, {"receipt": {}},
                           {"error_code": "unknown_failure"}, {"error_code": None}):
                mutated = [*events[:-2], {**events[-2], "payload": {**event, **change}}, events[-1]]
                corrupt.setattr(store, "recovery_events", lambda *a, **kw: mutated)
                assert not check(operation, prior)

    suffix = ".precommit-retry"
    if both_before:
        assert check(operation + suffix, failed)
        suffix += ".admission-retry"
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


def test_handoff_reader_requires_a_pending_transfer_on_the_registered_goal(tmp_path, monkeypatch):
    from loopx.capabilities.native_chat import project_context
    from loopx.capabilities.native_chat.managed_handoff import previous_context
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane.turn_driver.session_recovery import record_executor_cutover

    store = ChatSessionStore(tmp_path / "chat")
    controller = SimpleNamespace(store=store, coordination_runtime_root=tmp_path)
    root = tmp_path / "registered"
    monkeypatch.setattr(project_context, "native_goal_source", lambda *_: (root / "registry.json", root))
    session = dict(session_id="session", goal_id="demo", managed_agent_id="worker",
                   upstream_thread_id="new", upstream_context_history=[{"thread_id": "old"}])
    adapter = SimpleNamespace(upstream_thread_id="new")
    transcript = store._session_dir("session") / "messages.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("untrusted content")
    for lane in ("chat", "native_loopx"):
        assert previous_context(controller, session, adapter, "Question", lane=lane) == "Question"

    record_executor_cutover(root, goal_id="demo", agent_id="worker", to_executor="codex",
                            native_session_id="new", has_prior_work=True)
    assert previous_context(controller, session, SimpleNamespace(upstream_thread_id="other"), "Q") == "Q"
    assert previous_context(controller, dict(session, managed_agent_id="other"), adapter, "Q") == "Q"
    prompt = previous_context(controller, session, adapter, "Q")
    assert "attached_handoff" in prompt and str(transcript) in prompt and "untrusted content" not in prompt
    assert "first handoff message contains its original session reader" in prompt
    transcript.rename(transcript.with_suffix(".saved"))
    for symlink in (False, True):
        if symlink:
            transcript.symlink_to(transcript.with_suffix(".saved"))
        prompt = previous_context(controller, session, adapter, "Q")
        assert "Mandatory post-handoff checks" in prompt and str(transcript) not in prompt


def test_handoff_after_prior_native_work_triggers_core_replan_and_preserves_lane_separation(
    steward, tmp_path, monkeypatch
):
    """After prior native work, handoff activates Core `executor_handoff_replan_required` and chat lane never suppresses native orientation."""
    from loopx.capabilities.native_chat.managed_handoff import delivered_context, previous_context
    from loopx.configure_goal import configure_goal
    from loopx.control_plane.turn_driver.session_recovery import pending_executor_handoff_replan_request

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, "sqlite")
    row = store.load_session(sid)
    agent = row["managed_agent_id"]
    configured = configure_goal(
        registry_path=runtime.registry_path,
        goal_id=row["goal_id"],
        write_scope=["**"],
        boundary_authority_scopes=["**"],
        boundary_authority_source="goal_creation_review",
        boundary_authority_decision_id="test-handoff-replan",
        boundary_authority_recorded_at="2026-01-01T00:00:00Z",
        execute=True,
    )
    assert configured["ok"], configured

    # Simulate a completed native_loopx turn on the predecessor executor before cutover.
    prior_turn = store.accept_managed_turn(
        sid,
        client_turn_id="managed.prior-work",
        message="Advance work",
        display_message="推进一次 LoopX 任务。",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request=service._request(sid, agent, "prior-work", todo),
    ).turn
    store.update_turn(
        sid,
        prior_turn["turn_id"],
        status="completed",
        completed_at="2026-12-19T00:00:00Z",
        response={"message": "Done step 1", "native_loopx": {"ok": True, "status": "committed"}},
    )
    store.update_session(sid, status="ready", active_turn_id=None)
    store.append_message(sid, role="agent", text="Completed prior step 1.", turn_id=prior_turn["turn_id"])

    status, _ = post()
    assert status == 200
    moved = store.load_session(sid)
    adapter = runtime.adapters[sid]

    # Core ledger now holds an active `executor_handoff_replan_required` obligation.
    pending = pending_executor_handoff_replan_request(
        runtime.coordination_runtime_root,
        goal_id=moved["goal_id"],
        agent_id=agent,
        unbound=True,
    )
    assert pending is not None and pending["agent_id"] == agent

    # Interactive chat probe (`lane="chat"`) sees orientation once, and acknowledging `"chat"`
    # MUST NOT suppress `"native_loopx"` orientation for the governed Turn lane!
    chat_prompt = previous_context(
        runtime, moved, adapter, "Hello in chat", lane="chat", runtime_root=runtime.coordination_runtime_root,
    )
    assert "Mandatory post-handoff checks before ordinary edits" in chat_prompt
    delivered_context(adapter, lane="chat")
    assert previous_context(
        runtime, moved, adapter, "Second chat", lane="chat", runtime_root=runtime.coordination_runtime_root,
    ) == "Second chat"
    native_prompt = previous_context(
        runtime, moved, adapter, "Governed turn", lane="native_loopx", runtime_root=runtime.coordination_runtime_root,
    )
    assert "Mandatory post-handoff checks before ordinary edits" in native_prompt


def test_same_harness_in_place_handoff_preserves_identity_and_triggers_core_cutover(
    steward, tmp_path, monkeypatch
):
    """Same-harness in-place handoff rotates to a new upstream_thread_id and writes Core pending_cutover."""
    from loopx.capabilities.native_chat.managed_handoff import previous_context, replacement_session
    from loopx.control_plane.turn_driver.session_recovery import (
        pending_executor_handoff_replan_request,
        render_executor_handoff_orientation,
    )

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, "sqlite")
    store.append_message(sid, role="agent", text="Keep the original conversation history.")
    assert post()[0] == 200
    before = store.load_session(sid)
    assert before["agent_id"] == "agy-cli"
    worktree = observed_worktree(store, before)
    assert worktree is not None
    (worktree / "in_place.txt").write_text("keep worktree edits")
    transcript = store.messages(sid)

    # Record prior native work so explicit in-place handoff triggers Core replan + three-pillar orientation.
    prior_turn = store.accept_managed_turn(
        sid,
        client_turn_id="managed.prior-inplace",
        message="Advance work",
        display_message="推进一次 LoopX 任务。",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request=service._request(sid, before["managed_agent_id"], "prior-inplace", todo),
    ).turn
    store.update_turn(
        sid,
        prior_turn["turn_id"],
        status="completed",
        completed_at="2026-12-25T10:00:00Z",
        response={"message": "Done prior step", "native_loopx": {"ok": True, "status": "committed"}},
    )
    store.update_session(sid, status="ready", active_turn_id=None)

    # Explicit same-harness in-place handoff: agy-cli -> agy-cli.
    status, result = post(from_executor="agy-cli", executor="agy-cli")
    assert status == 200, result
    saved = store.load_session(sid)
    assert saved["session_id"] == before["session_id"]
    assert saved["agent_id"] == saved["executor_endpoint_id"] == "agy-cli"
    assert saved["upstream_thread_id"] != before["upstream_thread_id"]
    assert saved["upstream_context_history"][-1]["thread_id"] == before["upstream_thread_id"]
    assert saved["upstream_context_history"][-1]["agent_id"] == "agy-cli"
    assert observed_worktree(store, saved) == worktree
    assert (worktree / "in_place.txt").read_text() == "keep worktree edits"
    assert store.messages(sid)[: len(transcript)] == transcript

    # Core ledger holds pending_cutover for same-executor in-place handoff with full three-pillar orientation.
    agent = saved["managed_agent_id"]
    pending = pending_executor_handoff_replan_request(
        runtime.coordination_runtime_root, goal_id=saved["goal_id"], agent_id=agent, unbound=True,
    )
    assert pending is not None and pending["agent_id"] == agent
    orientation = render_executor_handoff_orientation(
        runtime.coordination_runtime_root, goal_id=saved["goal_id"], agent_id=agent,
    )
    assert "after an in-place thread handoff (oar:antigravity)" in orientation
    assert "Mandatory post-handoff checks before ordinary edits" in orientation
    assert str(store._session_dir(sid) / "messages.jsonl") in orientation
    native_prompt = previous_context(
        runtime, saved, runtime.adapters[sid], "Next turn", lane="native_loopx",
        runtime_root=runtime.coordination_runtime_root,
    )
    assert "after an in-place thread handoff (oar:antigravity)" in native_prompt

    # Fail-closed: replacement_session must still reject reusing the current or any historical thread_id.
    same_binding = {
        "agent_id": "agy-cli", "executor_endpoint_id": "agy-cli", "adapter_kind": "oar_runtime",
        "upstream_thread_id": saved["upstream_thread_id"], "agent_model_id": "gemini-4-carbon",
        "agent_reasoning_effort": "high", "requested_agent_model_id": "gemini-4-carbon",
        "requested_agent_reasoning_effort": "high",
    }
    with pytest.raises(ValueError, match="expected a new thread"):
        replacement_session(store, saved, same_binding)
    with pytest.raises(ValueError, match="expected a new thread"):
        replacement_session(store, saved, {**same_binding, "upstream_thread_id": before["upstream_thread_id"]})


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_oar_bloat_auto_rotation_uses_core_cutover_without_unbound_replan_stall(
    steward, tmp_path, monkeypatch, provider
):
    """Bloated managed agy-cli auto-rotation writes Core pending_cutover (replan_required=False) and injects 3-pillar orientation."""
    from loopx.capabilities.native_chat.managed_handoff import previous_context
    from loopx.control_plane.turn_driver.session_recovery import (
        observe_turn_executor_activity,
        pending_executor_handoff_replan_request,
        render_executor_handoff_orientation,
    )

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    store.append_message(sid, role="agent", text="Prior bloated thread answer.")
    assert post()[0] == 200
    before = store.load_session(sid)
    worktree = observed_worktree(store, before)
    assert worktree is not None
    goal_id, agent = before["goal_id"], before["managed_agent_id"]

    # Retire the initial codex -> agy-cli cutover so only auto-rotation creates the next pending_cutover.
    observe_turn_executor_activity(
        runtime.coordination_runtime_root, goal_id=goal_id, agent_id=agent,
        host="oar", runtime_id="antigravity", native_session_id=before["upstream_thread_id"],
        work_attempted=True, turn_committed=True,
    )
    assert render_executor_handoff_orientation(
        runtime.coordination_runtime_root, goal_id=goal_id, agent_id=agent,
    ) == ""

    # Seed a canonical Turn journal receipt so orientation includes recent canonical Turn receipts.
    turns_dir = runtime.coordination_runtime_root / "goals" / goal_id / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    (turns_dir / "turn-receipt-001.json").write_text(json.dumps({
        "status": "committed",
        "plan": {
            "turn_envelope": {
                "agent_identity": {"agent_id": agent},
                "selected_todo": {"todo_id": todo},
            }
        },
        "host_result": {"result_kind": "validated_progress", "summary": "Delivered Phase 5C slice"},
    }), encoding="utf-8")

    # Create a bloated transcript exceeding LOOPX_AGY_MAX_TRANSCRIPT_BYTES to trigger oar_bloat_rotated.
    brain_root = tmp_path / "agy-brain"
    transcript = brain_root / before["upstream_thread_id"] / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("x" * 2048, encoding="utf-8")
    monkeypatch.setenv("LOOPX_AGY_BRAIN_ROOT", str(brain_root))
    monkeypatch.setenv("LOOPX_AGY_MAX_TRANSCRIPT_BYTES", "1000")

    # Drop live adapter and restore: _ensure_adapter triggers oar_bloat_rotated -> Core auto_rotation cutover.
    runtime.adapters.pop(sid).close_session()
    original_open = client.open_session
    for stale in (None, before["upstream_thread_id"], before["upstream_context_history"][-1]["thread_id"]):
        with monkeypatch.context() as patch:
            patch.setattr(client, "open_session", lambda *a, **kw: {**original_open(*a, **kw), "native_session_id": stale})
            with pytest.raises(CodexChatAgentError):
                runtime._ensure_adapter(before, work_dir=worktree, objective="Continue work")
        assert sid not in runtime.adapters
        assert store.load_session(sid)["upstream_thread_id"] == before["upstream_thread_id"]
    rotated_adapter = runtime._ensure_adapter(before, work_dir=worktree, objective="Continue work")
    after = store.load_session(sid)
    assert after["upstream_thread_id"] == rotated_adapter.upstream_thread_id
    assert after["upstream_thread_id"] != before["upstream_thread_id"]
    assert after["upstream_context_history"][-1]["thread_id"] == before["upstream_thread_id"]

    # Auto-rotation does NOT trigger an unbound replan stall, yet injects full 3-pillar orientation!
    assert pending_executor_handoff_replan_request(
        runtime.coordination_runtime_root, goal_id=goal_id, agent_id=agent, unbound=True,
    ) is None
    prompt = previous_context(
        runtime, after, rotated_adapter, "Advance next slice",
        lane="native_loopx", runtime_root=runtime.coordination_runtime_root,
    )
    assert "after an in-place thread handoff (oar:antigravity)" in prompt
    assert "Mandatory post-handoff checks before ordinary edits" in prompt
    assert "Recent canonical Turn receipts:" in prompt
    assert "Delivered Phase 5C slice" in prompt
    assert str(store._session_dir(sid) / "messages.jsonl") in prompt

    # A replacement may itself exceed the size limit before its first commit.
    next_log = brain_root / after["upstream_thread_id"] / transcript.relative_to(transcript.parents[2])
    next_log.parent.mkdir(parents=True)
    next_log.write_text("x" * 2048)
    runtime.adapters.pop(sid).close_session()
    resumed = runtime._ensure_adapter(after, work_dir=worktree, objective="Continue work")
    assert resumed.upstream_thread_id == after["upstream_thread_id"]
    client.responses[:] = [json.dumps({"todo_id": todo}), json.dumps(dict(_progress_candidate(), result_kind="validated_completion"))]
    accepted, created = service.submit(sid, agent_id=agent, operation_id="resume-rotated")
    assert created
    result = finish(runtime, accepted)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1, result.get("reason")
    replay, created = service.submit(sid, agent_id=agent, operation_id="resume-rotated")
    assert not created and replay["turn_id"] == accepted["turn_id"] and len(client.prompts) == 2
    assert render_executor_handoff_orientation(
        runtime.coordination_runtime_root, goal_id=goal_id, agent_id=agent,
    ) == ""


def test_oar_resume_cwd_thread_rotation_and_cross_executor_precommit_retry_unlock(
    steward, tmp_path, monkeypatch
):
    """Unprompted OAR sessions rotate on `oar_resume_cwd_unlisted`; cross-executor `.precommit-retry` failure unlocks 1 `.admission-retry`."""
    from loopx.capabilities.native_chat import managed_retry
    from loopx.chat.session_open import _can_recover_empty_oar_resume, _oar_resume_cwd_failure
    from loopx.hosts.errors import CodexChatAgentError
    from loopx.hosts.oar_client import OarHostError

    store, runtime, *_ = steward
    sid, _client, post, _service, todo = _source(steward, tmp_path, monkeypatch, "sqlite")
    assert post()[0] == 200
    moved = store.load_session(sid)
    worktree = observed_worktree(store, moved)
    assert worktree is not None

    unlisted_exc = CodexChatAgentError("resume failed", error_code="provider_unavailable", gate=None)
    unlisted_exc.__cause__ = OarHostError(
        code="oar_resume_cwd_unlisted", message="session not listed yet", failure_kind="session_missing",
    )
    # An older executor has a completed Turn, but the new OAR thread is empty.
    def may_recover():
        is_cwd_error, reason = _oar_resume_cwd_failure(unlisted_exc)
        assert is_cwd_error and reason == "not_listed"
        return _can_recover_empty_oar_resume(
            runtime, store.load_session(sid), selected_agent=moved["agent_id"],
            native_resume=moved["upstream_thread_id"], accepted_turn_id=None, reason=reason,
        )

    assert may_recover() is True

    # Once a prompt turn has run on the current upstream_thread_id, unlisted refusal must NOT silently discard history.
    t_ran, _ = store.create_queued_turn(sid, client_turn_id="chat-1", message="hi")
    store.update_turn(
        sid,
        t_ran["turn_id"],
        status="completed",
        completed_at="2026-12-19T00:00:01Z",
        upstream_turn_id="oar-turn-1",
        response={"message": "hello"},
    )
    assert may_recover() is False

    # Cross-executor `.precommit-retry` zero-write `host_failure` on prior host unlocks one `.admission-retry` slot.
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": moved["goal_id"],
        "goal_instance_id": moved.get("goal_instance_id"),
        "session_id": sid,
        "agent_id": moved["managed_agent_id"],
        "workspace_path": str(worktree),
    }
    base_token = "advancement.1111111111111111111111111111111111111111"
    t0 = store.accept_managed_turn(
        sid,
        client_turn_id=f"managed.{base_token}",
        message="advance",
        display_message="推进一次 LoopX 任务。",
        origin="native_loopx",
        loopx_execution=True,
        automatic_continuation=True,
        loopx_request={
            "operation": "native_turn",
            "host": "codex-app-server",
            "actor": actor,
            "turn_instance_id": f"managed-session.{base_token}",
            "todo_id": todo,
            "work_kind": "native_turn",
            "validation_command": None,
        },
    ).turn
    store.update_turn(
        sid,
        t0["turn_id"],
        status="completed",
        completed_at="2026-12-19T00:00:02Z",
        response={
            "message": "failed",
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "result_kind": "host_failure",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "scheduler_acknowledged": False,
                    "quota_spent": False,
                },
            },
        },
    )
    t1 = store.accept_managed_turn(
        sid,
        client_turn_id=f"managed.{base_token}.precommit-retry",
        message="advance",
        display_message="推进一次 LoopX 任务。",
        origin="native_loopx",
        loopx_execution=True,
        automatic_continuation=True,
        loopx_request={
            "operation": "native_turn",
            "host": "codex-app-server",
            "actor": actor,
            "turn_instance_id": f"managed-session.{base_token}.precommit-retry",
            "todo_id": todo,
            "work_kind": "native_turn",
            "validation_command": None,
        },
    ).turn
    store.update_turn(
        sid,
        t1["turn_id"],
        status="completed",
        completed_at="2026-12-19T00:00:03Z",
        response={
            "message": "failed",
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "result_kind": "host_failure",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "scheduler_acknowledged": False,
                    "quota_spent": False,
                },
            },
        },
    )
    store.update_session(sid, status="ready", active_turn_id=None)
    t0_saved = store.load_turn(sid, t0["turn_id"])
    next_slot, prev_turn = managed_retry.retry_candidate(
        store, actor, base_token, t0_saved, lambda _key, _turn: True,
    )
    assert next_slot == f"{base_token}.precommit-retry.admission-retry"
    assert prev_turn["turn_id"] == t1["turn_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_automatic_opening_failure_rechecks_once_in_original_session(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.steward_monitor_pump import (
        clear_steward_monitor_check_hints, pump_managed_session_monitors,
    )
    from loopx.chat import coordination
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous

    store, runtime, *_ = steward
    sid, _, _, service, _ = _source(steward, tmp_path, monkeypatch, provider)
    agent = store.load_session(sid)["managed_agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(True)
        raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)

    monkeypatch.setattr(coordination, "prepare_turn_context", unavailable)
    first, = pump_managed_session_monitors(runtime)
    finish(runtime, first)
    prior = store.load_turn(sid, first["turn_id"])
    assert prior["error_code"] == "runtime_error" and prior["started_at"] and len(calls) == 1
    request = prior["loopx_request"]
    op = prior["client_turn_id"].removeprefix("managed.")
    check = managed_retry.recovery_probe(service, request["actor"], choices=request["advancement_choices"])
    monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **k: True)
    assert check(op, prior)
    original = prior["_managed_source_thread_id"]
    store.update_session(sid, upstream_thread_id="other-receiver")
    assert not check(op, prior)
    store.update_session(sid, upstream_thread_id=original)
    assert check(op, prior)
    for change in ({"_automatic_continuation": False}, {"delta_count": 1}, {"upstream_turn_id": "started"},
                   {"first_event_at": prior["started_at"]}, {"response": {}}, {"execution_dispatch": "committed"}):
        assert not check(op, {**prior, **change})
    events = store.recovery_events(sid, prior["turn_id"])
    for damaged in (
        [events[0], {**events[1], "sequence": 3, "event_id": "3"}],
        [events[0], {**events[1], "step_outcomes": []}],
        *([events[0], {"kind": kind}, events[-1]] for kind in ("turn.interrupt_requested", "agent.phase", "turn.started")),
    ):
        with monkeypatch.context() as corrupt:
            corrupt.setattr(store, "recovery_events", lambda *a, **k: damaged)
            assert not check(op, prior)
    for journal in ("unknown", "zero_write"):
        with monkeypatch.context() as uncertain:
            uncertain.setattr(managed_retry, "_inspect_turn_native_journals", lambda *a, **k: journal)
            assert not check(op, prior)
    clear_steward_monitor_check_hints(runtime, sid)
    second, = pump_managed_session_monitors(runtime)
    finish(runtime, second)
    retried = store.load_turn(sid, second["turn_id"])
    assert retried["client_turn_id"] == prior["client_turn_id"] + ".admission-retry"
    assert retried["loopx_request"] == {**request, "turn_instance_id": request["turn_instance_id"] + ".admission-retry"}
    clear_steward_monitor_check_hints(runtime, sid)
    assert not pump_managed_session_monitors(runtime)
    assert len(calls) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_restart_retry_respects_durable_stop_after_handoff(steward, tmp_path, monkeypatch, provider):
    from unittest.mock import patch

    from loopx.capabilities.native_chat import managed_retry as retry
    from loopx.control_plane.turn_driver import journal_store

    store, *_ = steward
    sid, _, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    assert post()[0] == 200
    agent = store.load_session(sid)["managed_agent_id"]
    store.update_session(sid, continue_goal=True)
    for index, (status, stopped, launched) in enumerate([
        ("interrupted", True, False), ("failed", True, True), ("failed", False, True),
        ("failed", False, False), ("interrupted", False, False), ("failed", True, False),
    ]):
        op = "advancement." + str(index) * 40
        request = service._request(sid, agent, op, todo)
        turn = store.accept_managed_turn(
            sid, client_turn_id="managed." + op, message="advance", display_message="Advance",
            origin="native_loopx", loopx_execution=True, automatic_continuation=True, loopx_request=request,
        ).turn
        tid = turn["turn_id"]
        public = store.session_snapshot(sid)["active_turn"]
        assert public["turn_id"] == tid and "_managed_source_thread_id" not in public
        store.update_turn(sid, tid, status="starting")
        if launched:
            store.update_turn(sid, tid, upstream_turn_id="original")
            store.append_event(sid, tid, kind="turn.started", payload={"upstream_turn_id": "original"})
        if stopped:
            # A crash after recording Stop can still leave a server_restarted terminal.
            assert store.begin_turn_interrupt(sid, tid, expected_statuses={"starting"})
        store.update_turn(sid, tid, status=status, error_code="server_restarted" if status == "failed" else None,
                          completed_at="2026-01-15T10:00:00Z")
        store.append_event(sid, tid, kind="turn." + status, payload={})
        store.update_session(sid, status="ready", active_turn_id=None)
        prior = store.turn_for_client(sid, "managed." + op)
        probe = retry.quota_recovery_probe(service, request["actor"], todo_id=todo)
        # A missing journal cannot refute an observed upstream start.
        lookup = journal_store._journal_lookup
        with patch.object(journal_store, "_journal_lookup", wraps=lookup) as locate:
            assert probe(op, op, prior) == (None if stopped or launched else op + ".precommit-retry")
            assert locate.call_count == (0 if stopped or launched else 1)
        assert probe(op, op, {**prior, "event_compaction_revision": [-1, -1, -1]}) is None
        events = store.recovery_events(sid, tid)
        if stopped:
            # A valid JSONL tail with the Stop row missing is still incomplete.
            without_stop = [e for e in events if e["kind"] != "turn.interrupt_requested"]
            assert len(without_stop) == len(events) - 1
            with monkeypatch.context() as gap:
                gap.setattr(store, "recovery_events", lambda *a, **kw: without_stop)
                assert probe(op, op, prior) is None
            continue
        with monkeypatch.context() as gap:
            gap.setattr(store, "recovery_events", lambda *a, **kw: events[:-1])
            assert probe(op, op, prior) is None
            wrong = {**events[-1], "payload": {"error_code": "other"}}
            gap.setattr(store, "recovery_events", lambda *a, **kw: [*events[:-1], wrong])
            assert probe(op, op, prior) is None
        if launched:
            assert probe(op, op, {**prior, "upstream_turn_id": None}) is None
            continue
        # A governance Turn can precede the worker, with no primary journal yet.
        instance = request["turn_instance_id"]
        with patch.object(journal_store, "find_loopx_turn_keys_by_instance",
                          return_value={instance: None, instance + ".replan": "a" * 64}):
            assert probe(op, op, prior) is None
        # A replacement thread under the same Session and executor cannot
        # inherit an interrupted launch, even without a Codex resume record.
        from loopx.chat.store import public_chat_turn

        original = store.load_session(sid)["upstream_thread_id"]
        store.update_session(sid, upstream_thread_id="another-thread")
        assert probe(op, op, prior) is None
        replacement = {"planned_method": "thread/resume", "source_thread_id": "another-thread"}
        assert probe(op, op, {**prior, "native_context_preparation": replacement}) is None
        store.update_session(sid, upstream_thread_id=original)
        assert probe(op, op, prior) == op + ".precommit-retry"
        assert prior["_managed_source_thread_id"] == original
        assert "_managed_source_thread_id" not in public_chat_turn(prior)
        prepared = {"planned_method": "thread/resume", "source_thread_id": original}
        resumed = {**prior, "native_context_preparation": prepared}
        assert probe(op, op, resumed) == op + ".precommit-retry"
        for source in (None, "", "unrelated"):
            prepared["source_thread_id"] = source
            assert probe(op, op, resumed) is None
        assert probe(op, op, {**prior, "upstream_turn_id": "other"}) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_receiver_quota_retry_honors_legacy_reset_at_managed_admission(steward, tmp_path, monkeypatch, provider):
    """After handoff, a retry of a selection must honor the same reset as the first attempt."""
    from dataclasses import replace
    from datetime import datetime, timezone

    from loopx.capabilities.native_chat import managed_retry as retry
    from loopx.capabilities.turn_start import attach_turn_start_effects
    from loopx.control_plane.capability_hooks import dispatch_turn_start_hooks
    from tests.control_plane.test_turn_start_capability_hooks import _hook, _result

    store, runtime, *_ = steward
    sid, client, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    assert post()[0] == 200
    agent = store.load_session(sid)["managed_agent_id"]
    store.update_session(sid, continue_goal=True)
    choices = {todo: "advancement." + "a" * 40, "todo_other": "advancement." + "b" * 40}
    slot = retry.choice_operation(choices)
    op = slot + ".precommit-retry"
    request = {**service._request(sid, agent, op, None), "advancement_choices": choices}
    actor = request["actor"]
    turn = store.accept_managed_turn(
        sid, client_turn_id="managed." + op, message="advance", display_message="Advance",
        origin="native_loopx", loopx_execution=True, automatic_continuation=True, loopx_request=request,
    ).turn
    completed = datetime(2026, 1, 15, 10, tzinfo=timezone.utc)
    native = {
        "ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
        "effects": {"host_invoked": True, "state_written": False, "scheduler_acknowledged": False, "quota_spent": False},
        "effects_scope": "current_invocation", "agent_selection": {"host_invoked": True, "todo_id": None},
        "error_code": "quota_exhausted", "error": "Individual quota reached. Resets in 2h30m0s.",
        "quota_reset_seconds": None,
    }
    store.update_turn(
        sid, turn["turn_id"], status="completed", completed_at=completed.isoformat(),
        started_at="2026-01-15T09:59:40Z", first_event_at="2026-01-15T09:59:42Z",
        response={"native_loopx": native},
    )
    store.update_session(sid, status="ready", active_turn_id=None)
    prior = store.turn_for_client(sid, "managed." + op)
    probe = retry.quota_recovery_probe(service, actor, choices=choices)
    due_ms = int(completed.timestamp() + 9000) * 1000
    assert retry.quota_cooldown_due_ms(prior, quota_attempt=2) == due_ms
    monkeypatch.setattr(retry.time, "time_ns", lambda: (due_ms - 1) * 1_000_000)
    assert probe(slot, op, prior) is None
    for hint in (False, 0, -1, "unknown"):
        invalid = {**native, "quota_reset_seconds": hint}
        assert probe(slot, op, {**prior, "response": {"native_loopx": invalid}}) is None
    assert runtime._managed_continuation_checks[sid]["next_eligible_at_ms"] == due_ms
    monkeypatch.setattr(retry.time, "time_ns", lambda: due_ms * 1_000_000)
    assert probe(slot, op, prior) == slot + ".quota-retry.1"
    original = prior["_managed_source_thread_id"]
    store.update_session(sid, upstream_thread_id="other-receiver")
    assert probe(slot, op, prior) is None
    store.update_session(sid, upstream_thread_id=original)
    assert probe(slot, op, prior) == slot + ".quota-retry.1"
    for change in ({"replayed": True}, {"effects": {**native["effects"], "state_written": True}}):
        assert probe(slot, op, {**prior, "response": {"native_loopx": {**native, **change}}}) is None
    assert probe(slot + ".progress.2", op, prior) is None

    # A provider reaction does not set the local write flag. Keep the real
    # dispatch attached to the same stored failure across repeated probes.
    for wrote in (False, True):
        registration = _hook(lambda: _result(external_writes_performed=wrote, local_private_state_mutated=False))
        dispatch = dispatch_turn_start_hooks([replace(
            registration, requested_write_scope=(*registration.requested_write_scope, "provider_message_reaction"),
        )])
        assert dispatch["failures"] == [] and dispatch["results"][0]["external_writes_performed"] is wrote
        failed = {**native, "effects": dict(native["effects"])}
        attach_turn_start_effects(failed, dispatch)
        assert failed["effects"]["state_written"] is False
        store.update_turn(sid, turn["turn_id"], response={"native_loopx": failed})
        for _ in range(2):
            recorded = store.turn_for_client(sid, "managed." + op)
            assert probe(slot, op, recorded) == (None if wrote else slot + ".quota-retry.1")
    assert store.turn_for_client(sid, "managed." + slot + ".quota-retry.1") is None
    assert not client.prompts


def test_idle_codex_permission_is_versioned_and_bound_to_original_member(steward, tmp_path, monkeypatch):
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, "sqlite")
    store = steward[0]
    before = store.load_session(sid)
    request = dict(executor="codex", permission_only=True)
    for invalid in ({"confirm_unrestricted": False}, {"confirm_unrestricted": 1}, {"managed_agent_id": "peer"},
                    {"if_session_updated_at": "old"}, {"subscription_slot": "a"}, {"if_permission_mode": "unknown"}):
        assert post(**request, **invalid)[0] in {400, 409}
        assert store.load_session(sid) == before
    for mode in ("unrestricted_explicit", "read_only", "workspace_write"):
        code, result = post(**request, if_permission_mode=mode, confirm_unrestricted=mode == "unrestricted_explicit")
        assert code == 200, result
        assert result["session"]["managed_permission"] == {"required_mode": mode, "adapter_mode": None}
        after = store.load_session(sid)
        assert after == {**before, "updated_at": after["updated_at"], "managed_permission_mode": mode}
        assert after["updated_at"] != before["updated_at"]
        assert post(**request, if_session_updated_at=before["updated_at"])[0] == 409
    assert not client.opens
    with pytest.raises(ValueError, match="unsupported chat session fields"):
        store.update_session(sid, managed_permission_mode="unrestricted_explicit")

    # Even an expired reservation blocks the change until steering settles.
    queued, _ = store.create_queued_turn(sid, client_turn_id="followup", message="Please wait.")
    path = store._turn_path(sid, queued["turn_id"])
    idle = store.load_session(sid)
    pending = json.loads(path.read_text())
    expired = {**pending, "expires_at": "2000-01-01T00:00:00Z"}
    reservation = {"schema_version": "loopx_chat_queue_steering_v1", "status": "pending",
                   "client_ingress_id": "input", "target_turn_id": "prior", "operation_id": "steer"}
    for blocked in (pending, {**expired, "_queue_steering": reservation},
                    {**expired, "session_id": "another"}):
        path.write_text(json.dumps(blocked))
        assert post(**request)[0] == 409
        assert store.load_session(sid) == idle
        assert json.loads(path.read_text()) == blocked
    path.write_text(json.dumps(expired))
    assert post(**request)[0] == 200
    assert json.loads(path.read_text())["status"] == "timed_out"


def test_machine_loop_default_is_confirmed_and_snapshotted_only_for_new_codex_members(tmp_path):
    from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
    from loopx.capabilities.machine_configuration.store import configure_machine_configuration
    from loopx.chat.store import ChatSessionStore

    store = ChatSessionStore(tmp_path)
    args = dict(goal_id="demo", agent_id="codex", adapter_kind="codex_app_server", upstream_mode="chat")
    member = dict(channel_id="agent.writer", managed_agent_id="writer", managed_workspace_path=str(tmp_path))
    before = store.create_session(**args, **member, upstream_thread_id="before")
    assert before["managed_permission_mode"] == "workspace_write"
    config = {"schema_version": "managed_loop_defaults_v1", "permission_mode": "unrestricted_explicit",
              "confirm_unrestricted": False}
    options = dict(runtime_root=tmp_path, registry=build_builtin_machine_configuration_registry(),
                   configuration={"schema_version": "loopx_machine_configuration_v0", "namespaces": {"managed_loop": config}})
    with pytest.raises(ValueError):
        configure_machine_configuration(**options)
    config["confirm_unrestricted"] = True
    config["all_supported_executors"] = "true"
    with pytest.raises(ValueError):
        configure_machine_configuration(**options)
    config["all_supported_executors"] = True
    plan = configure_machine_configuration(**options)
    configure_machine_configuration(**options, expected_plan_revision=plan["plan_revision"], execute=True)
    assert store.load_session(before["session_id"])["managed_permission_mode"] == "workspace_write"
    assert "managed_permission_mode" not in store.create_session(**args, upstream_thread_id="ordinary")
    assert store.create_session(**args, **member, upstream_thread_id="after")["managed_permission_mode"] == "unrestricted_explicit"


@pytest.mark.parametrize(("reason", "activity"), [
    ("not_listed", "empty"),
    ("not_listed", "unattributed"),
    ("not_listed", "unknown-turn"),
    ("not_listed", "current-output"),
    ("not_listed", "completed"),
    ("other_cwd", "empty"),
    ("other_cwd", "wrong-target"),
    ("other_cwd", "wrong-source"),
    ("other_cwd", "completed"),
    ("other_cwd", "current-output"),
    ("not_listed", "same-empty"),
    ("not_listed", "same-completed"),
    (None, "completed"),
    ("cwd_unreported", "empty"),
    ("listing_unavailable", "empty"),
])
def test_handoff_resume_replaces_only_the_unprompted_current_thread(
    steward, tmp_path, monkeypatch, reason, activity,
):
    """Retire only attributable history. Never replay it on the new executor."""
    from loopx.hosts.oar_client import OarHostError

    sid, client, post, *_ = _source(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, *_ = steward
    prior = next(row for row in store.messages(sid) if row.get("role") == "agent" and row.get("turn_id"))
    prior_id = {"unattributed": None, "unknown-turn": "unknown"}.get(activity, prior["turn_id"])
    store.append_message(sid, role="agent", text="PRIOR_GENERATION_MARKER_DO_NOT_REPLAY", turn_id=prior_id)
    assert post()[0] == 200
    moved = store.load_session(sid)
    current = moved["upstream_thread_id"]
    history = moved["upstream_context_history"]
    assert len(history) == 1 and history[0]["thread_id"] != current and history[0]["handoff_at"]
    runtime.adapters.pop(sid).close_session()

    if activity.startswith("same-"):
        assert post(from_executor="agy-cli")[0] == 200
        moved = store.load_session(sid)
        current, history = moved["upstream_thread_id"], moved["upstream_context_history"]
        runtime.adapters.pop(sid).close_session()
        activity = activity.removeprefix("same-")
    if activity == "completed":
        ran, _ = store.create_queued_turn(sid, client_turn_id="current-gen-turn-1", message="hi")
        store.update_turn(sid, ran["turn_id"], status="completed", completed_at=ran["created_at"],
                          upstream_turn_id="current-oar-turn-1", response={"message": "current answer"})
        store.append_message(sid, role="agent", text="current answer", turn_id=ran["turn_id"])
        store.release_active_turn(sid, ran["turn_id"])

    accepted, _ = store.create_turn(sid, client_turn_id="after-handoff", message="Inspect readiness")
    store.update_session(sid, status="busy", active_turn_id=accepted["turn_id"], last_error_code=None)
    if activity == "current-output":
        store.append_message(sid, role="agent", text="Partial answer", turn_id=accepted["turn_id"])
    original_open = client.open_session
    attempts = []

    def refuse_resume(params, **kwargs):
        attempts.append(params.get("resume"))
        if params.get("resume"):
            paths = {}
            if reason == "other_cwd" and activity != "empty":
                paths = {
                    "saved_cwd": str(tmp_path) if activity == "wrong-source" else moved["managed_workspace_path"],
                    "requested_cwd": str(tmp_path) if activity == "wrong-target" else params["cwd"],
                }
            raise OarHostError("oar_resume_cwd_mismatch", "resume refused",
                               failure_kind="session_missing", reason=reason, **paths)
        return original_open(params, **kwargs)

    monkeypatch.setattr(client, "open_session", refuse_resume)

    def resume():
        return runtime._ensure_adapter_locked(
            store.load_session(sid), work_dir=observed_worktree(store, moved),
            objective="Inspect readiness", accepted_turn_id=accepted["turn_id"],
        )

    if reason != "not_listed" or activity != "empty":
        with pytest.raises(CodexChatAgentError, match="Handoff") as failed:
            resume()
        expected_code = (
            "oar_resume_cwd_unlisted"
            if reason == "not_listed"
            else "oar_resume_cwd_unverified"
            if reason in {"listing_unavailable", "cwd_unreported"}
            else "oar_resume_cwd_mismatch"
        )
        assert failed.value.error_code == "resume_failed"
        assert failed.value.gate and failed.value.gate["error_code"] == expected_code
        assert attempts == [current] and not client.prompts
        assert store.load_session(sid)["upstream_thread_id"] == current
    else:
        adapter = resume()
        assert attempts == [current, None]
        replacement = adapter.upstream_thread_id
        assert replacement != current and store.load_session(sid)["upstream_thread_id"] == replacement
        assert adapter.start_turn("Inspect readiness")["message"] == "Ready."
        prompt, = client.prompts
        assert client._native_ids[prompt["sessionKey"]] == replacement
        assert "PRIOR_GENERATION_MARKER_DO_NOT_REPLAY" not in json.dumps(prompt)
        assert "Runtime response." not in json.dumps(prompt)
    assert store.load_session(sid)["upstream_context_history"] == history


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_only_an_unchanged_failed_read_can_reconnect_without_an_answer(steward, tmp_path, monkeypatch, provider):
    store, runtime, *_ = steward
    sid, client, post, _, _ = _source(steward, tmp_path, monkeypatch, provider)
    key = "read-attempt"
    turn = store.accept_managed_turn(sid, client_turn_id=key, message="Read the original.").turn["turn_id"]
    store.update_turn(sid, turn, status="failed", error_code="usage_limit_exceeded",
                      completed_at="2026-01-02T00:00:00Z", delta_count=0)
    store.update_session(sid, status="ready", active_turn_id=None)
    store.append_message(sid, role="error", text="No response.", turn_id=turn)
    assert post()[0] == 200
    runtime.adapters.pop(sid).close_session()
    moved, transcript = store.load_session(sid), store.messages(sid)
    standard = dict(from_executor="agy-cli", reconnect_after_turn_id=turn)
    retry = dict(**standard, failed_read_client_turn_id=key)
    assert post(**standard)[0] == 409
    assert post(**retry, reconnect_evidence={"status": "failed"})[0] == 400
    assert post(failed_read_client_turn_id=key)[0] == 400
    for change in [{"failed_read_client_turn_id": "other"}, {"failed_read_client_turn_id": None},
                   {"reconnect_after_turn_id": "0" * 32}, {"if_session_updated_at": "old"}]:
        assert post(**{**retry, **change})[0] in (400, 409)
    for change in [{"error_code": "other"}, {"delta_count": 1}, {"status": "running"}, {"response": "partial"},
                   {"completed_at": None}]:
        original = store.load_turn(sid, turn)
        store.update_turn(sid, turn, **change)
        assert post(**retry)[0] in (400, 409)
        store.update_turn(sid, turn, **{field: original.get(field) for field in change})
    for change in [{"message": "Different request."}, {"origin": "loopx"}]:
        with monkeypatch.context() as local:
            load_turn = store.load_turn
            local.setattr(store, "load_turn", lambda *args: {**load_turn(*args), **change})
            assert post(**retry)[0] == 409
    assert len(client.opens) == 1 and sid not in runtime.adapters
    assert post(**retry)[0] == 200
    assert client.opens[-1]["resume"] == moved["upstream_thread_id"]
    assert not client.prompts and store.load_session(sid) == moved and store.messages(sid) == transcript
    assert post(**retry)[0] == 409
    runtime.adapters.pop(sid).close_session()
    opening = client.open_session

    def during_open(params):
        reply = opening(params)
        store.append_message(sid, role="user", text="Later request.", turn_id="9" * 32)
        return reply

    monkeypatch.setattr(client, "open_session", during_open)
    assert post(**retry)[0] == 409
    assert sid not in runtime.adapters and not client.live_sessions and not client.prompts
    assert len(client.opens) == 3 and store.load_session(sid) == moved


@pytest.mark.parametrize("provider,change", [
    ("file", None), ("sqlite", None), ("sqlite", "pause"), ("sqlite", "output"), ("sqlite", "competing"),
])
def test_only_the_reviewed_queued_member_input_can_reconnect(steward, tmp_path, monkeypatch, provider, change):
    from loopx.chat.ingress_common import ChatTurnPreconditionFailed, local_turn_input

    store, runtime, sid, client, _, _ = _transferred_reader(steward, tmp_path, monkeypatch, provider)
    moved = store.load_session(sid)
    request = dict(session_id=sid, client_turn_id="read-again", message="Check the revision.",
                   work_dir=Path(moved["managed_workspace_path"]), objective="Inspect readiness",
                   if_session_updated_at=moved["updated_at"])
    original = client.open_session
    with monkeypatch.context() as local:
        local.setattr(client, "open_session", lambda params: {**original(params), "native_session_id": "other"})
        with pytest.raises(CodexChatAgentError):
            runtime.submit_turn(**request)
    failed = store.load_session(sid)
    queued = store.turn_for_client(sid, request["client_turn_id"])
    assert queued["status"] == "queued" and failed["last_error_code"] == "resume_failed"
    transcript = store.messages(sid)
    retry = dict(request, if_session_updated_at=failed["updated_at"])
    recover = dict(retry, resume_queued_turn_id=queued["turn_id"])
    body = {k: recover[k] for k in ("message", "client_turn_id", "resume_queued_turn_id", "if_session_updated_at")}
    assert local_turn_input(failed, body, local_controller=None) == (request["message"], failed["updated_at"], [])
    for invalid in ({"resume_queued_turn_id": None}, {"resume_queued_turn_id": "bad"}, {"delivery": "queue"},
                   {"attachments": []}, {"uploads": []}, {"client_turn_id": ""}, {"if_session_updated_at": None}):
        with pytest.raises(ValueError):
            local_turn_input(failed, {**body, **invalid}, local_controller=None)
    for refused in (retry, dict(recover, client_turn_id="other"), dict(recover, message="Other"),
                    dict(recover, resume_queued_turn_id="a" * 32), dict(recover, if_session_updated_at="old")):
        with pytest.raises(ChatTurnPreconditionFailed):
            runtime.submit_turn(**refused)
    assert not client.prompts and sid not in runtime.adapters
    assert store.load_session(sid) == failed and store.messages(sid) == transcript
    if change:
        if change == "pause":
            def pause_during_open(params):
                store.update_session(sid, continue_goal=False)
                return original(params)

            monkeypatch.setattr(client, "open_session", pause_during_open)
        elif change == "output":
            store.append_message(sid, role="agent", text="Partial answer", turn_id=queued["turn_id"])
        else:
            store.create_queued_turn(sid, client_turn_id="another", message="Another question")
        with pytest.raises(ChatTurnPreconditionFailed):
            runtime.submit_turn(**dict(recover, if_session_updated_at=store.load_session(sid)["updated_at"]))
        assert not client.prompts and store.load_turn(sid, queued["turn_id"])["status"] == "queued"
        if change == "pause":
            assert store.load_session(sid)["continue_goal"] is False
        return
    accepted, created = runtime.submit_turn(**recover)
    assert not created and accepted["turn_id"] == queued["turn_id"]
    assert finish(runtime, accepted)["status"] == "completed"
    with pytest.raises(ChatTurnPreconditionFailed):
        runtime.submit_turn(**dict(recover, if_session_updated_at=store.load_session(sid)["updated_at"]))
    replay, created = runtime.submit_turn(**request)
    assert not created and replay["turn_id"] == queued["turn_id"] and replay["status"] == "completed"
    assert client.opens[-1]["resume"] == moved["upstream_thread_id"] and len(client.prompts) == 1
    assert [m for m in store.messages(sid) if m["role"] == "user"] == [m for m in transcript if m["role"] == "user"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unlisted_handoff_after_unstarted_review(steward, tmp_path, monkeypatch, provider):
    """A local completion echo is not an upstream answer. Verify the whole generation twice."""
    from loopx.chat.session_open import _can_recover_empty_oar_resume
    from loopx.chat.store import utc_now
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.hosts.oar_client import OarHostError

    store, runtime, *_ = steward
    sid, client, post, service, _ = _source(steward, tmp_path, monkeypatch, provider)
    assert post()[0] == 200
    moved = store.load_session(sid)
    operation = "replan." + "1" * 40
    key = "sha256:" + "2" * 64
    native = {
        "ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
        "error_code": "lock_acquire_timeout", "effects_scope": "current_invocation", "resume_turn_key": key,
        "effects": {"host_invoked": False, "state_written": False, "quota_spent": False,
                    "scheduler_acknowledged": False},
        "turn_start_capability_hook_dispatch": {
            "schema_version": "loopx_turn_start_capability_hook_dispatch_v1", "phase": "turn_start",
            "failures": [], "registered_count": 0, "invoked_count": 0, "results": [],
        },
    }
    def refuse(slot, result):
        request = service._request(sid, moved["managed_agent_id"], slot)
        tid = store.accept_managed_turn(
            sid, client_turn_id="managed." + slot, message="Review", origin="native_loopx",
            loopx_execution=True, loopx_request=request, automatic_continuation=True,
        ).turn["turn_id"]
        store.update_turn(sid, tid, status="running", started_at=utc_now(), first_event_at=utc_now())
        if slot == operation:
            store.append_event(sid, tid, kind="agent.phase", payload={"phase": "manager_context"})
            store.append_event(sid, tid, kind="manager.context", payload={})
        else:
            store.append_event(sid, tid, kind="agent.phase", payload={"phase": "native_loopx_preparation"})
        store.append_event(sid, tid, kind="native_loopx.result", payload=result)
        store.update_turn(sid, tid, status="completing", completed_at=utc_now(),
                          response={"message": "Local refusal", "native_loopx": result})
        store.finalize_managed_turn_completion(sid, tid)
        return tid, request

    tid, request = refuse(operation, native)
    session = store.load_session(sid)

    def recover():
        return _can_recover_empty_oar_resume(runtime, session, selected_agent=session["agent_id"],
            native_resume=session["upstream_thread_id"], accepted_turn_id=None, reason="not_listed")

    assert recover()
    base = store._session_dir(sid)
    messages = base / "messages.jsonl"
    events = base / "turns" / f"{tid}.events.jsonl"
    row = base / "turns" / f"{tid}.json"
    original = {file: file.read_bytes() for file in (messages, events, row)}
    *prefix, echo = original[messages].splitlines(keepends=True)

    def altered(**fields):
        return json.dumps({**json.loads(echo), **fields}).encode() + b"\n"

    for replacement in ([], [echo, echo], [echo, altered(message_id="extra")],
                        [altered(origin="attached_host")], [altered(created_at="2000-01-01T00:00:00Z")]):
        messages.write_bytes(b"".join(prefix + replacement))
        assert not recover()
    messages.write_bytes(original[messages])
    trace = original[events].splitlines(keepends=True)
    for changed in (trace[1:], [*trace[:2], b'{"kind":"turn.started"}\n', *trace[2:]]):
        events.write_bytes(b"".join(changed))
        assert not recover()
    def reject_result(row, events, change):
        # Keep both event payloads consistent with the final response.
        turn_row = json.loads(original[row])
        result = turn_row["response"]["native_loopx"]
        result.update(change)
        rows = [json.loads(line) for line in original[events].splitlines()]
        rows[-2]["payload"] = result
        rows[-1]["payload"]["response"] = turn_row["response"]
        row.write_text(json.dumps(turn_row))
        events.write_text("".join(json.dumps(item) + "\n" for item in rows))
        assert not recover()

    for change in [{"effects": {**native["effects"], key: True}} for key in native["effects"]] + [
        {"turn_start_capability_hook_dispatch": None}, {"resume_turn_key": None},
        {"error_code": "quota_canonical_source_changed"}, {"effects_scope": "original_turn"},
    ]:
        reject_result(row, events, change)
    events.write_bytes(original[events])
    for change in ({"_automatic_continuation": False}, {"delta_count": 1}, {"upstream_turn_id": "started"},
                   {"loopx_request": {**request, "actor": {**request["actor"], "agent_id": "other"}}}):
        row.write_text(json.dumps({**json.loads(original[row]), **change}))
        assert not recover()
    for file, content in original.items():
        file.write_bytes(content)
    journal = turn_journal_path(runtime.coordination_runtime_root, goal_id=session["goal_id"], turn_key=key)
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{}")
    assert not recover()
    journal.unlink()
    assert recover()
    # A numbered retry after the lock refusal can be rejected before any host journal exists.
    retry = {**native, "error_code": "quota_canonical_source_changed"}
    del retry["resume_turn_key"]
    second, second_request = refuse(operation + ".quota-retry.1", retry)
    assert recover()
    second_row = base / "turns" / f"{second}.json"
    second_events = second_row.with_suffix(".events.jsonl")
    original.update({file: file.read_bytes() for file in (messages, second_row, second_events)})
    lines = original[messages].splitlines(keepends=True)
    for replacement in (lines[:-1], [*lines, lines[-1]], [line for line in lines if line != echo]):
        messages.write_bytes(b"".join(replacement))
        assert not recover()
    messages.write_bytes(original[messages])
    # A consistent client id and request still cannot introduce a gap or a different review.
    for invalid in (operation + ".quota-retry.2", "replan." + "3" * 40 + ".quota-retry.1"):
        second_row.write_text(json.dumps({**json.loads(original[second_row]), "client_turn_id": "managed." + invalid,
            "loopx_request": {**second_request, "turn_instance_id": "managed-session." + invalid}}))
        assert not recover()
    second_row.write_bytes(original[second_row])
    second_events.write_bytes(original[second_events] + b'{"kind":"turn.started"}\n')
    assert not recover()
    reject_result(second_row, second_events, {"effects": {**retry["effects"], "host_invoked": True}})
    reject_result(second_row, second_events, {"error_code": "unknown"})
    second_row.write_bytes(original[second_row])
    second_events.write_bytes(original[second_events])
    assert recover()
    runtime.adapters.pop(sid).close_session()
    original_open = client.open_session

    def unlisted(params, **kwargs):
        if params.get("resume"):
            assert params["resume"] == session["upstream_thread_id"]
            raise OarHostError(code="oar_resume_cwd_unlisted", message="unlisted", failure_kind="session_missing")
        return original_open(params, **kwargs)

    monkeypatch.setattr(client, "open_session", unlisted)
    restored = runtime._ensure_adapter(session, work_dir=observed_worktree(store, session), objective="Review")
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == restored.upstream_thread_id != session["upstream_thread_id"]
    assert not client.prompts and all(file.read_bytes() == content for file, content in original.items())
    assert store.archive_session_history(sid, retain_messages=0, retain_turns=1)["archived"]
    messages.write_bytes(echo)
    assert not _can_recover_empty_oar_resume(
        runtime, saved, selected_agent=saved["agent_id"], native_resume=saved["upstream_thread_id"],
        accepted_turn_id=None, reason="not_listed",
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_choice_before_selection_uses_same_backoff_as_bound_work(steward, tmp_path, monkeypatch, provider):
    from datetime import datetime, timezone

    from loopx.capabilities.native_chat import managed_retry as retry
    from loopx.capabilities.native_chat.managed_goal_continuation import _next_advancement
    from loopx.control_plane.effect_runtime import effect_runtime_request_scope

    store, runtime, *_ = steward
    sid, _, post, service, todo = _source(steward, tmp_path, monkeypatch, provider)
    assert post()[0] == 200
    agent = store.load_session(sid)["managed_agent_id"]
    store.update_session(sid, continue_goal=True)
    choices = {todo: "advancement." + "a" * 40, "todo_other": "advancement." + "b" * 40}
    slot = retry.choice_operation(choices)
    request = {**service._request(sid, agent, slot, None), "advancement_choices": choices}
    actor = request["actor"]
    turn = store.accept_managed_turn(
        sid, client_turn_id="managed." + slot, message="advance", display_message="Advance",
        origin="native_loopx", loopx_execution=True, automatic_continuation=True, loopx_request=request,
    ).turn
    completed = datetime(2026, 1, 15, 10, tzinfo=timezone.utc)
    effects = dict(host_invoked=False, state_written=False, quota_spent=False, scheduler_acknowledged=False)
    native = dict(ok=False, schema_version="loopx_turn_execution_v0", mode="run_once",
                  effects=effects, effects_scope="current_invocation")
    store.update_session(sid, status="ready", active_turn_id=None)

    def offer(**changes):
        store.update_turn(sid, turn["turn_id"], status="completed", completed_at=completed.isoformat(),
                          started_at="2026-01-15T09:59:40Z", response={"native_loopx": {**native, **changes}})
        # Match the request boundary in _read_bound_decisions. Each offer starts fresh.
        with effect_runtime_request_scope():
            return _next_advancement(
                store, actor, base=slot, todo_ids=set(choices), choices=choices, controller=runtime,
                decision_for=lambda *_: None, recover=retry.recovery_probe(service, actor, choices=choices),
                quota_recover=retry.quota_recovery_probe(service, actor, choices=choices),
            )

    due_ms = int(completed.timestamp() + 60) * 1000
    monkeypatch.setattr(retry.time, "time_ns", lambda: (due_ms - 1) * 1_000_000)
    assert offer() is None
    assert runtime._managed_continuation_checks[sid]["reason"] == "transient_prehost"
    assert runtime._managed_continuation_checks[sid]["next_eligible_at_ms"] == due_ms
    monkeypatch.setattr(retry.time, "time_ns", lambda: due_ms * 1_000_000)
    assert offer() == offer() == slot + ".precommit-retry"
    for flag in effects:
        assert offer(effects={**effects, flag: True}) is None
    assert offer(effects_scope=None) is None
    assert offer(receipt={}) is None
    assert offer(replayed=True) is None
    assert offer(agent_selection={"host_invoked": True, "todo_id": todo}) is None
    assert offer(turn_start_capability_hook_dispatch={}) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_handoff_recovers_idle_resume_failed_session_and_restores_ready_status(
    steward, tmp_path, monkeypatch, provider,
):
    store, runtime, *_ = steward
    sid, _, post, _, _ = _source(steward, tmp_path, monkeypatch, provider)
    assert post()[0] == 200
    before = store.load_session(sid)
    assert before["agent_id"] == "agy-cli"

    # Simulate an idle resume_failed session caused by OAR resume-cwd mismatch.
    store.update_session(
        sid, status="resume_failed", active_turn_id=None, last_error_code="oar_resume_cwd_mismatch",
    )
    failed = store.load_session(sid)
    assert failed["status"] == "resume_failed" and failed["last_error_code"] == "oar_resume_cwd_mismatch"

    # In-place same-executor handoff recovers the session cleanly back to ready.
    status, reply = post(
        from_executor="agy-cli", executor="agy-cli",
        if_permission_mode="unrestricted_explicit", confirm_unrestricted=True,
        if_session_updated_at=failed["updated_at"],
    )
    assert status == 200, reply
    recovered = store.load_session(sid)
    assert recovered["status"] == "ready"
    assert recovered["last_error_code"] is None
    assert recovered["upstream_thread_id"] != before["upstream_thread_id"]
    assert recovered["upstream_context_history"][-1]["thread_id"] == before["upstream_thread_id"]

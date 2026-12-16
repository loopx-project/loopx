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
    client.responses[:] = [json.dumps({"result_kind": "wait", "classification": "observation",
                                      "summary": "Checked the source.", "next_action": "Validate the source."})]
    accepted, created = service.submit(sid, agent_id=saved["managed_agent_id"],
                                       operation_id="resume-after-handoff", todo_id=todo)
    assert created
    final = finish(runtime, accepted)
    assert final["status"] == "completed", final.get("error")
    assert final["response"]["native_loopx"]["effects"]["host_invoked"]
    prompt, = client.prompts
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

"""Real Goal, Inbox receipts and native Chat with only the Codex transport simulated."""
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat import managed_inbox_read as inbox
from loopx.control_plane.collaboration.peers import request
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _read_pages(opening):
    reader = opening["command"]
    raw = bytearray()
    while reader:
        part = json.loads(subprocess.check_output(shlex.split(reader), timeout=30))
        assert part["ok"] and part["sha256"] == opening["sha256"]
        assert part["offset"] == len(raw)
        raw.extend(part["content"].encode())
        assert len(raw) == (part["total_bytes"] if part["eof"] else part["next_offset"])
        reader = None if part["eof"] else part["next_command"]
    assert hashlib.sha256(raw).hexdigest() == opening["sha256"].removeprefix("sha256:")
    return json.loads(raw)


def _worker_inbox(prompt):
    """Resolve only the Inbox actually offered to this worker, including a paged opening."""
    _, marker, body = prompt.partition("# Manager Inbox\n")
    assert marker
    opening = json.loads(body.split("\n```json\n", 1)[1].split("\n```", 1)[0])
    return json.dumps(_read_pages(opening) if opening.get("read_complete") is False else opening)


def _deliver(runtime, actor, *, allow_workspace=False):
    registry = json.loads(runtime.registry_path.read_text())
    goal = next(row for row in registry["goals"] if row["id"] == actor["goal_id"])
    goal["coordination"]["registered_agents"].append("peer")
    if allow_workspace:
        goal["coordination"]["write_scope"] = ["**"]
    runtime.registry_path.write_text(json.dumps(registry))
    return request(runtime.coordination_runtime_root, runtime.registry_path, actor["goal_id"], "peer",
                   actor["agent_id"], "review-request", {
                       "schema_version": "collaboration_brief_v0", "purpose": "Check the retained artifact",
                       "context": "Compare both readings against the independent receipt",
                       "constraints": [], "inputs": [], "acceptance": ["Return actual findings"],
                       "return_requirement": "Return to the original requester",
                   })


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("replan", [True, False])
def test_required_read_reaches_the_worker_without_writable_control_state(steward, tmp_path, monkeypatch, provider, replan):
    from loopx.configure_goal import configure_goal

    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    sid, goal, agent = session["session_id"], actor["goal_id"], actor["agent_id"]
    if replan:
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal,
                              execution_replan_after_turns=1, execute=True)["ok"]
        first, _ = service.submit(sid, agent_id=agent, operation_id="advance", todo_id=todo)
        assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
        cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--text", "Check the next artifact",
            "--action-kind", "validate", "--claimed-by", agent, "--execute")
    incoming = _deliver(runtime, actor, allow_workspace=True)
    before = capture.stat().st_size
    turn, _ = service.submit(sid, agent_id=agent, operation_id="check-inbox", todo_id=None if replan else todo)
    result = finish(runtime, turn)
    assert result["status"] == "completed", result.get("error")
    calls = [json.loads(line) for line in capture.read_bytes()[before:].splitlines()]
    invocation, = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert invocation["sandboxPolicy"]["type"] == "workspaceWrite"
    if replan:
        assert not result["response"]["native_loopx"]["effects"]["quota_spent"]
    text = _worker_inbox(invocation["input"][0]["text"])
    assert incoming["request_id"] in text
    assert "Compare both readings against the independent receipt" in text
    replay, _ = service.submit(sid, agent_id=agent, operation_id="check-inbox", todo_id=None if replan else todo)
    assert replay["turn_id"] == turn["turn_id"]
    assert "Compare both readings against the independent receipt" not in json.dumps(result["response"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_choice_sees_only_the_bounded_incoming_agenda_before_worker_read(
    steward, tmp_path, monkeypatch, provider,
):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    import sys

    service, session, actor, first, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    goal, agent = actor["goal_id"], actor["agent_id"]
    sid = session["session_id"]
    second = cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
                 "--text", "Compare retained artifact", "--action-kind", "validate", "--validation-command-json",
                 json.dumps([sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').exists()"]),
                 "--execute")["todo_id"]
    incoming = _deliver(runtime, actor, allow_workspace=True)
    start = CodexAppServerAdapter.start_native_task_turn
    prompts, reads = [], []
    original = inbox.read_inbox

    def read(*args, **kwargs):
        reads.append(len(prompts))
        return original(*args, **kwargs)

    monkeypatch.setattr(inbox, "read_inbox", read)

    def observe(adapter, prompt, sink, policy, **kwargs):
        if not prompts:
            prompts.append(prompt)
            with adapter.session._launch_guard():
                assert policy["type"] == "readOnly"
                return {"message": json.dumps({"todo_id": second})}
        prompts.append(prompt)
        return start(adapter, prompt, sink, policy, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", observe)
    turn, _ = service.submit(sid, agent_id=agent, operation_id="choose-from-inbox")
    result = finish(runtime, turn)
    assert result["status"] == "completed", result.get("error")
    selection, task = prompts
    assert reads == [1]
    facts = json.loads(selection.split("\n", 1)[1])
    assert incoming["request_id"] in selection and "Check the retained artifact" in selection
    assert facts["incoming_delegations"]["items"][0]["step"] == "assess_request"
    assert "Compare both readings against the independent receipt" not in selection
    assert "Compare both readings against the independent receipt" in _worker_inbox(task)
    assert first != second and second in task


def _with_actions(runtime, actions, *, kind="validated_completion"):
    fake = Path(runtime.codex_bin)
    before = repr(json.dumps({"result_kind": kind}))[:-2]
    source = fake.read_text()
    assert before in source
    extra = repr(json.dumps({"inbox_actions": actions}))[2:-2]
    fake.write_text(source.replace(before, before + ', ' + extra, 1))


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("env_offline, host_config, expected_network", [
    (False, {}, True),
    (True, {}, False),
    (False, {"default_permissions": "isolated", "permissions": {"isolated": {"network": {"enabled": False}}}}, False),
])
def test_managed_receiver_can_act_on_the_request_delivered_to_this_turn(
    steward, tmp_path, monkeypatch, provider, env_offline, host_config, expected_network,
):
    from loopx.capabilities.manager_context.tracking import query

    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    fake = Path(runtime.codex_bin)
    fake.write_text(fake.read_text().replace('    elif method == "turn/start":',
        f'    elif method == "config/read":\n        result = {{"config": {host_config!r}}}\n    elif method == "turn/start":'))
    # Only the scripted transport observes this simulated host capability.
    from loopx.capabilities.native_chat import codex_adapter

    if env_offline:
        monkeypatch.setenv("LOOPX_OFFLINE", "1")
    else:
        monkeypatch.setattr(codex_adapter, "host_network_sandbox_disabled", lambda: False)
    incoming = _deliver(runtime, actor, allow_workspace=True)
    rid = incoming["request_id"]
    private_reason = "The current check also verifies the retained source."
    _with_actions(runtime, [{
        "request_id": rid, "decision": "adopt", "reason": private_reason,
        "link_current_todo": True, "phase": "conclusion", "reply_text": "Both readings agree.",
    }])
    before = capture.stat().st_size
    args = dict(agent_id=actor["agent_id"], operation_id="receive-request", todo_id=todo)
    turn, _ = service.submit(session["session_id"], **args)
    result = finish(runtime, turn)
    assert result["status"] == "completed", result.get("error")
    assert result["response"]["native_loopx"]["status"] == "committed"
    call, = [call["params"] for line in capture.read_bytes()[before:].splitlines()
             if (call := json.loads(line))["method"] == "turn/start"]
    assert call["sandboxPolicy"]["networkAccess"] is expected_network
    assert f"networkAccess={json.dumps(expected_network)}" in call["input"][0]["text"]
    assert "default_permissions" not in call["sandboxPolicy"]
    assert str(runtime.coordination_runtime_root) not in call["sandboxPolicy"]["writableRoots"]
    assert "inbox_actions" in call["input"][0]["text"]
    assert result["response"]["native_loopx"]["receiver_followthrough"] == {
        "decisions": 1, "linked": 1, "queued": 1, "unconfirmed": 0,
    }
    assert private_reason not in json.dumps(result["response"])
    assert private_reason not in json.dumps(runtime.store.events_after(session["session_id"], turn["turn_id"], None))
    replay, created = service.submit(session["session_id"], **args)
    assert not created and replay["turn_id"] == turn["turn_id"]
    row, = query(runtime.coordination_runtime_root, runtime.registry_path, goal_ids=[actor["goal_id"]],
                 owner_scope=True, request_id=rid)["rows"]
    assert row["decision"]["status"] == "adopt"
    assert row["decision"]["reason"] == private_reason
    assert [item["todo_id"] for item in row["linked_todos"]] == [todo]
    assert [reply["phase"] for reply in row["return_replies"]] == ["conclusion"]


def test_replan_can_return_an_adopted_request_after_reopening_the_session(steward, tmp_path, monkeypatch):
    from loopx.configure_goal import configure_goal
    from loopx.capabilities.manager_context.tracking import query

    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    sid, goal, agent = session["session_id"], actor["goal_id"], actor["agent_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal,
                          execution_replan_after_turns=1, execute=True)["ok"]
    rid = _deliver(runtime, actor, allow_workspace=True)["request_id"]
    fake = Path(runtime.codex_bin)
    initial = fake.read_text()
    _with_actions(runtime, [{"request_id": rid, "decision": "adopt", "reason": "Checking the artifact.",
                             "link_current_todo": True}])
    first, _ = service.submit(sid, agent_id=agent, operation_id="assess", todo_id=todo)
    assessed = finish(runtime, first)["response"]["native_loopx"]["receiver_followthrough"]
    assert assessed == {"decisions": 1, "linked": 1, "queued": 0, "unconfirmed": 0}
    cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
        "--text", "Check another artifact.", "--action-kind", "validate", "--execute")
    adapter = runtime.adapters.pop(sid, None)
    if adapter:
        adapter.close_session()
    returned = {"result_kind": "wait", "classification": "observation", "summary": "Waiting for more data.",
                "next_action": "Await an independent signal.", "inbox_actions": [
                    {"request_id": rid, "phase": "conclusion", "reply_text": "Artifact checked."},
                ]}
    start = initial.index("'{" + '"result_kind": "validated_completion"')
    end = initial.index("}'", start) + 2
    fake.write_text(initial[:start] + repr(json.dumps(returned)) + initial[end:])
    before = capture.stat().st_size
    second, _ = service.submit(sid, agent_id=agent, operation_id="return-on-replan")
    native = finish(runtime, second)["response"]["native_loopx"]
    assert native["status"] == "stopped" and not native["effects"]["quota_spent"]
    calls = [json.loads(line) for line in capture.read_bytes()[before:].splitlines()]
    prompt, = [call["params"]["input"][0]["text"] for call in calls if call["method"] == "turn/start"]
    assert "Compare both readings against the independent receipt" in _worker_inbox(prompt)
    assert native["receiver_followthrough"] == {"decisions": 0, "linked": 0, "queued": 1, "unconfirmed": 0}
    row, = query(runtime.coordination_runtime_root, runtime.registry_path, goal_ids=[goal],
                 owner_scope=True, request_id=rid)["rows"]
    assert len(row["return_replies"]) == 1 and row["decision"]["status"] == "adopt"


def test_earlier_receiver_proposals_are_private_even_without_new_mail(steward, tmp_path, monkeypatch):
    service, session, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    _with_actions(runtime, [{"request_id": "d" * 64, "decision": "defer", "reason": "Private previous request."}])
    fake = Path(runtime.codex_bin)
    source = fake.read_text()
    anchor = '        print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": response}})'
    anchor = next(line for line in source.splitlines() if line.startswith(anchor))
    emit = """        print(json.dumps({"method": "item/completed", "params": {"threadId": "durable-thread",
            "turnId": active_turn, "item": {"type": "agentMessage", "phase": "commentary", "text": response}}}), flush=True)
"""
    source = source.replace(anchor, emit + anchor + "\n" + emit.replace("commentary", "final_answer"), 1)
    compile(source, "fixture", "exec")
    fake.write_text(source)
    turn, _ = service.submit(session["session_id"], agent_id=actor["agent_id"],
                             operation_id="after-return", todo_id=todo)
    result = finish(runtime, turn)
    native = result["response"]["native_loopx"]
    assert native["status"] == "committed" and "receiver_followthrough" not in native
    events = runtime.store.events_after(session["session_id"], turn["turn_id"], None)
    assert "Private previous request." not in json.dumps([events, result["response"]])
    assert any(event["kind"] == "agent.phase" for event in events)


def _owner_request(root, registry, actor, channel, *, repository=None):
    from loopx.capabilities import manager_context
    from loopx.chat.store import ChatSessionStore

    owner = ChatSessionStore(root / "source")
    options = {}
    if channel == "bound":
        context = {"kind": "bound_steward", "project_ref": "a" * 24, "workspace_path": str(root),
                   "audience": "bound_owner", "grant": "portfolio_read", "binding_id": "b" * 24,
                   "provider_ref": "c" * 24, "operator_ref": "d" * 24, "source_ref": "e" * 24,
                   "goal_ids": []}
        options["steward_context"] = context
        channel = f"manager.external.native.{context['binding_id']}.{context['source_ref']}"
    external = channel.startswith("manager.external.")
    source = owner.create_session(goal_id="loopx-manager", agent_id="codex",
        channel_id=channel, upstream_thread_id="owner", adapter_kind="codex_app_server", **options)
    sid = source["session_id"]
    question, _ = owner.create_turn(sid, client_turn_id="ask-for-proof", message="Verify the original file.",
                                    origin="lark" if external else "web")
    target = {k: actor[k] for k in ("goal_id", "agent_id")}
    if external:
        manager_context._write(manager_context._root(root) / "policy.json", {
            "schema_version": manager_context.POLICY_SCHEMA,
            "sources": {channel: {"sender_ids": ["owner"], "targets": [target]}},
        })
        manager_context.register_ingress(
            root, session_id=sid, client_turn_id=question["client_turn_id"], channel=channel,
            sender_id="owner", message=question["message"], source_id="lark:request",
        )
    receipt = manager_context.deliver(
        root, registry, session=source, turn=question, source_store=owner, request={**target, "brief": {
            "schema_version": "collaboration_brief_v0", "purpose": "Check the original signal",
            "context": "Report to this conversation", "constraints": [], "inputs": [],
            **({"repository_delivery": repository} if repository else {}),
            "acceptance": ["Return actual findings"], "return_requirement": "Return to the original requester",
        }},
    )
    owner.update_turn(sid, question["turn_id"], status="completed",
                      response={"message": "Sent", "context_handoff_receipt": receipt})
    owner.finalize_managed_turn_completion(sid, question["turn_id"])
    owner.append_message(sid, role="agent", turn_id=question["turn_id"], text="Sent", origin="web")
    return owner, source, receipt["request_id"]


@pytest.mark.parametrize("channel", ["manager", "bound", "manager.external.group"])
def test_managed_receiver_replies_only_on_the_registered_private_route(
    steward, tmp_path, monkeypatch, channel,
):
    from loopx.capabilities.manager_context.tracking import query

    service, session, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    root = runtime.coordination_runtime_root
    owner, source, rid = _owner_request(root, runtime.registry_path, actor, channel)
    _with_actions(runtime, [{
        "request_id": rid, "decision": "adopt", "reason": "Same validation.",
        "phase": "conclusion", "reply_text": "Only for the original requester.",
    }])
    args = dict(agent_id=actor["agent_id"], operation_id="answer", todo_id=todo)
    turn, _ = service.submit(session["session_id"], **args)
    done = finish(runtime, turn)
    assert done["status"] == "completed", done.get("error")
    result = done["response"]["native_loopx"]
    assert result["status"] == "committed"
    row, = query(root, runtime.registry_path, goal_ids=[actor["goal_id"]],
                 owner_scope=True, request_id=rid)["rows"]
    allowed = channel != "manager.external.group"
    assert result["receiver_followthrough"]["queued"] == int(allowed)
    assert result["receiver_followthrough"]["unconfirmed"] == int(not allowed)
    assert len(row["return_replies"]) == int(allowed)
    assert "Only for the original requester." not in json.dumps(done["response"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("repository", [None, "example/widget"])
def test_managed_progress_follows_the_private_decision_until_the_last_delivery(
    steward, tmp_path, monkeypatch, provider, repository,
):
    from loopx.capabilities.manager_context.roundtrip import drain
    from loopx.capabilities.manager_context.tracking import query

    _, _, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    root, registry = runtime.coordination_runtime_root, runtime.registry_path
    owner, _, rid = _owner_request(root, registry, actor, "manager", repository=repository)
    identity = {"goal_id": actor["goal_id"], "agent_id": actor["agent_id"], "todo_id": todo}
    hook = {"kind": "operator_inbox", "source": "turn_start_capability_hook", "ordering": "before_work",
            "hook_id": "manager.context_inbox", "capability_id": "manager-context"}
    authority = {"_work_identity": identity, "interaction_contract": {"agent_channel": {"required_reads": [hook]}}}

    def receive():
        receiver = inbox.ManagedInbox()
        message = inbox.managed_inbox_read(actor=actor, authority=authority, registry_path=registry,
                                           runtime_root=root, workspace=tmp_path, receiver=receiver)
        assert "Check the original signal" in message and "remaining_work" in message
        return receiver

    def reply(receiver, **fields):
        result = {"ok": True, "result_kind": "validated_progress", "status": "committed",
                  "resume_turn_key": "current", "effects": {"host_invoked": True}}
        receiver.propose(json.dumps({"result_kind": result["result_kind"],
                                     "inbox_actions": [{"request_id": rid, **fields}]}), "current")
        return receiver.apply(result, actor, registry_path=registry, runtime_root=root, recheck=lambda: None)

    def history():
        row, = query(root, registry, goal_ids=[actor["goal_id"]], owner_scope=True, request_id=rid)["rows"]
        return row

    assert reply(receive(), decision="adopt", reason="Matching task.", phase="decision",
                 reply_text="Accepted.")["decisions"] == 1
    assert drain(root, registry, owner, None) == 1
    accepted = receive()
    assert accepted.items[rid]["latest_result_key"] == "decision"
    repeated = reply(accepted, phase="decision", reply_text="Accepted.")
    assert repeated["queued"] == repeated["unconfirmed"] == 0
    assert drain(root, registry, owner, None) == 0
    assert reply(accepted, phase="decision", reply_text="Cannot replace.")["unconfirmed"] == 1
    milestone = dict(phase="conclusion", reply_text="First check passed.",
                     remaining_work={"summary": "Verify the second file.", "resume_when": "File supplied."})
    assert reply(receive(), **milestone)["queued"] == 1
    assert drain(root, registry, owner, None) == 1
    # Keep normal attention reads compact after delivery. Only the managed
    # execution reader needs the full brief in order to reply.
    compact = inbox.read_inbox(root, registry, actor["goal_id"], actor["agent_id"], attention_only=True)
    assert not compact["items"] and compact["open_request_summaries"][0]["request_id"] == rid
    previous = receive()
    work = previous.items[rid]["remaining_work"]
    if repository:
        assert "PR" in work["summary"] and milestone["remaining_work"]["summary"] in work["summary"]
    else:
        assert work == milestone["remaining_work"]
    assert previous.items[rid]["latest_result_key"] == "conclusion"
    assert reply(receive(), **milestone) == {"decisions": 0, "linked": 0, "queued": 0, "unconfirmed": 0}
    assert drain(root, registry, owner, None) == 0
    assert reply(receive(), **(milestone | {"reply_text": "Second file supplied."}))["queued"] == 1
    assert drain(root, registry, owner, None) == 1
    assert reply(previous, phase="conclusion", reply_text="Stale answer.")["unconfirmed"] == 1
    assert history()["inbox_state"] == "awaiting_conclusion"
    last = receive()
    assert last.items[rid]["latest_result_key"] == "conclusion-00000001"
    assert reply(last, phase="conclusion", reply_text="Both verified.")["queued"] == 1
    assert drain(root, registry, owner, None) == 1
    if repository:
        pending = history()
        assert pending["inbox_state"] == "awaiting_conclusion"
        assert "PR" in pending["agenda"]["remaining_work"]["summary"]
        head = "d" * 40

        def main_tip(lookup):
            assert lookup == {"repository": repository}
            return {"url": f"https://github.com/{repository}/commit/{head}", "head": head, "ref": "main"}

        monkeypatch.setattr("loopx.capabilities.manager_context.roundtrip._public_repository_read", main_tip)
        assert reply(receive(), phase="conclusion", reply_text="Verified on main.",
                     repository_delivery={"repository": repository, "head": head})["queued"] == 1
        assert drain(root, registry, owner, None) == 1
    returned = history()
    assert returned["inbox_state"] == "settled" and returned["agenda"] is None
    assert [reply["status"] for reply in returned["return_replies"]] == ["delivered"] * (5 if repository else 4)


def test_deliberate_observation_wait_can_defer_without_changing_the_todo(steward, tmp_path, monkeypatch):
    from loopx.capabilities.manager_context.tracking import query

    service, session, actor, todo, _, _ = managed_fixture(
        steward, tmp_path, monkeypatch, validator=False, read_only=True,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "The source is not yet available.", "next_action": "Await the corrected input."},
    )
    _, runtime, *_ = steward
    root = runtime.coordination_runtime_root
    _, _, rid = _owner_request(root, runtime.registry_path, actor, "manager")
    _with_actions(runtime, [{"request_id": rid, "decision": "defer", "reason": "Waiting for the file.",
                             "phase": "decision", "reply_text": "Please share the corrected file."}], kind="wait")
    turn, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="inspect", todo_id=todo)
    done = finish(runtime, turn)
    native = done["response"]["native_loopx"]
    assert native["task_read_only"] and native["status"] == "stopped" and native["result_kind"] == "wait"
    assert not native["effects"]["quota_spent"] and not native["effects"]["state_written"]
    row, = query(root, runtime.registry_path, goal_ids=[actor["goal_id"]],
                 owner_scope=True, request_id=rid)["rows"]
    assert row["decision"]["status"] == "defer"
    assert not row["linked_todos"]
    assert [reply["phase"] for reply in row["return_replies"]] == ["decision"]
    assert cli(runtime, "todo", "list", "--goal-id", actor["goal_id"], "--todo-id", todo)["todo"]["status"] == "open"


def test_action_requires_a_matching_full_read_and_an_unchanged_private_turn(steward, tmp_path, monkeypatch):
    from loopx.capabilities.manager_context.tracking import query

    _, _, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    root, registry = runtime.coordination_runtime_root, runtime.registry_path
    rid = _deliver(runtime, actor)["request_id"]
    identity = {"goal_id": actor["goal_id"], "agent_id": actor["agent_id"], "todo_id": todo}
    page = inbox.read_inbox(root, registry, actor["goal_id"], actor["agent_id"], attention_only=True)
    original, = page["items"]
    for change in ({"agent_id": "other"}, {"goal_id": "other"}, {"warnings": ["incomplete"]}, {"brief": None}):
        assert not inbox.ManagedInbox().capture([{"items": [original | change]}], identity)
    assert not inbox.ManagedInbox().capture([page, {"items": [original | {"request_revision": 2}]}], identity)

    admitted = {"ok": True, "result_kind": "validated_completion", "status": "committed", "resume_turn_key": "same",
                "effects": {"host_invoked": True}}
    adopt = {"request_id": rid, "decision": "adopt", "reason": "I have the evidence."}
    candidate = {"result_kind": "validated_completion", "inbox_actions": [adopt]}
    def interrupted():
        raise ValueError("the original session stopped")
    def attempt(proposal, *, result=admitted, receiver=actor, recheck=lambda: None):
        context = inbox.ManagedInbox()
        assert context.capture([page], identity)
        context.propose(proposal if isinstance(proposal, str) else json.dumps(proposal), "same")
        return context.apply(result, receiver, registry_path=registry, runtime_root=root, recheck=recheck)

    for actions in ([adopt, adopt], [adopt, adopt | {"request_id": "3" * 64}],
                    [adopt | {"agent_id": "other"}], [adopt | {"todo_id": "other"}],
                    [adopt | {"link_current_todo": "true"}], [adopt | {"reason": " "}],
                    [adopt | {"phase": "decision", "reply_text": "Peer update."}],
                    [adopt | {"decision": "reject", "link_current_todo": True}],
                    [adopt | {"decision": "agree"}], [adopt | {"reason": "z" * 2001}]):
        assert attempt(candidate | {"inbox_actions": actions})["unconfirmed"] == 1
    assert not attempt("Example: " + json.dumps(candidate))
    assert not attempt('{"unexpected": NaN, ' + json.dumps(candidate)[1:])
    assert not attempt('{"inbox_actions": [], ' + json.dumps(candidate)[1:])
    for change in ({"ok": False}, {"resume_turn_key": "old"}, {"status": "failed"},
                   {"result_kind": "validation_failed"}, {"effects": {"host_invoked": False}},
                   {"status": "stopped", "result_kind": "wait"}):
        assert not attempt(candidate, result=admitted | change)
    assert attempt(candidate, recheck=interrupted)["unconfirmed"] == 1
    assert attempt(candidate, receiver=actor | {"goal_instance_id": "replaced"})["unconfirmed"] == 1

    def history():
        row, = query(root, registry, goal_ids=[actor["goal_id"]], owner_scope=True, request_id=rid)["rows"]
        return row

    assert history()["decision"]["status"] == "not_recorded"
    assert attempt(candidate) == {"decisions": 1, "queued": 0, "linked": 0, "unconfirmed": 0}
    # A competing assessment or terminal write must invalidate this page.
    reply = {"request_id": rid, "phase": "conclusion", "reply_text": "Only once."}
    assert attempt(candidate | {"inbox_actions": [adopt | reply]})["unconfirmed"] == 1
    assert not history()["return_replies"]
    page = inbox.read_inbox(root, registry, actor["goal_id"], actor["agent_id"], attention_only=True)
    assert attempt(candidate | {"inbox_actions": [reply]})["queued"] == 1
    assert len(history()["return_replies"]) == 1


def test_uncertain_read_is_not_retried_or_treated_as_an_empty_inbox(steward, tmp_path, monkeypatch):
    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, "sqlite")
    _, runtime, *_ = steward
    _deliver(runtime, actor)
    reads = []

    def uncertain(*args, **kwargs):
        reads.append(kwargs)
        raise RuntimeError("ambiguous after receipt")

    monkeypatch.setattr(inbox, "read_inbox", uncertain)
    before = capture.stat().st_size
    turn, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="uncertain", todo_id=todo)
    response = finish(runtime, turn)["response"]
    assert len(reads) == 1 and reads[0]["attention_only"]
    assert not any(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[before:].splitlines())
    outcome = response["native_loopx"]
    assert outcome["result_kind"] == "wait" and outcome["quota_slot_spend_count"] == 0
    assert "original receipts" in response["message"]


def test_all_streams_have_independent_cursors_and_repeated_openings_are_not_walked_again():
    streams = {
        "next_cursor": "requests", "peer_returns": {"next_cursor": "peer"},
        "native_child_results": {"next_cursor": "child"},
        "operation_handoffs": [], "operation_handoff_next_cursor": "operation",
    }
    observed = []

    def read(**args):
        observed.append(args)
        if not args:
            return {"ok": True, **streams}
        if "operation_cursor" in args:
            return {"ok": True, **streams, "operation_handoff_next_cursor": None}
        if args["cursor"] == "requests":
            return {"ok": True, **streams, "next_cursor": None}
        return {"ok": True, "peer_returns": {}, "native_child_results": {}}

    assert len(inbox._read_pages(read)) == 5
    assert observed == [{}, {"cursor": "requests"}, {"cursor": "peer"},
                        {"cursor": "child"}, {"operation_cursor": "operation"}]


@pytest.mark.parametrize("bad", [
    {"ok": False}, {"has_more": True}, {"native_child_results": {"scan_complete": False}},
    {"peer_returns": {"unavailable_count": 1}}, {"next_cursor": "repeat"},
])
def test_an_incomplete_page_or_cyclic_cursor_stops_the_read(bad):
    pages = iter([{"ok": True, "next_cursor": "repeat"}, {"ok": True, "next_cursor": "second"},
                  {"ok": True, **bad}])
    with pytest.raises(ValueError):
        inbox._read_pages(lambda **_: next(pages))


def test_private_capture_reads_the_complete_snapshot_without_reopening_inbox(steward, tmp_path, monkeypatch):
    _, _, actor, _, workspace_file, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    calls = []
    first = {"ok": True, "items": [{"brief": "资料" * 1300}], "next_cursor": "next"}
    second = {"ok": True, "items": [{"brief": "final request"}]}

    def scoped_read(root, registry, goal, agent, **options):
        assert (root, registry) == (runtime.coordination_runtime_root, runtime.registry_path)
        assert (goal, agent) == (actor["goal_id"], actor["agent_id"])
        assert options["attention_only"] and not options.get("turn_instance_id")
        calls.append(options.get("cursor"))
        return first if len(calls) == 1 else second

    monkeypatch.setattr(inbox, "read_inbox", scoped_read)
    channel = {"required_reads": []}
    authority = {"_work_identity": dict(actor), "interaction_contract": {"agent_channel": channel}}
    scope = dict(authority=authority, runtime_root=runtime.coordination_runtime_root,
                 registry_path=runtime.registry_path, workspace=workspace_file.parent)
    assert inbox.managed_inbox_read(actor=actor, **scope) == ""
    channel["required_reads"].append({
        "kind": "operator_inbox", "source": "turn_start_capability_hook",
        "hook_id": "manager.context_inbox", "capability_id": "manager-context",
        "ordering": "before_work", "command": "not an executable reader",
    })
    for stale in ({"agent_id": "other"}, {"goal_id": "other"}, {"goal_instance_id": "stale"}):
        with pytest.raises(ValueError):
            inbox.managed_inbox_read(actor={**actor, **stale}, **scope)
    assert not calls
    prompt = inbox.managed_inbox_read(actor=actor, **scope)
    opening = json.loads(prompt.split("\n```json\n")[1].split("\n```")[0])
    assert "original Inbox command" not in opening["instruction"]
    assert _read_pages(opening) == {"pages": [first, second]}
    assert calls == [None, "next"]


def test_deferred_inbox_read_retries_transient_goal_lock_timeout_and_distinguishes_exhaustion(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.native_chat import steward_turn_execution as execution
    from loopx.file_lock import LockAcquireTimeoutError

    service, session, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    sid, agent = session["session_id"], actor["agent_id"]
    _deliver(runtime, actor, allow_workspace=True)
    waits: list[float] = []
    monkeypatch.setattr(execution, "_INBOX_LOCK_RETRY_DELAYS", (0.01, 0.02))
    monkeypatch.setattr(execution, "time", SimpleNamespace(sleep=waits.append))

    real_read = inbox.managed_inbox_read
    attempts = 0

    def flaky_read(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        receiver = kwargs.get("receiver")
        if receiver is not None:
            receiver.deferred_supply = True
        if attempts < 3:
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="none")
        return real_read(*args, **kwargs)

    monkeypatch.setattr(inbox, "managed_inbox_read", flaky_read)
    turn, _ = service.submit(sid, agent_id=agent, operation_id="inbox-lock-retry-ok", todo_id=todo)
    result = finish(runtime, turn)
    assert result["status"] == "completed", result.get("error")
    assert result["response"]["native_loopx"]["status"] == "committed"
    assert attempts == 3 and waits == [0.01, 0.02]


def test_deferred_inbox_read_exhausted_lock_timeout_reports_goal_lock_wait(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.native_chat import steward_turn_execution as execution
    from loopx.file_lock import LockAcquireTimeoutError

    service, session, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    sid, agent = session["session_id"], actor["agent_id"]
    _deliver(runtime, actor, allow_workspace=True)
    waits: list[float] = []
    monkeypatch.setattr(execution, "_INBOX_LOCK_RETRY_DELAYS", (0.01, 0.02))
    monkeypatch.setattr(execution, "time", SimpleNamespace(sleep=waits.append))
    attempts = 0

    def always_timeout(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        receiver = kwargs.get("receiver")
        if receiver is not None:
            receiver.deferred_supply = True
        raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="none")

    monkeypatch.setattr(inbox, "managed_inbox_read", always_timeout)
    turn2, _ = service.submit(sid, agent_id=agent, operation_id="inbox-lock-timeout-exhausted", todo_id=todo)
    result2 = finish(runtime, turn2)
    response2 = result2["response"]
    assert response2["native_loopx"]["status"] == "stopped"
    assert response2["native_loopx"]["result_kind"] == "wait"
    assert "Goal lock" in response2["message"]
    assert "original receipts" not in response2["message"]
    assert attempts == 3 and waits == [0.01, 0.02]


def test_overlong_reply_text_surfaces_static_unconfirmed_reason_without_leaking_private_text(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.manager_context.tracking import query

    service, session, actor, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    rid = _deliver(runtime, actor, allow_workspace=True)["request_id"]
    private_marker = "PRIVATE_OVERLONG_SECRET_DO_NOT_ECHO"
    _with_actions(runtime, [{
        "request_id": rid,
        "decision": "adopt",
        "reason": "Adopt first.",
        "phase": "conclusion",
        "reply_text": private_marker + ("x" * 2005),
    }])
    turn, _ = service.submit(
        session["session_id"], agent_id=actor["agent_id"], operation_id="overlong-reply", todo_id=todo,
    )
    done = finish(runtime, turn)
    assert done["status"] == "completed", done.get("error")
    native = done["response"]["native_loopx"]
    assert native["status"] == "committed"
    assert native["receiver_followthrough"] == {
        "decisions": 0, "linked": 0, "queued": 0, "unconfirmed": 1, "reason": "reply_text_exceeds_max_chars",
    }
    assert private_marker not in json.dumps(done["response"])
    assert private_marker not in json.dumps(
        runtime.store.events_after(session["session_id"], turn["turn_id"], None)
    )
    row, = query(
        runtime.coordination_runtime_root, runtime.registry_path,
        goal_ids=[actor["goal_id"]], owner_scope=True, request_id=rid,
    )["rows"]
    assert row["return_replies"] == []


def test_managed_inbox_propose_parses_trailing_turn_json_after_wait_commentary_and_rejects_mid_prose_quotes():
    action = {"request_id": "a" * 64, "phase": "conclusion", "reply_text": "Verified."}
    payload = json.dumps({
        "result_kind": "validated_progress",
        "inbox_read": "confirm-1",
        "inbox_actions": [action],
    })
    receiver = inbox.ManagedInbox()
    receiver.items = {"a" * 64: {"request_id": "a" * 64}}
    receiver.read_confirmation = "confirm-1"

    for reply in ("Working.\n" + payload, "Waiting." + payload, 'Earlier {"x": 1} done.\n' + payload,
                  f"Working.\n```json\n{payload}\n```"):
        receiver.propose(reply, "same")
        assert receiver.turn_key == "same" and receiver.confirmed and receiver.actions == [action]
    for reply in ("Example: " + payload, payload + " text", 'Working. {"broken": ' + payload,
                  "Working. [" + payload, "Working. " + payload + payload, "Working. `" + payload,
                  'Working. {"x":1e999,' + payload[1:], 'Working. {"inbox_actions":[],' + payload[1:]):
        receiver.propose(payload, "old")
        receiver.propose(reply, "new")
        assert receiver.turn_key is None and not receiver.confirmed and receiver.actions is None

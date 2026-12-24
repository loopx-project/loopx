"""Isolated private Lark ingress with real bound Core and synthetic provider wire."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_native_steward_private import finish, steward as steward

from loopx.capabilities.native_chat import steward_triage
from loopx.control_plane.collaboration.action_store import ActionConflictError
from loopx.extensions.lark import private_steward_triage
from loopx.extensions.lark.conversation_identity import identity_ref
from loopx.extensions.lark.goal_topic_runtime import stream_lark_goal_topic_profile
from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService
from loopx.file_lock import try_exclusive_file_lock
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="lark-steward-triage-rt-"):
        yield


def fixture_card_provider(provider, transport, monkeypatch, *, opaque_callback_values=False):
    """Model a Bot send UUID and Lark's legacy user_card_content projection."""
    deliveries = {}
    sends = []
    lost = [False]

    def run(args, cwd=None, timeout=None):
        if "+messages-send" not in args or "--msg-type" not in args:
            result = provider(args, cwd, timeout)
            if "GET" not in args or "--params" not in args:
                return result
            params = json.loads(args[args.index("--params") + 1])
            if params.get("card_msg_content_type") != "user_card_content":
                return result
            payload = json.loads(result["stdout"])
            for message in payload["data"]["items"]:
                card = json.loads(message["body"]["content"])
                card["header"]["title"]["i18n"] = {}
                card["config"].pop("wide_screen_mode", None)
                if card["config"].get("enable_forward") is False:
                    del card["config"]["enable_forward"]
                for row in card["elements"]:
                    if row["tag"] == "div" and row["text"]["tag"] == "plain_text":
                        row["text"]["tag"] = "lark_md"
                    if row["tag"] == "action" and opaque_callback_values:
                        for index, button in enumerate(row["actions"]):
                            del button["value"]
                            button["text"]["i18n"] = {}
                            button["custom_action_id"] = f"opaque-callback-{index}"
                            button["behaviors"] = [{"type": "callback"}]
                # Preserve observed update metadata; it does not attest which
                # parameters the provider omitted from this read projection.
                if opaque_callback_values:
                    message["updated"] = True
                    message["update_time"] = str(int(message["create_time"]) + 10000)
                message["body"] = {"content": json.dumps(card, ensure_ascii=False)}
            return {**result, "stdout": json.dumps(payload, ensure_ascii=False)}
        key = args[args.index("--idempotency-key") + 1]
        card = json.loads(args[args.index("--content") + 1])
        chat = args[args.index("--chat-id") + 1]
        profile = args[args.index("--profile") + 1]
        assert args[args.index("--msg-type") + 1] == "interactive" and chat == "oc_steward_app"
        if key not in deliveries:
            message_id = f"om_card_{len(deliveries)}"
            deliveries[key] = message_id
            sends.append(message_id)
            provider.messages[message_id] = {
                "message_id": message_id, "chat_id": chat, "msg_type": "interactive",
                "sender": {"id": provider.profile_apps[profile], "sender_type": "app"},
                "body": {"content": json.dumps(card, ensure_ascii=False)},
                "create_time": str(int(time.time() * 1000)),
                "deleted": False, "updated": False,
            }
            provider.messages[message_id]["update_time"] = provider.messages[message_id]["create_time"]
            if lost[0]:
                lost[0] = False
                # The child ran and the result was lost after committing the write.
                import subprocess
                raise subprocess.TimeoutExpired(args, timeout)
        else:
            assert card == json.loads(provider.messages[deliveries[key]]["body"]["content"])
        return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"message_id": deliveries[key]}})}

    monkeypatch.setattr(transport, "runner", run)
    return sends, lost


def buttons(card):
    return {button["text"]["content"]: button["value"]
            for row in card["elements"] if row["tag"] == "action" for button in row["actions"]}


def event_for(message_id, action, *, suffix="1", **changes):
    return {"type": "card.action.trigger", "host": "im_message", "action_tag": "button",
            "message_id": message_id, "chat_id": "oc_steward_app", "operator_id": "ou_steward_app",
            "app_id": "cli_steward_app", "event_id": f"triage-callback-{suffix}",
            "timestamp": str(int(time.time() * 1000)), "action_value": action, **changes}


@pytest.mark.parametrize("opaque_callback_values", [False, True])
def test_menu_and_callbacks_use_private_ingress_without_a_model_turn(steward, monkeypatch, opaque_callback_values):
    store, runtime, provider, transport, binding, capture, _ = steward
    registry = json.loads(runtime.registry_path.read_text())
    registry["goals"] = [{"id": "demo-a"}, {"id": "demo-b"}]
    runtime.registry_path.write_text(json.dumps(registry))
    profile = "steward-app"
    transport.steward_callback_streams[(profile, provider.profile_apps[profile])] = SimpleNamespace(ready=lambda: True)
    event = provider.event(profile, "before-menu", "Ordinary text still goes to the original agent.")
    assert transport.admit(profile, event)["status"] == "durably_accepted"
    original = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    assert finish(runtime, original)["status"] == "completed"
    assert transport.reconcile() == 1
    before = capture.read_bytes(), store.messages(original["session_id"])
    native_refs = set(transport.core.root.glob("*.json"))
    writes, lost = fixture_card_provider(provider, transport, monkeypatch, opaque_callback_values=opaque_callback_values)
    reads = []
    unavailable = {"demo-a", "demo-b"}

    def todos(*, goal_id, **_):
        reads.append(goal_id)
        if goal_id in unavailable:
            raise ValueError("synthetic private error /Users/private/not-for-cards")
        return {"ok": True, "todos": []}

    monkeypatch.setattr(steward_triage, "list_goal_todos", todos)
    event = provider.event(profile, "menu", "/triage")
    assert transport.admit(profile, event)["status"] == "triage_queued"
    assert not reads and not writes
    menu_path = transport.pending_body_paths()[0]
    lost[0] = True
    assert transport.reconcile_request(menu_path) == 0
    assert transport.reconcile_request(menu_path) == 1
    assert transport.reconcile_request(menu_path) == 0
    assert len(writes) == 1 and not reads
    menu_id = writes[-1]
    menu = json.loads(provider.messages[menu_id]["body"]["content"])
    assert set(buttons(menu)) == {"待我处理", "任务速览", "总览"}
    assert menu["config"]["enable_forward"] is False

    service = LarkGoalTopicRuntimeService(
        snapshot_provider=lambda: {"private_profiles": transport.profiles()}, runtime_root=transport.runtime_root,
        runtime_controller=runtime, private_conversations=transport,
    )

    def click(message_id, label, suffix, *, run_worker=True):
        card = json.loads(provider.messages[message_id]["body"]["content"])
        action = buttons(card)[label]
        event = event_for(message_id, action, suffix=suffix)
        result = service._handle_private_steward_callback(profile, event, action)
        assert result["ok"]
        if run_worker:
            assert transport.reconcile() == 1
        return event

    emitted = click(menu_id, "待我处理", "query")
    assert reads == ["demo-a", "demo-b"]
    first = writes[-1]
    failure = json.loads(provider.messages[first]["body"]["content"])
    assert failure["header"]["template"] == "orange"
    assert "暂时读不到" in json.dumps(failure, ensure_ascii=False)
    assert "/Users/" not in json.dumps(failure)
    replay = {**emitted, "timestamp": str(int(emitted["timestamp"]) + 1)}
    assert service._handle_private_steward_callback(profile, replay, emitted["action_value"])["status"] == (
        "triage_callback_already_captured"
    )
    assert transport.reconcile() == 0 and writes[-1] == first

    unavailable.remove("demo-a")
    click(first, "刷新", "partial")
    partial = json.loads(provider.messages[writes[-1]]["body"]["content"])
    assert partial["header"]["template"] == "orange"
    assert "1 个项目暂时读不到" in json.dumps(partial, ensure_ascii=False)
    assert "全部正常" not in json.dumps(partial, ensure_ascii=False)
    reads_before_picker = list(reads)
    click(writes[-1], "选择项目", "picker")
    assert reads == reads_before_picker
    picker_id = writes[-1]
    picker = json.loads(provider.messages[picker_id]["body"]["content"])
    assert {"demo-a", "demo-b"} <= set(buttons(picker))
    click(picker_id, "demo-a", "scoped")
    assert reads == [*reads_before_picker, "demo-a"]
    recovered = json.loads(provider.messages[writes[-1]]["body"]["content"])
    assert recovered["header"]["template"] == "green"
    assert "全部正常" in json.dumps(recovered, ensure_ascii=False)
    click(writes[-1], "返回菜单", "back")
    assert reads == [*reads_before_picker, "demo-a"]
    assert set(buttons(json.loads(provider.messages[writes[-1]]["body"]["content"]))) == set(buttons(menu))
    direct = provider.event(profile, "direct", "/todos --goal demo-a")
    assert transport.admit(profile, direct)["status"] == "triage_queued"
    assert transport.reconcile() == 1
    assert reads[-1] == "demo-a"
    direct_card = json.loads(provider.messages[writes[-1]]["body"]["content"])
    assert direct_card["header"]["title"]["content"] == "任务速览"
    assert (capture.read_bytes(), store.messages(original["session_id"])) == before
    assert set(transport.core.root.glob("*.json")) == native_refs and not store.queued_turns(original["session_id"])

    action = buttons(picker)["demo-a"]
    current = event_for(picker_id, action, suffix="forged")
    sends_before_denials = list(writes)
    for bad in [
        {**current, "chat_id": "oc_forwarded"},
        {**current, "operator_id": "ou_other"},
        {**current, "app_id": "cli_another"},
        {**current, "message_id": menu_id},
        {**current, "timestamp": str(int((time.time() - 172800) * 1000))},
        {**current, "action_value": {**action, "goal": "unapproved"}},
    ]:
        with pytest.raises(ValueError):
            service._handle_private_steward_callback(profile, bad, bad["action_value"])
    original_card = provider.messages[picker_id]["body"]["content"]
    altered = json.loads(original_card)
    altered["elements"][0]["actions"][0]["value"]["goal"] = "unapproved"
    forwarding = json.loads(original_card)
    forwarding["config"]["enable_forward"] = True
    for drifted in (altered, forwarding):
        provider.messages[picker_id]["body"]["content"] = json.dumps(drifted)
        if opaque_callback_values and drifted is altered:
            # Parameters are absent from this read view. The actual click
            # supplies the changed value, which the outbound record denies.
            changed_action = drifted["elements"][0]["actions"][0]["value"]
            changed_event = {**current, "action_value": changed_action}
            with pytest.raises(ValueError, match="callback does not match the original Steward card"):
                service._handle_private_steward_callback(profile, changed_event, changed_action)
        else:
            with pytest.raises(ValueError, match="original Steward card could not be verified"):
                service._handle_private_steward_callback(profile, current, action)
    provider.messages[picker_id]["body"]["content"] = original_card
    assert transport.reconcile() == 0
    assert writes == sends_before_denials

    # The grant changes after a callback was captured, before the body worker
    # sees it. Neither this queued copy nor a replay can disclose old scope.
    click(picker_id, "demo-a", "revoked-in-flight", run_worker=False)
    snapshot = transport.bindings.read()
    transport.bindings.disconnect(binding["binding_id"], expected_revision=snapshot["revision"])
    with pytest.raises(ValueError):
        service._handle_private_steward_callback(profile, current, action)
    assert transport.reconcile() == 0 and writes == sends_before_denials
    assert (capture.read_bytes(), store.messages(original["session_id"])) == before


def test_visible_steward_card_can_be_clicked_during_sender_readback(steward, monkeypatch):
    store, runtime, provider, transport, _, capture, _ = steward
    profile = "steward-app"
    receiving = threading.Event()
    receiving.set()
    transport.steward_callback_streams[(profile, provider.profile_apps[profile])] = SimpleNamespace(ready=receiving.is_set)
    writes, lost = fixture_card_provider(provider, transport, monkeypatch)
    service = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {"private_profiles": transport.profiles()},
        runtime_root=transport.runtime_root, runtime_controller=runtime, private_conversations=transport)

    menu = provider.event(profile, "menu-slow-readback", "/triage")
    assert service._admit_private(profile, menu)["status"] == "triage_queued"
    path, = transport.pending_body_paths()
    provider_runner = transport.runner
    failed_once = False

    def delay_first_card_readback(args, cwd=None, timeout=None):
        nonlocal failed_once
        if writes and not failed_once and f"/open-apis/im/v1/messages/{writes[0]}" in args:
            failed_once = True
            return {"returncode": 1, "stdout": ""}
        return provider_runner(args, cwd, timeout)

    monkeypatch.setattr(transport, "runner", delay_first_card_readback)
    with closing(service):
        # A lost Send reply is still ambiguous even if the provider shows a card.
        lost[0] = True
        assert transport.reconcile_request(path) == 0
        message_id, = writes
        card = json.loads(provider.messages[message_id]["body"]["content"])
        action = buttons(card)["待我处理"]
        click = event_for(message_id, action)
        with pytest.raises(ValueError):
            service._handle_private_steward_callback(profile, click, action)
        assert set(transport.root.glob("*.json")) == {path}

        # Retry recovers the same provider id. The sender's separate verification
        # temporarily fails, but the user can already see and click the card.
        receiving.clear()
        assert transport.reconcile_request(path) == 0
        assert failed_once
        original = json.loads(path.read_text())
        assert original["status"] == "captured" and original["triage"]["message_id"] == message_id
        receiving.set()

        other_id = "om_fixture_copied_menu"
        provider.messages[other_id] = {**provider.messages[message_id], "message_id": other_id}
        with pytest.raises(ValueError):
            service._handle_private_steward_callback(profile, {**click, "message_id": other_id}, action)
        # A recalled card can still carry the original body. Neither the delayed
        # click nor the sender may treat it as visible or issue a second send.
        provider.messages[message_id]["deleted"] = True
        with pytest.raises(ValueError, match="could not be verified"):
            service._handle_private_steward_callback(profile, click, action)
        assert transport.reconcile_request(path) == 0
        assert writes == [message_id] and json.loads(path.read_text()) == original
        provider.messages[message_id]["deleted"] = False
        full_content = provider.messages[message_id]["body"]
        provider.messages[message_id]["body"] = {"content": "unverified card projection"}
        with pytest.raises(ValueError):
            service._handle_private_steward_callback(profile, click, action)
        provider.messages[message_id]["body"] = full_content
        assert set(transport.root.glob("*.json")) == {path}

        receipt = service._handle_private_steward_callback(profile, click, action)
        assert receipt["status"] == "triage_callback_queued"
        assert service._handle_private_steward_callback(profile, click, action)["status"] == "triage_callback_already_captured"
        callback_path, = set(transport.pending_body_paths()) - {path}
        assert transport.reconcile_request(callback_path) == 1
        assert json.loads(path.read_text()) == original
        assert len(writes) == 2 and writes[0] == message_id
        result = provider.messages[writes[1]]
        assert result["chat_id"] == menu["chat_id"]
        assert json.loads(result["body"]["content"])["header"]["title"]["content"] == "待我处理"
        assert transport.reconcile_request(path) == 1
        assert json.loads(path.read_text())["status"] == "delivered"
        assert transport.reconcile() == 0 and len(writes) == 2

        snapshot = transport.bindings.read()
        binding_id = original["binding_id"]
        transport.bindings.disconnect(binding_id, expected_revision=snapshot["revision"])
        with pytest.raises(ValueError):
            service._handle_private_steward_callback(profile, {**click, "event_id": "revoked-click"}, action)
        assert not transport.pending_body_paths() and len(writes) == 2
        assert not store.list_sessions() and not capture.exists()
        assert not list(transport.core.root.glob("*.json"))


def test_private_callback_consumer_dispatches_the_steward_action_on_its_original_stream(tmp_path: Path):
    seen = threading.Event()
    observed = []
    action = {"schema_version": private_steward_triage.TRIAGE_CARD_ACTION, "operation": "menu"}
    event = event_for("om_fixture", json.dumps(action))
    snapshot = {"private_profiles": {"steward-app": {
        "cli_bin": "fixture-cli", "audience": "owner", "context_kind": "steward",
    }}}

    class Consumer:
        def __init__(self, stdout):
            self.stdout = stdout

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def handler(payload):
        observed.append(payload)
        seen.set()
        return {"ok": True}

    def messages():
        yield "[event] ready event_key=im.message.receive_v1\n"
        assert seen.wait(2)
        yield "[event] exited — received 0 event(s) in 1s (reason: timeout)\n"

    def process_factory(argv):
        if "card.action.trigger" in argv:
            assert private_steward_triage.TRIAGE_CARD_ACTION in argv[argv.index("--jq") + 1]
            return Consumer(iter([json.dumps(event)]))
        return Consumer(messages())

    result = stream_lark_goal_topic_profile(
        profile="steward-app", snapshot_provider=lambda: snapshot, stop=threading.Event(),
        runtime_root=tmp_path, answer=lambda *_: pytest.fail("ordinary turn started"),
        process_factory=process_factory, review_callback_handler=handler,
    )
    assert result["ok"] is True
    assert observed == [{**event, "action_value": action}]


def test_one_callback_consumer_dispatches_both_card_protocols(tmp_path: Path):
    from loopx.extensions.lark.goal_channel_operation import OPERATION_CARD_ACTION_SCHEMA_VERSION

    actions = [
        {"schema_version": private_steward_triage.TRIAGE_CARD_ACTION, "operation": "menu"},
        {"schema_version": OPERATION_CARD_ACTION_SCHEMA_VERSION, "action": "confirm"},
    ]
    events = [event_for("om_fixture", json.dumps(action) if index == 0 else action, suffix=str(index))
              for index, action in enumerate(actions)]
    unknowns = [event_for("om_unknown", value) for value in
                ({"schema_version": "unknown"}, [], 7, None, "broken-json")]
    seen, observed, sources = threading.Event(), [], []
    snapshot = {"private_profiles": {"steward-app": {
        "cli_bin": "fixture-cli", "audience": "owner", "context_kind": "steward",
    }}}

    class Consumer:
        def __init__(self, stdout):
            self.stdout = stdout

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def handler(payload):
        observed.append(payload)
        if len(observed) == 2:
            seen.set()
        return {"ok": True}

    def messages():
        yield "[event] ready event_key=im.message.receive_v1\n"
        assert seen.wait(2)
        yield "[event] exited — received 0 event(s) in 1s (reason: timeout)\n"

    def process_factory(argv):
        sources.append(argv[argv.index("consume") + 1])
        if "card.action.trigger" in argv:
            # Exercise the actual jq program, including its string/object
            # normalization, rather than merely matching its schema literals.
            lines = [json.dumps(event) for event in events]
            if jq := shutil.which("jq"):
                filtered = subprocess.run(
                    [jq, "-c", argv[argv.index("--jq") + 1]],
                    input="\n".join([*lines, *(json.dumps(event) for event in unknowns)]),
                    capture_output=True, text=True, check=True,
                )
                lines = filtered.stdout.splitlines()
                assert [json.loads(line) for line in lines] == events
            # The dispatcher must also reject an unknown event if a provider
            # delivers it despite the source filter.
            return Consumer(iter([*lines, *(json.dumps(event) for event in unknowns)]))
        return Consumer(messages())

    result = stream_lark_goal_topic_profile(
        profile="steward-app", snapshot_provider=lambda: snapshot, stop=threading.Event(),
        runtime_root=tmp_path, answer=lambda *_: pytest.fail("ordinary turn started"),
        process_factory=process_factory, review_callback_handler=handler,
    )
    assert result["ok"] is True
    assert sorted(sources) == ["card.action.trigger", "im.message.receive_v1"]
    assert observed == [{**event, "action_value": action} for event, action in zip(events, actions)]


def test_chat_callback_service_preserves_operation_owner_and_private_session(steward, monkeypatch, tmp_path):
    import test_lark_goal_channel_operation as operation_fixture
    from datetime import datetime, timezone
    from loopx.capabilities.native_chat.project_context import coordination_runtime_root
    from loopx.extensions.lark import goal_channel_operation, goal_topic_runtime

    store, runtime, provider, transport, binding, capture, _ = steward
    profile = "steward-app"
    transport.steward_callback_streams[(profile, provider.profile_apps[profile])] = SimpleNamespace(ready=lambda: True)
    ordinary = provider.event(profile, "original-session", "Keep the original conversation.")
    assert transport.admit(profile, ordinary)["status"] == "durably_accepted"
    original = transport.core.read_request(identity_ref(binding["provider_ref"], ordinary["message_id"]))
    assert finish(runtime, original)["status"] == "completed"
    assert transport.reconcile() == 1
    before = capture.read_bytes(), store.messages(original["session_id"])
    writes, _ = fixture_card_provider(provider, transport, monkeypatch)
    private_runner = transport.runner
    assert transport.admit(profile, provider.event(profile, "menu", "/triage"))["status"] == "triage_queued"
    assert transport.reconcile() == 1
    menu_id = writes[-1]
    action = buttons(json.loads(provider.messages[menu_id]["body"]["content"]))["总览"]
    click = event_for(menu_id, action)

    for name, value in (("APP_ID", "cli_steward_app"), ("CHAT_ID", "oc_steward_app"), ("OPERATOR_ID", "ou_steward_app")):
        monkeypatch.setattr(operation_fixture, name, value)
    operation_dir = tmp_path / "coordination-owner"
    operation_dir.mkdir()
    actions, registry, owner_root, channel_binding, target = operation_fixture._fixture(operation_dir)
    runtime.coordination_runtime_root = coordination_runtime_root(registry, store.root.parent)
    assert runtime.coordination_runtime_root == owner_root and owner_root != store.root
    proposal = operation_fixture._prepare(actions, registry)
    sent_cards, calls = {}, []
    operation_runner = operation_fixture._runner(calls, sent_cards)

    def run(argv, cwd=None, timeout=None):
        operation_io = (
            any("om_operation_card_fixture" in arg or "interactive/v1/card/update" in arg for arg in argv)
            or ("--profile" in argv and argv[argv.index("--profile") + 1] == "operation-bot")
            or "+chat-members-list" in argv or ("chats" in argv and "get" in argv)
            or ("+messages-send" in argv and json.loads(argv[argv.index("--content") + 1]).get("schema") == "2.0")
        )
        return (operation_runner if operation_io else private_runner)(argv, cwd, timeout)

    monkeypatch.setattr(transport, "runner", run)
    delivered = goal_channel_operation.deliver_goal_channel_operation_card(
        proposal_id=proposal["proposal_id"], action_store_root=actions.root, runtime_root=owner_root,
        binding_path=channel_binding, target_path=target, execute=True, runner=run,
        executor_binding_resolver=lambda *_: {"revision": "simulator-v0"},
    )
    assert delivered["status"] == "awaiting_confirmation" and delivered["readback_verified"] is True
    durable = actions.load(proposal["proposal_id"])
    operation_event = operation_fixture._event(durable, sent_cards[durable["operation"]["delivery"]["message_id"]])
    operation_event["action_value"] = json.loads(operation_event["action_value"])
    executed = []

    def execute(claimed, *, runtime_root):
        assert runtime_root == owner_root
        executed.append(claimed["proposal_id"])
        operation = claimed["operation"]
        return {
            "schema_version": "loopx_operation_outcome_v0", "outcome": "simulated_filled",
            "projection_verified": True, "operation_id": operation["operation_id"],
            "payload_digest": operation["payload_digest"], "claim_id": operation["claim"]["claim_id"],
            "executor_revision": operation["executor_revision"], "summary": "Synthetic operation completed.",
            "simulation": True, "external_write_performed": False,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }

    monkeypatch.setattr(goal_channel_operation, "_execute_claimed_operation", execute)
    handlers, entered = [], threading.Event()

    def stream(**kwargs):
        handlers.append(kwargs["review_callback_handler"])
        entered.set()
        assert kwargs["stop"].wait(10)
        return {"ok": True}

    monkeypatch.setattr(goal_topic_runtime, "stream_lark_goal_topic_profile", stream)
    monkeypatch.setenv("LOOPX_LARK_EVENT_BUS_LEASE_DIR", str(tmp_path / "consumer-locks"))
    service = LarkGoalTopicRuntimeService(
        snapshot_provider=lambda: {"private_profiles": {
            name: config for name, config in transport.profiles().items() if name == profile
        }},
        runtime_root=transport.runtime_root, runtime_controller=runtime, private_conversations=transport,
    )
    with closing(service):
        service.refresh()
        assert entered.wait(3) and len(handlers) == 1
        callback = handlers[0]
        with pytest.raises(ActionConflictError):
            callback({**operation_event, "chat_id": "oc_forwarded"})
        assert not executed
        first = callback(operation_event)
        replay = callback(operation_event)
        assert first["outcome"] == replay["outcome"] == "simulated_filled"
        assert first["card_update_verified"] is True and replay["external_write_performed"] is False
        assert executed == [proposal["proposal_id"]]
        assert actions.load(proposal["proposal_id"])["operation"]["lifecycle_state"] == "outcome_observed"
        assert transport.core.actions.store.load(proposal["proposal_id"]) is None
        assert callback(click)["status"] == "triage_callback_queued"
        assert transport.reconcile() == 1
        assert callback(click)["status"] == "triage_callback_already_captured"
        assert before == (capture.read_bytes(), store.messages(original["session_id"]))
        snapshot = transport.bindings.read()
        transport.bindings.disconnect(binding["binding_id"], expected_revision=snapshot["revision"])
        with pytest.raises(ValueError):
            callback({**operation_event, "event_id": "after-revoke"})
        assert executed == [proposal["proposal_id"]]


@pytest.mark.parametrize("authority_provider", ["file", "sqlite"])
def test_triage_reads_declared_source_before_shared_runtime(steward, monkeypatch, authority_provider):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.testing.canary_harness import write_fixture_registry

    store, runtime, provider, transport, binding, capture, workspace = steward
    shared_root = runtime.coordination_runtime_root
    source_root, source_registry = workspace / "source-runtime", workspace / "registry.json"
    state = workspace / "STATE.md"
    state.write_text("# Source Goal\n\n## User Todo\n\n## Agent Todo\n")
    write_fixture_registry(
        project=workspace, runtime_root=source_root, registry_path=source_registry,
        goal_id="demo-a", domain="fixture", adapter_kind="generic_project_goal_v0", state_file=str(state),
    )
    global_registry = json.loads(source_registry.read_text())
    global_registry.update(registry_role="global-local", common_runtime_root=str(shared_root))
    source_goal = global_registry["goals"][0]
    global_registry["goals"] = [
        {**source_goal, "source_registry": str(source_registry)},
        {**source_goal, "id": "demo-empty"},
        {**source_goal, "id": "demo-unready"},
    ]
    runtime.registry_path.write_text(json.dumps(global_registry))

    gate = {
        "schema_version": "todo_item_v0", "todo_id": "todo_source_report", "role": "user", "status": "open",
        "text": "Review the source report", "done": False, "task_class": "user_gate",
        "index": 1, "source_section": "User Todo", "archive_state": "active",
    }
    for root, goal_id, todos in (
        (source_root, "demo-a", [gate]), (shared_root, "demo-a", []), (shared_root, "demo-empty", []),
    ):
        projection = build_todo_runtime_shadow_projection(
            goal_id=goal_id, handoff_mode="soft_claim", todos=todos,
        )
        initialize_canonical_authority(root, goal_id, projection, state_path=state, provider=authority_provider)
    for root, summary in ((source_root, "Source export verified"), (shared_root, "Stale shared progress")):
        index = root / "goals" / "demo-a" / "runs" / "index.jsonl"
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text(json.dumps({"summary": summary}) + "\n", encoding="utf-8")

    writes, _ = fixture_card_provider(provider, transport, monkeypatch)
    profile = "steward-app"
    transport.steward_callback_streams[(profile, provider.profile_apps[profile])] = SimpleNamespace(ready=lambda: True)
    service = LarkGoalTopicRuntimeService(
        snapshot_provider=lambda: {"private_profiles": transport.profiles()},
        runtime_root=transport.runtime_root, runtime_controller=runtime, private_conversations=transport,
    )

    def read_card():
        message_id = writes[-1]
        observed = provider.messages[message_id]
        assert observed["chat_id"] == "oc_steward_app"
        return message_id, json.loads(observed["body"]["content"])

    def send(name, text):
        event = provider.event(profile, name, text)
        assert transport.admit(profile, event)["status"] == "triage_queued"
        assert transport.reconcile() == 1
        return read_card()

    def require_source_result(card):
        contents = json.dumps(card, ensure_ascii=False)
        assert card["header"]["template"] == "orange"
        assert "Review the source report" in contents
        assert "Source export verified" in contents
        assert "Stale shared progress" not in contents
        assert "1 个项目暂时读不到" in contents and "全部正常" not in contents

    with closing(service):
        _, text_card = send("source-text", "/triage all")
        require_source_result(text_card)
        menu_id, menu = send("source-menu", "/triage")
        action = buttons(menu)["总览"]
        callback = event_for(menu_id, action, suffix="source")
        assert service._handle_private_steward_callback(profile, callback, action)["status"] == "triage_callback_queued"
        assert transport.reconcile() == 1
        require_source_result(read_card()[1])
        assert service._handle_private_steward_callback(profile, callback, action)["status"] == "triage_callback_already_captured"
        assert transport.reconcile() == 0

        _, unavailable = send("unpromoted-goal", "/triage all --goal demo-unready")
        assert unavailable["header"]["template"] == "orange"
        assert "暂时读不到项目状态" in json.dumps(unavailable, ensure_ascii=False)
        _, empty = send("verified-empty", "/triage all --goal demo-empty")
        assert empty["header"]["template"] == "green"
        assert "全部正常" in json.dumps(empty, ensure_ascii=False)

        source_registry.rename(source_registry.with_suffix(".offline"))
        _, disconnected = send("missing-source", "/triage all --goal demo-a")
        contents = json.dumps(disconnected, ensure_ascii=False)
        assert disconnected["header"]["template"] == "orange"
        assert "暂时读不到项目状态" in contents
        assert "Stale shared progress" not in contents and "全部正常" not in contents
    assert not store.list_sessions() and not capture.exists()
    assert not list(transport.core.root.glob("*.json"))


@pytest.mark.parametrize("shared_app", [False, True])
def test_private_callback_recovers_without_restarting_messages(steward, monkeypatch, shared_app):
    from loopx.extensions.lark import goal_topic_runtime
    from extensions.test_lark_goal_topic_runtime import _seed_legacy_topic
    from loopx.extensions.lark.goal_channel_contracts import read_goal_channel_binding
    from loopx.extensions.lark.goal_channel_targets import read_goal_channel_targets

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "control_plane"))
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.testing.canary_harness import write_fixture_registry

    store, runtime, provider, transport, binding, capture, workspace = steward
    authority = runtime.coordination_runtime_root
    state = workspace / "STATE.md"
    state.write_text("# Synthetic Goal\n\n## User Todo\n\n## Agent Todo\n")
    write_fixture_registry(
        project=workspace, runtime_root=authority, registry_path=runtime.registry_path,
        goal_id="demo-a", domain="fixture", adapter_kind="generic_project_goal_v0", state_file=str(state),
    )
    seed = build_todo_runtime_shadow_projection(goal_id="demo-a", handoff_mode="soft_claim", todos=[{
        "schema_version": "todo_item_v0", "todo_id": "todo_demo_report", "role": "user", "status": "open",
        "text": "Decide whether to accept the prepared report", "done": False, "task_class": "user_gate",
        "index": 1, "source_section": "User Todo", "archive_state": "active",
    }])
    initialize_canonical_authority(authority, "demo-a", seed, state_path=state, provider="sqlite")
    writes, _ = fixture_card_provider(provider, transport, monkeypatch)
    profile = "steward-app"
    app_id = provider.profile_apps[profile]
    ready_key = profile, app_id
    app_lease = hashlib.sha256(app_id.encode()).hexdigest()[:32]
    lock_path = workspace.parent / "lark-consumers" / app_lease
    monkeypatch.setenv("LOOPX_LARK_EVENT_BUS_LEASE_DIR", str(lock_path.parent))
    # This fixture provides one message pipe, for the Steward App only.
    snapshot = {"private_profiles": {profile: transport.profiles()[profile]}}
    if shared_app:
        targets_path = workspace / "targets.json"
        binding_path = workspace / "group-binding.json"
        _seed_legacy_topic(targets_path, binding_path)
        targets = read_goal_channel_targets(targets_path)
        targets["targets"]["fixture"]["identity"].update(sender_profile=profile, bot_app_id=app_id)
        snapshot.update(target_payload=targets, binding_payloads={"goal-alpha": read_goal_channel_binding(binding_path)})
    service = LarkGoalTopicRuntimeService(
        snapshot_provider=lambda: snapshot, runtime_root=transport.runtime_root,
        runtime_controller=runtime, private_conversations=transport, action_service=object() if shared_app else None,
    )

    class Consumer:
        def __init__(self, event_key):
            self.event_key = event_key
            self.lines = queue.Queue()
            self.ended = threading.Event()
            self.stdout = iter(self.lines.get, None)

        def emit(self, payload):
            self.lines.put(json.dumps(payload) + "\n")

        def ready(self):
            self.lines.put(f"[event] ready event_key={self.event_key}\n")

        def poll(self):
            return 0 if self.ended.is_set() else None

        def wait(self, timeout=None):
            assert self.ended.wait(timeout)
            return 0

        def terminate(self):
            self.ended.set()
            self.lines.put(None)

    messages = Consumer("im.message.receive_v1")
    children = []
    failed_spawn = threading.Event()
    callbacks = queue.Queue()

    def start(args):
        if messages.event_key in args:
            children.append(messages)
            return messages
        assert "card.action.trigger" in args
        if not failed_spawn.is_set():
            failed_spawn.set()
            raise OSError("callback consumer could not start")
        child = Consumer("card.action.trigger")
        children.append(child)
        callbacks.put(child)
        return child

    def eventually(predicate):
        deadline = time.monotonic() + 8
        while not predicate():
            assert time.monotonic() < deadline
            threading.Event().wait(0.01)

    def available():
        stream = transport.steward_callback_streams.get(ready_key)
        return stream is not None and stream.ready()

    def callback_error():
        return service.health_snapshot()[profile].get("callback_error_code")

    def request(name, command):
        previous = len(writes)
        event = provider.event(profile, name, command)
        messages.emit(event)
        path = transport.root / f"{identity_ref(binding['provider_ref'], event['message_id'])}.json"
        eventually(lambda: path.exists() and json.loads(path.read_text()).get("status") == "delivered")
        assert len(writes) == previous + 1
        message_id = writes[-1]
        assert provider.messages[message_id]["chat_id"] == event["chat_id"]
        return json.loads(provider.messages[message_id]["body"]["content"]), message_id

    def assert_gate(card):
        assert card["header"]["title"]["content"] == "待我处理"
        assert "Decide whether to accept the prepared report" in json.dumps(card, ensure_ascii=False)
        assert "全部正常" not in json.dumps(card, ensure_ascii=False)

    monkeypatch.setattr(goal_topic_runtime, "_default_process_factory", start)
    service.start()
    with closing(service):
        messages.ready()
        assert failed_spawn.wait(5)
        assert lock_path.with_suffix(".lock").is_file()
        eventually(lambda: callback_error() == "lark_review_callback_source_start_failed")
        rejected = callbacks.get(timeout=5)
        rejected.emit({"ok": False, "error": {
            "type": "validation", "subtype": "failed_precondition", "message": "private provider diagnostic",
        }})
        rejected.terminate()
        eventually(lambda: callback_error() == "lark_review_callback_source_precondition_failed")
        assert "private provider diagnostic" not in json.dumps(service.health_snapshot())
        first = callbacks.get(timeout=5)
        first.lines.put("[event] ready event_key=im.message.receive_v1\n")
        menu, old_menu_id = request("before-callback-ready", "/triage")
        assert not buttons(menu)
        assert all(cmd in json.dumps(menu) for cmd in ("/gates", "/todos", "/triage all"))
        first.ready()
        eventually(available)
        eventually(lambda: service.health_snapshot()[profile].get("callback_error_code") is None)
        menu, _ = request("live-menu", "/triage")
        assert set(buttons(menu)) == {"待我处理", "任务速览", "总览"}
        first.terminate()
        assert not available()
        eventually(lambda: service.health_snapshot()[profile].get("callback_error_code")
                   == "lark_review_callback_source_disconnected")
        assert service.health_snapshot()[profile]["status"] == "listening"
        fallback, _ = request("callback-outage", "/triage")
        assert not buttons(fallback)
        result, _ = request("canonical-gate", "/gates")
        assert_gate(result)
        assert not buttons(result)
        index_path = authority / "goals" / "demo-a" / "runs" / "index.jsonl"
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_bytes(
            b'{"generated_at":"2026-01-01T00:00:00Z","summary":"Validated report export"}\n'
            b'{"summary":"Partial final row \xe7\x9b\n'
        )
        partial, _ = request("torn-history", "/triage all")
        assert "Decide whether to accept the prepared report" in json.dumps(partial, ensure_ascii=False)
        assert "近期进展暂未读全" in json.dumps(partial, ensure_ascii=False)
        assert "Validated report export" in json.dumps(partial, ensure_ascii=False)
        assert "Partial final row" not in json.dumps(partial, ensure_ascii=False)
        assert partial["header"]["template"] == "orange"
        index_path.unlink()
        with try_exclusive_file_lock(lock_path, operation="competing_listener") as lease:
            assert lease is None

        second = callbacks.get(timeout=5)
        second.ready()
        eventually(available)
        menu, menu_id = request("recovered-menu", "/triage")
        old_menu = json.loads(provider.messages[old_menu_id]["body"]["content"])
        assert not buttons(old_menu)
        assert "回调恢复后，发送 /triage 获取新卡片" in json.dumps(old_menu, ensure_ascii=False)
        action = buttons(menu)["总览"]
        callback = event_for(menu_id, action, suffix="recovered")
        index_path.touch()
        original_open = Path.open
        def deny_history(path, *args, **kwargs):
            if path == index_path:
                raise PermissionError("Synthetic run index access denied")
            return original_open(path, *args, **kwargs)

        with monkeypatch.context() as filesystem:
            filesystem.setattr(Path, "open", deny_history)
            second.emit(callback)
            ref = identity_ref(action["request"], callback["event_id"])
            path = transport.root / f"{ref}.json"
            eventually(lambda: path.exists() and json.loads(path.read_text()).get("status") == "delivered")
        result_id = writes[-1]
        assert provider.messages[result_id]["chat_id"] == callback["chat_id"]
        partial = json.loads(provider.messages[result_id]["body"]["content"])
        assert "Decide whether to accept the prepared report" in json.dumps(partial, ensure_ascii=False)
        assert "近期进展暂未读全" in json.dumps(partial, ensure_ascii=False)
        assert partial["header"]["template"] == "orange"
        assert children == [messages, rejected, first, second]
        assert messages.poll() is None
        health = service.health_snapshot()[profile]
        assert health["status"] == "listening" and health["restart_count"] == 0
        eventually(lambda: service.health_snapshot()[profile].get("callback_error_code") is None)
    assert not transport.steward_callback_streams
    assert all(child.poll() is not None for child in children)
    with try_exclusive_file_lock(lock_path, operation="next_listener") as lease:
        assert lease is not None
    assert not store.list_sessions() and not capture.exists()
    assert not list(transport.core.root.glob("*.json"))

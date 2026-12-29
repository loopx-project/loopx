"""Source-bound send/recovery journeys through the real native File/Core owner."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_lark_private_conversations import (  # noqa: F401
    completed_group_stop, connect, connect_group, fast_ordinary,
)

from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox


def _deliver(transport, record, *, phase="admission"):
    path = transport.root / f"{record['request_ref']}.json"
    # Each test prepares this Inbox before counting the send/recovery itself.
    # Metadata preparation is separate from its fresh source authority check.
    config = transport.runtime_root / ".loopx/config/private-chat" / f"{record['source']['source_ref']}.json"
    assert config.exists()
    return transport._deliver(path, record, phase, "Original source result", inbox=lambda: config)


def test_send_fences_preflight_and_effect_but_readback_needs_no_second_send(completed_group_stop):  # noqa: F811
    _, provider, transport, root, _, record = completed_group_stop
    transport._inbox(record)
    provider.calls.clear()
    provider.verify_replies = False
    assert not _deliver(transport, record)
    assert len(provider.writes) == 1
    before_send = next(i for i, args in enumerate(provider.calls)
                       if "+messages-reply" in args and "--dry-run" not in args)
    # One proof joins sender/source preflight; another fences the write after
    # readonly provider preview. Recovery without a new write needs only one.
    assert sum("auth" in args for args in provider.calls[:before_send]) == 2
    assert record["deliveries"]["admission"]["attempt"]["message_ref"] == "om_out_0"
    provider.verify_replies = True
    provider.calls.clear()
    assert _deliver(transport, record)
    assert sum("auth" in args for args in provider.calls) == 1
    assert len(provider.writes) == 1
    assert provider.topic_writes == [("oc_community", root["message_id"], "Original source result")]
    # A successful previous operation is not authority for this readback.
    record["deliveries"]["admission"]["verified"] = False
    provider.messages[root["message_id"]]["mentions"] = []
    provider.calls.clear()
    assert not _deliver(transport, record)
    assert sum("auth" in args for args in provider.calls) == 1
    assert len(provider.writes) == 1


@pytest.mark.parametrize("private", [False, True])
def test_ordinary_result_uses_the_same_fresh_app_proof_for_sender_and_source(fast_ordinary, private):  # noqa: F811
    _, runtime, provider, transport = connect(fast_ordinary) if private else connect_group(fast_ordinary)
    try:
        root = provider.event("notes-app", "status-root", "/status") if private else provider.topic("status-root", "/status")
        assert transport.admit("notes-app", root)["status"] == "command_recorded"
        record = next(json.loads(p.read_text()) for p in transport.root.glob("*.json"))
        transport._inbox(record)
        provider.calls.clear()
        assert _deliver(transport, record)
        assert sum("auth" in args for args in provider.calls) == 2
        assert provider.writes == [("notes-app", "Original source result")]
    finally:
        runtime.close()


@pytest.mark.parametrize("private", [False, True])
def test_recalled_message_with_retained_body_cannot_admit_a_turn(fast_ordinary, private):  # noqa: F811
    store, runtime, provider, transport = connect(fast_ordinary) if private else connect_group(fast_ordinary)
    try:
        text = "Explain the project result"
        event = provider.event("notes-app", "recalled-source", text) if private else provider.topic("recalled-source", text)
        provider.messages[event["message_id"]]["deleted"] = True

        assert transport.admit("notes-app", event)["status"] == "source_verification_failed"
        assert not store.list_sessions()
        assert not list(transport.core.root.glob("*.json"))
        assert not provider.writes
    finally:
        runtime.close()


@pytest.mark.parametrize("private", [False, True])
def test_recall_during_preview_holds_reply_with_no_provider_attempt(fast_ordinary, private, monkeypatch):  # noqa: F811
    _, runtime, provider, transport = connect(fast_ordinary) if private else connect_group(fast_ordinary)
    try:
        event = provider.event("notes-app", "late-recall", "/status") if private else provider.topic("late-recall", "/status")
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        path, = transport.root.glob("*.json")
        reply = transport._reply_runner
        source = provider.messages[event["message_id"]]

        def preview_then_recall(args):
            result = reply(args)
            if "--dry-run" in args and ("+messages-reply" in args or "+messages-send" in args):
                source["deleted"] = True
            return result

        monkeypatch.setattr(transport, "_reply_runner", preview_then_recall)
        delivered = transport.reconcile_request(path)

        assert source["deleted"] is True
        assert delivered == 0 and not provider.writes
        terminal = json.loads(path.read_text())["deliveries"].get("terminal", {})
        assert not terminal.get("started") and not terminal.get("attempt")
        assert not transport.core.read_request(path.stem).get("delivery_verified")
    finally:
        runtime.close()


@pytest.mark.parametrize("change", ["app", "revoke"])
def test_successful_preflight_cannot_authorize_a_send_after_authority_changes(
    completed_group_stop, monkeypatch, change,  # noqa: F811
):
    _, provider, transport, _, _, record = completed_group_stop
    transport._inbox(record)
    original = transport._source_authority
    proofs = []

    def change_after_proof(*args, **kwargs):
        proof = original(*args, **kwargs)
        proofs.append(proof)
        if len(proofs) == 1:
            assert proof[0] and proof[1] is True
            if change == "app":
                provider.profile_apps["notes-app"] = "cli_other"
            else:
                transport.bindings.disconnect(
                    record["binding_id"], expected_revision=transport.bindings.read()["revision"]
                )
        return proof

    monkeypatch.setattr(transport, "_source_authority", change_after_proof)
    assert not _deliver(transport, record)
    assert len(proofs) == 2 and proofs[1][1] is False
    assert not provider.writes and not provider.reaction_creates
    assert not record["deliveries"]["admission"].get("started")


@pytest.mark.parametrize("change", ["app", "bot", "owner", "revoke"])
def test_current_source_denial_checks_current_app_grant(completed_group_stop, change):  # noqa: F811
    _, provider, transport, _, _, record = completed_group_stop
    transport._inbox(record)
    if change == "app":
        provider.profile_apps["notes-app"] = "cli_other"
    elif change == "bot":
        provider.bot_ready = False
    elif change == "owner":
        # Group authority is App-scoped, independent of a private owner login.
        provider.owner_ready = False
        assert _deliver(transport, record)
        return
    else:
        transport.bindings.disconnect(record["binding_id"], expected_revision=transport.bindings.read()["revision"])
    assert not _deliver(transport, record)
    assert not provider.writes and not provider.reaction_creates
    assert not record["deliveries"]["admission"].get("started")


def test_current_source_denial_never_becomes_a_send_or_receipt_intent(
    completed_group_stop, monkeypatch, subtests,  # noqa: F811
):
    _, provider, transport, root, event, record = completed_group_stop
    transport._inbox(record)
    path = transport.root / f"{record['request_ref']}.json"
    # Reuse only the completed stop. Each denial writes its own blocker, so
    # start each probe with the same pristine outbox on disk and in memory.
    pristine = path.read_bytes()
    for source, field, value in (
        (root, "mentions", []),
        (root, "deleted", True),
        (event, "deleted", True),
        (event, "sender", {"id": "ou_other", "sender_type": "user"}),
        (event, "chat_id", "oc_other"),
        (event, "parent_id", "om_other"),
        (event, "thread_id", "omt_other"),
        (event, "root_id", "om_other"),
        (event, "msg_type", "image"),
        (root, "sender", {"id": "ou_other", "sender_type": "app"}),
        (root, "parent_id", "om_other"),
        (root, "chat_id", "oc_other"),
    ):
        with subtests.test(message=source["message_id"], field=field), monkeypatch.context() as patch:
            path.write_bytes(pristine)
            candidate = json.loads(pristine)
            assert transport._source_verified(candidate)
            patch.setitem(provider.messages[source["message_id"]], field, value)
            assert not _deliver(transport, candidate)
            phase = json.loads(path.read_bytes())["deliveries"]["admission"]
            assert phase == candidate["deliveries"]["admission"]
            assert not phase.get("started") and not phase.get("attempt") and not phase["verified"]
            # Changed evidence must not masquerade as an App-name mismatch.
            assert phase["blocker"] == "lark_inbox_reply_sender_not_in_configured_chat"
        # An unexpected effect contaminates the shared provider. Stop here
        # rather than reporting the same write against subsequent fields.
        assert not provider.writes and not provider.reaction_creates, (source["message_id"], field)


def test_ordinary_source_read_must_join_before_late_revocation_can_authorize_a_send(fast_ordinary, monkeypatch):  # noqa: F811
    _, runtime, provider, transport = connect_group(fast_ordinary)
    entered, release = threading.Event(), threading.Event()
    try:
        root = provider.topic("late-root", "/status")
        event = provider.topic("late-reply", "/status", root=root["message_id"])
        assert transport.admit("notes-app", event)["status"] == "command_recorded"
        record = next(json.loads(p.read_text()) for p in transport.root.glob("*.json"))
        config = transport._inbox(record)
        original = transport._group_source_message

        def read(profile, message_id):
            result = original(profile, message_id)
            if message_id == root["message_id"]:
                entered.set()
                assert release.wait(3)
            return result

        monkeypatch.setattr(transport, "_group_source_message", read)
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(transport._deliver, transport.root / f"{record['request_ref']}.json",
                                    record, "admission", "Original source result", inbox=lambda: config)
            try:
                assert entered.wait(2)
                transport.bindings.disconnect(record["binding_id"], expected_revision=transport.bindings.read()["revision"])
                assert not provider.writes
            finally:
                release.set()
            assert not pending.result(timeout=3)
        assert not provider.writes and not record["deliveries"]["admission"].get("started")
    finally:
        release.set()
        runtime.close()


def test_a_foreign_inbox_route_cannot_borrow_the_original_source_proof(completed_group_stop, subtests):  # noqa: F811
    _, provider, transport, _, event, record = completed_group_stop
    route = ["notes-app", event["chat_id"], event["message_id"]]
    for index, field in enumerate(("profile", "chat", "message")):
        with subtests.test(field=field):
            args = route.copy()
            args[index] = "foreign"
            provider.calls.clear()
            assert transport._source_authority(record, *args) == (None, False)
            assert not provider.calls and not provider.writes
    assert transport._source_authority(record, *route)[1] is True


def test_legacy_membership_callback_keeps_its_own_sender_identity_gate(completed_group_stop):  # noqa: F811
    _, provider, transport, _, event, record = completed_group_stop
    config = transport._inbox(record)
    provider.bot_ready = False
    calls = []
    result = reply_lark_event_inbox(project=transport.runtime_root, config_path=config,
        message_id=event["message_id"], text="Original source result", execute=True,
        runner=transport._reply_runner, source_membership_verifier=lambda: calls.append(True) or True)
    assert not result["ok"] and not result["sender_identity_verified"]
    assert not calls and not provider.writes


def test_a_boolean_is_not_a_verified_source_identity(completed_group_stop):  # noqa: F811
    _, provider, transport, _, event, record = completed_group_stop
    config = transport._inbox(record)
    provider.calls.clear()
    result = reply_lark_event_inbox(project=transport.runtime_root, config_path=config,
        message_id=event["message_id"], text="Original source result", execute=True,
        runner=transport._reply_runner, source_authority_verifier=lambda *_: True)
    assert not result["ok"] and not result["sender_identity_verified"]
    assert not provider.calls and not provider.writes


@pytest.mark.parametrize("change,source_first", [(None, False), (None, True),
    ("app", False), ("revoke", False), ("sender", False), ("root", False), ("preview", False)])
def test_completed_stop_overlaps_preview_but_joins_fresh_authority(completed_group_stop, monkeypatch, change, source_first):  # noqa: F811
    _, provider, transport, root, event, record = completed_group_stop
    transport._inbox(record)
    source_entered, release_source, source_done = (threading.Event() for _ in range(3))
    preview_entered, release_preview, preview_done = (threading.Event() for _ in range(3))
    source = transport._source_authority
    runner = transport.runner

    def verify(*args, **kwargs):
        source_entered.set()
        assert release_source.wait(5)
        result = source(*args, **kwargs)
        source_done.set()
        return result

    def call(args, cwd=None, timeout=None):
        if "+messages-reply" in args and "--dry-run" in args:
            preview_entered.set()
            assert release_preview.wait(5)
            result = runner(args, cwd, timeout)
            if change == "preview":
                result = {"returncode": 0, "stdout": '{"ok":true,"api":[]}'}
            preview_done.set()
            return result
        return runner(args, cwd, timeout)

    monkeypatch.setattr(transport, "_source_authority", verify)
    monkeypatch.setattr(transport, "runner", call)
    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(_deliver, transport, record, phase="terminal")
        try:
            assert source_entered.wait(2)
            assert preview_entered.wait(2), "readonly preview must not wait for source IO"
            assert not provider.writes and not record["deliveries"].get("terminal", {}).get("started")
            if change == "app":
                provider.profile_apps["notes-app"] = "cli_other"
            elif change == "revoke":
                transport.bindings.disconnect(record["binding_id"], expected_revision=transport.bindings.read()["revision"])
            elif change == "sender":
                provider.messages[event["message_id"]]["sender"] = {"id": "ou_other", "sender_type": "user"}
            elif change == "root":
                provider.messages[root["message_id"]]["mentions"] = []
            if source_first:
                release_source.set()
                assert source_done.wait(2)
                assert not provider.writes and not record["deliveries"].get("terminal", {}).get("started")
            release_preview.set()
            assert preview_done.wait(2)
            assert not provider.writes and not record["deliveries"].get("terminal", {}).get("started")
        finally:
            release_preview.set()
            release_source.set()
        assert pending.result(timeout=5) is (change is None)
    if change is None:
        assert provider.topic_writes == [("oc_community", root["message_id"], "Original source result")]
        assert record["deliveries"]["terminal"]["verified"]
    else:
        assert not provider.writes and not provider.reaction_creates
        assert not record["deliveries"]["terminal"].get("started")
